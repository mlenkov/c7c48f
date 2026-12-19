"""Живой read-адаптер API Яндекс Аудиторий (P5).

Официальная документация: https://yandex.ru/dev/audience/ru/
Токен читается из зашифрованного SecretStore по ref подключения и передаётся
только в заголовке `Authorization: OAuth <token>`; в ответы и логи не попадает.

Подключены только чтение сегментов и аккаунтов. API не отдаёт общее число
сегментов, поэтому `total` — размер текущей страницы, а `next_offset`
выставляется только при полной странице. Тяжёлые вложенные поля (например,
`polygons` геосегментов) отбрасываются по белому списку.
"""

from __future__ import annotations

from mais_mcp import evidence
from providers.yandex.common import ProviderError, request_json

BASE = "https://api-audience.yandex.ru"
EVIDENCE_SOURCE = "live://yandex-audience"
SEGMENTS_PATH = "/v1/management/segments"
ACCOUNTS_PATH = "/v1/management/accounts"

DEFAULT_LIMIT = 100
MIN_LIMIT = 1
MAX_LIMIT = 10000

SEGMENT_FIELDS = (
    "type",
    "id",
    "name",
    "status",
    "create_time",
    "owner",
    "pixel_id",
    "metrika_segment_id",
    "app_metrica_segment_id",
    "hashed",
    "used_hashing_alg",
    "content_type",
)
ACCOUNT_FIELDS = ("user_login", "perm", "created_at")

READ_ACTIONS = {
    "audience.segments.list": "segments_list",
    "audience.accounts.list": "accounts_list",
}

_TOTAL_LIMITATION = (
    "total вычислен по странице, API не отдаёт общее число сегментов"
)


def _invalid(message: str, field: str) -> ProviderError:
    """Ошибка входных данных до отправки запроса в провайдер."""
    return ProviderError(
        "invalid_input",
        message,
        retryable=False,
        details={"field": field},
        request_state="not_sent",
        stage="validation",
    )


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _int_arg(
    args: dict,
    field: str,
    *,
    default: int | None,
    minimum: int,
    maximum: int | None = None,
) -> int | None:
    """Целочисленный аргумент с границами; None — не задан."""
    value = args.get(field)
    if value is None:
        return default
    if not _is_int(value):
        raise _invalid(f"{field} must be an integer", field)
    if value < minimum or (maximum is not None and value > maximum):
        bounds = f"{minimum}..{maximum}" if maximum is not None else f">= {minimum}"
        raise _invalid(f"{field} must be in {bounds}", field)
    return value


def _project(item: dict, fields: tuple[str, ...]) -> dict:
    """Белый список полей: отсутствующие не выдумываются, вложенные отбрасываются."""
    if not isinstance(item, dict):
        return {}
    return {name: item[name] for name in fields if name in item}


def _items(payload, key: str, action_id: str) -> list[dict]:
    """Официальный ответ — объект с массивом; иной shape — ошибка, не пустой успех."""
    if not isinstance(payload, dict) or not isinstance(payload.get(key), list):
        raise ProviderError(
            "provider_error",
            f"Audience returned an unrecognised response shape for {action_id}",
            retryable=False,
            details={"action_id": action_id, "expected": key},
            request_state="sent",
            stage="provider",
        )
    return [item for item in payload[key] if isinstance(item, dict)]


class AudienceBackend:
    """Read-точка Яндекс Аудиторий.

    Явный ``context`` (``ConnectionContext``) имеет приоритет над contextvars:
    токен читается по ``context.token_ref``. Без context поведение прежнее —
    явный токен конструктора или ``ACTIVE_TOKEN_REF``.
    """

    accepts_context = True

    def __init__(self, *, token: str = ""):
        self._token = token

    def _resolve_token(self, context=None) -> str:
        """Токен: явный контекст, конструктор или ленивый live-контекст.

        Импорт внутри метода разрывает возможный цикл
        providers.yandex.live -> audience -> live. Пустой ``context.token_ref``
        не подменяется ambient-значением: это ошибка подключения.
        """
        if context is not None:
            from providers.yandex.live import _token

            return _token(context.token_ref)
        if self._token:
            return self._token
        from providers.yandex.live import ACTIVE_TOKEN_REF, _token

        return _token(ACTIVE_TOKEN_REF.get())

    def _get(self, path: str, params: dict | None, context=None) -> dict:
        data = request_json(
            BASE + path,
            token=self._resolve_token(context),
            auth_header="OAuth",
            params=params,
            data=None,
        )
        return data if isinstance(data, dict) else {}

    def _evidence(self, action_id: str, limitations: list[str] | None = None) -> dict:
        return evidence.make(
            source=EVIDENCE_SOURCE,
            locator=f"audience:{action_id}",
            authority="observed-response",
            confidence="high",
            limitations=(limitations or [])
            + ["Ответ Live API, не локальные тестовые данные"],
        )

    def segments_list(self, args: dict, context=None) -> dict:
        limit = _int_arg(
            args, "limit", default=DEFAULT_LIMIT, minimum=MIN_LIMIT, maximum=MAX_LIMIT
        )
        offset = _int_arg(args, "offset", default=0, minimum=0)
        pixel = _int_arg(args, "pixel", default=None, minimum=1)
        params: dict = {"limit": limit, "offset": offset}
        if pixel is not None:
            params["pixel"] = pixel

        payload = self._get(SEGMENTS_PATH, params, context)
        segments = _items(payload, "segments", "audience.segments.list")
        items = [_project(segment, SEGMENT_FIELDS) for segment in segments]
        total = len(items)
        return {
            "items": items,
            "limit": limit,
            "offset": offset,
            "pixel": pixel,
            "total": total,
            "next_offset": offset + limit if total == limit else None,
            "evidence": self._evidence("audience.segments.list", [_TOTAL_LIMITATION]),
        }

    def accounts_list(self, args: dict, context=None) -> dict:
        payload = self._get(ACCOUNTS_PATH, None, context)
        accounts = _items(payload, "accounts", "audience.accounts.list")
        return {
            "items": [_project(account, ACCOUNT_FIELDS) for account in accounts],
            "evidence": self._evidence("audience.accounts.list"),
        }

    def read(self, action_id: str, args: dict | None = None, context=None) -> dict:
        """Read-действие каталога Аудиторий; неизвестное — KeyError."""
        method_name = READ_ACTIONS.get(action_id)
        if method_name is None:
            raise KeyError(action_id)
        return getattr(self, method_name)(dict(args or {}), context=context)

BACKEND = AudienceBackend()
