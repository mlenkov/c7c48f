"""Живой адаптер официального Wordstat API (Yandex Search API, Cloud).

API-ключ Yandex Cloud читается только из зашифрованного SecretStore;
в ответы и логи он не попадает. В этом контракте подключены `getRegionsTree`, `regions`
(GetRegionsDistribution), `dynamics` (GetDynamics) и `topRequests` (GetTop).
Асинхронной очереди семантики в официальном API нет, поэтому
`wordstat.semantics.*` возвращает `provider_unsupported`, а не выдуманные
строки.
"""

from __future__ import annotations

import json
import os
import socket
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from auth.secrets import SecretStore
from mais_mcp import evidence
from providers.yandex.common import (
    DEFAULT_TIMEOUT,
    ProviderError,
    map_http_error,
    redact,
)

ROOT = Path(__file__).resolve().parents[2]
KEY_FILE = ROOT / ".secrets" / "encryption.key"
WORDSTAT_BASE = "https://searchapi.api.cloud.yandex.net/v2/wordstat"
REGIONS_TREE_URL = f"{WORDSTAT_BASE}/getRegionsTree"
REGIONS_URL = f"{WORDSTAT_BASE}/regions"
DYNAMICS_URL = f"{WORDSTAT_BASE}/dynamics"
TOP_URL = f"{WORDSTAT_BASE}/topRequests"

_REGION_ENUM = {
    "all": "REGION_ALL",
    "cities": "REGION_CITIES",
    "regions": "REGION_REGIONS",
}
_DEVICE_ENUM = {
    "all": "DEVICE_ALL",
    "desktop": "DEVICE_DESKTOP",
    "phone": "DEVICE_PHONE",
    "tablet": "DEVICE_TABLET",
}
_PERIOD_ENUM = {
    "monthly": "PERIOD_MONTHLY",
    "weekly": "PERIOD_WEEKLY",
    "daily": "PERIOD_DAILY",
}

UNSUPPORTED_SEMANTICS = (
    "Официальный Wordstat Cloud API не предоставляет asynchronous semantics queue, "
    "request_id, artifact rows или download_url. В этом контракте подключены только "
    "wordstat.regions.tree.get, wordstat.regions.resolve, "
    "wordstat.regions.distribution.get, wordstat.dynamics.get и "
    "wordstat.top_requests.get."
)

_LOCAL_REFERENCE_LIMITS = [
    "Локальный статический справочник каталога, не ответ Wordstat API",
    "Реальные ключи, лимиты и тарифы сверяйте с официальной документацией провайдера",
]

_PRICING_LIMITS = [
    "Официальный Wordstat API не возвращает остаток квоты или баланса в ответе; "
    "free_units_left неизвестен",
    "Цена взята из локального исследования docs/research/wordstat-cost-and-frequency.md "
    "(2026-11-30) и может измениться у провайдера",
]


def _key() -> str:
    env = os.environ.get("MAIS_MCP_TOKEN_ENCRYPTION_KEY")
    if env:
        return env
    if KEY_FILE.is_file():
        return KEY_FILE.read_text(encoding="utf-8").strip()
    return ""


def _secret_value(token_ref: str | None, name: str) -> str:
    """Значение из зашифрованного файла Cloud (``api_key`` или ``folder_id``).

    ``None`` — прежний файл ``yandex-cloud-key.enc``; явный ``token_ref``
    адресует секрет подключения (``.secrets/<token_ref>.enc``). Источник
    безаккаунтный, поэтому пустой ref сохраняет настроенный ключ.
    """
    key = _key()
    if not key:
        return ""
    ref = "yandex-cloud-key" if token_ref is None else token_ref
    return SecretStore(ROOT / ".secrets" / f"{ref}.enc", key).get(name) or ""


def _api_key(token_ref: str | None = None) -> str:
    """API-ключ Cloud из зашифрованного хранилища."""
    return _secret_value(token_ref, "api_key")


def _folder_id(token_ref: str | None = None) -> str:
    """Каталог Cloud: env ``YANDEX_FOLDER_ID``, иначе зашифрованный ``folder_id``.

    Каталог хранится в том же файле, что и API-ключ. Читать только env —
    значит требовать ручную настройку при уже сохранённом секрете и падать
    с «YANDEX_FOLDER_ID required» на полностью настроенной среде.
    """
    return os.environ.get("YANDEX_FOLDER_ID", "") or _secret_value(token_ref, "folder_id")


def _ev(
    locator: str,
    limitations: list[str] | None = None,
    *,
    authority: str = "observed-response",
    source: str = "live://yandex-api",
    confidence: str = "high",
) -> dict:
    return evidence.make(
        source=source,
        locator=locator,
        authority=authority,
        confidence=confidence,
        limitations=(limitations or []) + (
            ["Ответ Live API, не локальные тестовые данные"]
            if authority == "observed-response"
            else []
        ),
    )


def _local_reference(locator: str, limitations: list[str] | None = None) -> dict:
    return _ev(
        locator,
        (limitations or []) + _LOCAL_REFERENCE_LIMITS,
        authority="local-reference",
        source="local://providers/yandex/wordstat-reference",
        confidence="medium",
    )


def _as_int(value) -> int | None:
    if value is None:
        return None
    try:
        return int(float(str(value)))
    except (TypeError, ValueError):
        return None


def _as_float(value) -> float | None:
    if value is None:
        return None
    try:
        return float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return None


def _timestamp(value: str | None) -> str | None:
    """YYYY-MM-DD → RFC3339 timestamp, уже готовый timestamp не меняется."""
    if not value:
        return None
    text = str(value).strip()
    return text if "T" in text else f"{text}T00:00:00Z"


def _enum(value: str | None, mapping: dict[str, str], field: str) -> str | None:
    if value is None:
        return None
    key = str(value).strip().lower()
    if key in mapping:
        return mapping[key]
    raise ProviderError(
        "invalid_input",
        f"Unsupported {field}: {value}",
        retryable=False,
        details={"field": field, "value": value},
        request_state="not_sent",
        stage="validation",
    )


def _devices(values) -> list[str] | None:
    if values is None:
        return None
    return [_enum(item, _DEVICE_ENUM, "device") for item in values]


def _regions(values) -> list[str] | None:
    if values is None:
        return None
    return [str(item) for item in values]


def _result_rows(payload: dict, marker: str, action_id: str) -> list[dict]:
    """Официальный ответ оборачивает точки в `results`.

    Дополнительно принимаем одиночный объект: так проще проверять и так
    иногда отдают прокси/тестовые ответы. Пустой `{}` или `{"results": []}` —
    легитимный пустой результат. Непустой незнакомый shape — ошибка, а не
    уверенный пустой успех.
    """
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    results = payload.get("results") if isinstance(payload, dict) else None
    if isinstance(results, list):
        return [item for item in results if isinstance(item, dict)]
    if isinstance(results, dict):
        return [results]
    if isinstance(payload, dict) and marker in payload:
        return [payload]
    if isinstance(payload, dict) and set(payload) <= {"results", "associations", "totalCount"}:
        # Низкочастотная фраза: API отдаёт только totalCount (или пустой
        # объект), без results. Это легитимный пустой результат.
        return []
    raise ProviderError(
        "provider_error",
        f"Wordstat returned an unrecognised response shape for {action_id}",
        retryable=False,
        details={"action_id": action_id},
        request_state="sent",
        stage="provider",
    )


def _usage(cost_rub: float) -> dict:
    return {
        "units": 1,
        "cost_rub": cost_rub,
        "free_units_left": None,
        "pricing_source": "docs/research/wordstat-cost-and-frequency.md",
        "pricing_date": "2026-11-30",
    }


def flatten_regions(payload: dict) -> dict[str, dict]:
    """Разворачивает вложенное дерево `regions`/`children` в плоский словарь.

    Возвращает `{"213": {"name": "Москва", "path": ["Россия", "Москва"]}}`.
    """
    flat: dict[str, dict] = {}

    def walk(nodes, ancestors: list[str]) -> None:
        for node in nodes or []:
            if not isinstance(node, dict):
                continue
            name = node.get("label", node.get("name", ""))
            path = ancestors + [name]
            rid = str(node.get("id", ""))
            if rid:
                flat[rid] = {"name": name, "path": path}
            walk(node.get("children") or [], path)

    regions = payload.get("regions") if isinstance(payload, dict) else None
    walk(regions, [])
    return flat


class _TokenBucket:
    """Простой token bucket: не больше ``rate`` запросов в секунду.

    Квота Search API — 10 запросов/сек на каталог, общая для всех владельцев
    нашего ключа. Лимит per-owner в MCP её не защищает, поэтому ограничение
    живёт в процессе рядом с транспортом. Рабочая скорость — 5 rps с запасом:
    на 8-10 rps провайдер отвечает 429 на границе секундного окна.
    ``clock``/``sleep`` — для тестов.
    """

    def __init__(self, rate: float = 10.0, capacity: int = 10, clock=None, sleep=None):
        self._rate = float(rate)
        self._capacity = float(capacity)
        self._tokens = float(capacity)
        self._updated = (clock or time.monotonic)()
        self._clock = clock or time.monotonic
        self._sleep = sleep or time.sleep
        self._lock = threading.Lock()

    def acquire(self) -> None:
        while True:
            with self._lock:
                now = self._clock()
                elapsed = max(0.0, now - self._updated)
                self._tokens = min(self._capacity, self._tokens + elapsed * self._rate)
                self._updated = now
                # Допуск на float: 0.1*10 может дать 0.9999999999999998, и без
                # эпсилона цикл ждал бы 1e-17 вечно (часы не двигаются).
                if self._tokens >= 1.0 - 1e-9:
                    self._tokens = max(0.0, self._tokens - 1.0)
                    return
                wait = max((1.0 - self._tokens) / self._rate, 0.001)
            self._sleep(wait)


_LIMITER = _TokenBucket(rate=5.0, capacity=5)


class WordstatBackend:
    """Read-точка официального Wordstat API.

    Явный ``context`` (``ConnectionContext``) имеет приоритет: непустой
    ``context.token_ref`` адресует API-ключ подключения. Источник
    безаккаунтный, поэтому без context (или с пустым ref) используется
    прежний настроенный ключ Cloud — поведение live-вызовов не меняется.
    """

    accepts_context = True

    def _auth(self, context=None) -> tuple[str, str]:
        token_ref = context.token_ref if context is not None and context.token_ref else None
        folder = _folder_id(token_ref)
        api_key = _api_key(token_ref)
        if not folder or not api_key:
            raise ProviderError(
                "provider_unavailable",
                "YANDEX_FOLDER_ID and encrypted Yandex Cloud API key are required",
                retryable=False,
                request_state="not_sent",
                stage="validation",
            )
        return folder, api_key

    def _post(self, url: str, body: dict, context=None) -> dict:
        """POST в Cloud API; секрет живёт только в заголовке Authorization."""
        folder, api_key = self._auth(context)
        payload = {"folderId": folder, **{k: v for k, v in body.items() if v is not None}}
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Api-Key {api_key}",
                "Accept-Language": "ru",
                "Content-Type": "application/json",
            },
        )
        for attempt in (0, 1):
            _LIMITER.acquire()
            try:
                with urllib.request.urlopen(request, timeout=DEFAULT_TIMEOUT) as response:
                    raw = response.read().decode("utf-8")
                break
            except urllib.error.HTTPError as exc:
                try:
                    detail = exc.read().decode("utf-8", errors="replace")
                except Exception:
                    detail = str(exc)
                # 429 — квота rps; тело ответа не содержит результатов,
                # повтор не удваивает расход.
                if exc.code == 429 and attempt == 0:
                    time.sleep(0.25)
                    continue
                if exc.code == 403:
                    # Cloud отвечает 403, когда у каталога нет активного
                    # платёжного аккаунта или у сервисного аккаунта нет роли
                    # на Search API. Код и адрес — не секреты; ключ не попадает.
                    raise ProviderError(
                        "provider_forbidden",
                        redact(f"provider HTTP 403: {detail}"),
                        retryable=False,
                        status=403,
                        details={
                            "provider": "yandex-cloud",
                            "remediation": (
                                "Включите платёжный аккаунт Yandex Cloud и выдайте "
                                "сервисному аккаунту роль на Search API (Wordstat), "
                                "затем повторите запрос."
                            ),
                            "requestState": "sent",
                            "stage": "provider",
                        },
                        request_state="sent",
                        stage="provider",
                    ) from exc
                raise map_http_error(
                    exc.code, detail, getattr(exc, "headers", None)
                ) from exc
            except urllib.error.URLError as exc:
                raise ProviderError(
                    "provider_unavailable",
                    redact(f"Wordstat network error: {exc.reason}"),
                    retryable=True,
                    request_state="sent",
                    stage="provider",
                ) from exc
            except (TimeoutError, socket.timeout) as exc:
                raise ProviderError(
                    "provider_unavailable",
                    redact(f"Wordstat timeout: {exc}"),
                    retryable=True,
                    request_state="sent",
                    stage="provider",
                ) from exc
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ProviderError(
                "provider_error",
                "Wordstat returned invalid JSON",
                retryable=False,
                request_state="sent",
                stage="provider",
            ) from exc
        if not isinstance(parsed, dict):
            raise ProviderError(
                "provider_error",
                "Wordstat returned a non-object JSON response",
                retryable=False,
                request_state="sent",
                stage="provider",
            )
        return parsed

    def regions_tree(self, args: dict, context=None) -> dict:
        raw = self._post(REGIONS_TREE_URL, {}, context=context)
        return {
            "regions": flatten_regions(raw),
            "evidence": _ev("wordstat.regions.tree", ["Дерево регионов предоставляется бесплатно"]),
        }

    def regions_resolve(self, args: dict, context=None) -> dict:
        tree = self.regions_tree({}, context=context)["regions"]
        name = str(args.get("name", "")).lower()
        hits = [
            {"region_id": rid, "name": info.get("name"), "path": info.get("path")}
            for rid, info in tree.items()
            if name and name in str(info.get("name", "")).lower()
        ]
        return {"regions": hits, "evidence": _ev("wordstat.regions.resolve")}

    def regions_distribution(self, args: dict, context=None) -> dict:
        body = {
            "phrase": args.get("phrase"),
            "region": _enum(args.get("region") or "all", _REGION_ENUM, "region"),
            "devices": _devices(args.get("devices")),
        }
        payload = self._post(REGIONS_URL, body, context=context)
        items = [
            {
                "region_id": str(item.get("region", "")),
                "count": _as_int(item.get("count")),
                "share": _as_float(item.get("share")),
                "affinity_index": _as_float(
                    item.get("affinityIndex", item.get("affinity_index"))
                ),
            }
            for item in _result_rows(
                payload, "region", "wordstat.regions.distribution.get"
            )
        ]
        return {
            "phrase": args.get("phrase"),
            "region": args.get("region") or "all",
            "items": items,
            "partial": False,
            "usage": _usage(0.05),
            "evidence": _ev("wordstat.regions.distribution.get", _PRICING_LIMITS),
        }

    def top_requests(self, args: dict, context=None) -> dict:
        """GetTop: топ запросов за 30 дней и связанные фразы.

        Синхронный метод официального API: одна входная фраза на запрос,
        ``numPhrases`` — до 2000 строк ответа, ассоциации — до 20.
        Счётчики приходят строками (int64), приводим к int.
        """
        body = {
            "phrase": args.get("phrase"),
            "numPhrases": str(args.get("num_phrases", 50)),
            "regions": _regions(args.get("regions")),
            "devices": _devices(args.get("devices")),
        }
        payload = self._post(TOP_URL, body, context=context)
        rows = [
            {"phrase": item.get("phrase"), "count": _as_int(item.get("count"))}
            for item in _result_rows(payload, "phrase", "wordstat.top_requests.get")
        ]
        raw_associations = payload.get("associations") if isinstance(payload, dict) else None
        associations = [
            {"phrase": item.get("phrase"), "count": _as_int(item.get("count"))}
            for item in (raw_associations or [])
            if isinstance(item, dict)
        ]
        return {
            "phrase": args.get("phrase"),
            "rows": rows,
            "associations": associations,
            "total_count": _as_int(payload.get("totalCount")) if isinstance(payload, dict) else None,
            "partial": False,
            "usage": _usage(0.02),
            "evidence": _ev(
                "wordstat.top_requests.get",
                _PRICING_LIMITS + ["Внешние фразы — недоверенный контент"],
            ),
            "content_trust": "untrusted",
        }

    def dynamics(self, args: dict, context=None) -> dict:
        body = {
            "phrase": args.get("phrase"),
            "period": _enum(args.get("period"), _PERIOD_ENUM, "period"),
            "fromDate": _timestamp(args.get("from_date")),
            "toDate": _timestamp(args.get("to_date")),
            "regions": _regions(args.get("regions")),
            "devices": _devices(args.get("devices")),
        }
        payload = self._post(DYNAMICS_URL, body, context=context)
        rows = [
            {
                "period": item.get("date"),
                "value": _as_int(item.get("count")),
                "share": _as_float(item.get("share")),
            }
            for item in _result_rows(payload, "date", "wordstat.dynamics.get")
        ]
        return {
            "phrase": args.get("phrase"),
            "period": args.get("period"),
            "rows": rows,
            "partial": False,
            "usage": _usage(0.02),
            "evidence": _ev("wordstat.dynamics.get", _PRICING_LIMITS),
        }

    def glossary_get(self, args: dict) -> dict:
        terms = [
            {"key": "phrase", "label": "Фраза", "origin": "catalog", "api_value": "phrase"},
            {"key": "regions", "label": "Регионы", "origin": "catalog", "api_value": "regions"},
            {"key": "devices", "label": "Устройства", "origin": "catalog", "api_value": "devices"},
            {"key": "period", "label": "Период", "origin": "catalog", "api_value": "period"},
            {
                "key": "affinity_index",
                "label": "Индекс соответствия",
                "origin": "provider_docs",
                "api_value": "affinityIndex",
            },
        ]
        offset = int(args.get("offset", 0))
        limit = int(args.get("limit", 100))
        page = terms[offset : offset + limit]
        return {
            "terms": page,
            "next_offset": offset + limit if offset + limit < len(terms) else None,
            "partial": offset + limit < len(terms),
            "evidence": _local_reference("wordstat.glossary.get"),
        }

    def capabilities_list(self, args: dict) -> dict:
        return {
            "backend": "yandex-cloud",
            "actions": {
                "supported": [
                    "wordstat.regions.tree.get",
                    "wordstat.regions.resolve",
                    "wordstat.regions.distribution.get",
                    "wordstat.dynamics.get",
                    "wordstat.top_requests.get",
                ],
                "local_reference": [
                    "wordstat.glossary.get",
                    "wordstat.capabilities.list",
                    "wordstat.session.context",
                ],
                "unsupported": [
                    "wordstat.semantics.submit",
                    "wordstat.semantics.get",
                    "wordstat.semantics.rows.get",
                    "wordstat.semantics.download_url",
                ],
            },
            "limits": [
                "Подключено: wordstat.regions.tree.get, wordstat.regions.resolve, "
                "wordstat.regions.distribution.get, wordstat.dynamics.get",
                "Семантика wordstat.semantics.* не поддерживается: официальный API "
                "не предоставляет asynchronous queue, request_id или artifact rows",
                "Топ запросов и связи — wordstat.top_requests.get (GetTop)",
                "Квоты и цены не выдумываются: см. usage и limitations ответа",
            ],
            "evidence": _local_reference("wordstat.capabilities.list"),
        }

    def session_context(self, args: dict) -> dict:
        return {
            "owner": os.environ.get("MAIS_MCP_OWNER"),
            "connection_id": None,
            "connections": [],
            "requires_connection": False,
            "backend": "yandex-cloud",
            "folder_configured": bool(os.environ.get("YANDEX_FOLDER_ID")),
            "next_connection_offset": None,
            "evidence": _local_reference(
                "wordstat.session.context",
                ["Wordstat — безаккаунтный источник; connection_id всегда null"],
            ),
        }

    def _unsupported(self, action_id: str) -> None:
        raise ProviderError(
            "provider_unsupported",
            f"{action_id}: {UNSUPPORTED_SEMANTICS}",
            retryable=False,
            details={"action_id": action_id, "reason": "no_confirmed_official_endpoint"},
            request_state="not_sent",
            stage="validation",
        )

    def read(self, action_id: str, args: dict | None = None, context=None) -> dict:
        """Read-действие каталога Wordstat; неизвестное — KeyError."""
        args = dict(args or {})
        if action_id == "wordstat.regions.tree.get":
            return self.regions_tree(args, context=context)
        if action_id == "wordstat.regions.resolve":
            return self.regions_resolve(args, context=context)
        if action_id == "wordstat.regions.distribution.get":
            return self.regions_distribution(args, context=context)
        if action_id == "wordstat.top_requests.get":
            return self.top_requests(args, context=context)
        if action_id == "wordstat.dynamics.get":
            return self.dynamics(args, context=context)
        if action_id == "wordstat.glossary.get":
            return self.glossary_get(args)
        if action_id == "wordstat.capabilities.list":
            return self.capabilities_list(args)
        if action_id == "wordstat.session.context":
            return self.session_context(args)
        if action_id.startswith("wordstat.semantics."):
            self._unsupported(action_id)
        raise KeyError(action_id)

BACKEND = WordstatBackend()
