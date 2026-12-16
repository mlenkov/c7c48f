"""Живой адаптер Callibri: GET https://api.callibri.ru/site_get_statistics.

Секреты не хранятся в коде: user_email и site_id приходят из connection_id,
user_token читается из зашифрованного SecretStore по token_ref.

Источник полей: RoDL/callibri_loader (third-party), снято 2026-11-30.
Нужны реальные user_email/user_token/site_id — без них возвращается
предсказуемая ошибка provider_unavailable.
"""

from __future__ import annotations

import contextvars
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

from auth.secrets import SecretStore
from mcp import evidence
from providers.yandex.common import ProviderUnavailable, map_http_error

ACTIVE_USER_EMAIL = contextvars.ContextVar("callibri_user_email", default="")
ACTIVE_SITE_ID = contextvars.ContextVar("callibri_site_id", default=0)
ACTIVE_TOKEN_REF = contextvars.ContextVar("callibri_token_ref", default="callibri-token")

ROOT = Path(__file__).resolve().parents[2]
KEY_FILE = ROOT / ".secrets" / "encryption.key"
API_URL = "https://api.callibri.ru/site_get_statistics"


def _http_error(exc: urllib.error.HTTPError):
    try:
        detail = exc.read().decode("utf-8", errors="replace")
    except Exception:
        detail = str(exc)
    return map_http_error(exc.code, detail, getattr(exc, "headers", None))


def _token(token_ref: str | None = None) -> str:
    ref = ACTIVE_TOKEN_REF.get() if token_ref is None else token_ref
    key = os.environ.get("MAIS_MCP_TOKEN_ENCRYPTION_KEY", "")
    if not key and KEY_FILE.is_file():
        key = KEY_FILE.read_text(encoding="utf-8").strip()
    if not key:
        raise ProviderUnavailable("Token encryption key is not configured")
    value = SecretStore(ROOT / ".secrets" / f"{ref}.enc", key).get("access_token")
    if not value:
        raise ProviderUnavailable("Callibri token is not configured in encrypted storage")
    return value


def _chunks(date_from: str, date_to: str) -> list[tuple[str, str]]:
    """Разбить период на окна Callibri.

    Провайдер принимает окно ``site_get_statistics`` не больше 7 дней
    (docs/research/callibri-api.md), поэтому шаг — 6 дней + конечная дата.
    Задача требует окно ≤31 дня; 7 дней строже и безопаснее.
    """
    start = datetime.strptime(date_from, "%Y-%m-%d").date()
    end = datetime.strptime(date_to, "%Y-%m-%d").date()
    out = []
    cur = start
    while cur <= end:
        chunk_end = min(cur + timedelta(days=6), end)
        out.append((cur.strftime("%d.%m.%Y"), chunk_end.strftime("%d.%m.%Y")))
        cur = chunk_end + timedelta(days=1)
    return out


_last_call = [0.0]


def _throttle() -> None:
    now = time.monotonic()
    wait = 1.1 - (now - _last_call[0])
    if wait > 0:
        time.sleep(wait)
    _last_call[0] = time.monotonic()


def fetch_sites(user_email: str, token: str) -> list[dict]:
    """Проверка доступа и список проектов. Лимит Callibri — 1 запрос/сек."""
    if not user_email or not token:
        raise ProviderUnavailable("user_email and token are required")
    _throttle()
    url = "https://api.callibri.ru/get_sites?" + urllib.parse.urlencode(
        {"user_email": user_email, "user_token": token}
    )
    try:
        with urllib.request.urlopen(url, timeout=30) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise _http_error(exc) from exc
    except urllib.error.URLError as exc:
        raise ProviderUnavailable(
            f"Callibri network error: {exc.reason}",
            request_state="sent",
            stage="provider",
        ) from exc
    except json.JSONDecodeError as exc:
        raise ProviderUnavailable(
            "Callibri returned invalid JSON",
            request_state="sent",
            stage="provider",
        ) from exc
    if payload.get("code") not in (200, None):
        raise ProviderUnavailable(f"Callibri error: {payload.get('message', payload.get('code'))}")
    return payload.get("sites", [])


def _statistics_payload(
    user_email: str,
    token: str,
    site_id: int,
    date1: str,
    date2: str,
) -> dict:
    params = {
        "user_email": user_email, "user_token": token,
        "site_id": site_id, "date1": date1, "date2": date2,
    }
    url = API_URL + "?" + urllib.parse.urlencode(params)
    _throttle()
    for attempt in range(5):
        try:
            with urllib.request.urlopen(url, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 429 and attempt < 4:
                time.sleep(5 * (attempt + 1))
                continue
            raise _http_error(exc) from exc
        except urllib.error.URLError as exc:
            raise ProviderUnavailable(
                f"Callibri network error: {exc.reason}",
                request_state="sent",
                stage="provider",
            ) from exc
        except json.JSONDecodeError as exc:
            raise ProviderUnavailable(
                "Callibri returned invalid JSON",
                request_state="sent",
                stage="provider",
            ) from exc
    raise ProviderUnavailable(
        "Callibri rate limit persisted after retries",
        request_state="sent",
        stage="provider",
    )


def _masked(row: dict, kind: str | None = None) -> dict:
    row = dict(row)
    if kind:
        row["kind"] = kind
    for pii in ("phone", "email", "name", "comment"):
        if pii in row and row[pii]:
            row[pii] = "***"
    return row


def _provider_total(payload: dict) -> int | None:
    """Число строк, которое провайдер сообщил для окна, если оно есть."""
    value = payload.get("total")
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class LiveBackend:
    def sites(
        self,
        arguments: dict,
        action_id: str = "",
        *,
        user_email: str | None = None,
        token_ref: str | None = None,
    ) -> dict:
        email = ACTIVE_USER_EMAIL.get() if user_email is None else user_email
        token = _token(token_ref)
        if not email:
            raise ProviderUnavailable("connection_id must provide user_email")
        return {
            "items": fetch_sites(email, token),
            "evidence": self._ev("callibri.get_sites", ["Список проектов Callibri"]),
        }

    def _ev(self, locator: str, limitations: list[str] | None = None) -> dict:
        return evidence.make(
            source="live://callibri-api", locator=locator, authority="observed-response",
            confidence="high", limitations=(limitations or []) + ["Ответ Callibri API"],
        )

    def statistics(
        self,
        arguments: dict,
        action_id: str = "callibri.calls.list",
        *,
        user_email: str | None = None,
        site_id: int | None = None,
        token_ref: str | None = None,
    ) -> dict:
        email = ACTIVE_USER_EMAIL.get() if user_email is None else user_email
        site = ACTIVE_SITE_ID.get() if site_id is None else site_id
        if not email or not site:
            raise ProviderUnavailable("connection_id must provide user_email and site_id")
        token = _token(token_ref)
        if not token:
            raise ProviderUnavailable("Callibri token is not configured in encrypted storage")
        rows = []
        reported_total = 0
        has_reported_total = False
        for d1, d2 in _chunks(arguments["date_from"], arguments["date_to"]):
            payload = _statistics_payload(email, token, site, d1, d2)
            total = _provider_total(payload)
            if total is not None:
                reported_total += total
                has_reported_total = True
            channels = payload.get("channels_statistics")
            if channels is None:
                # Некоторые ответы (и тестовые фикстуры) отдают items на верхнем уровне.
                rows.extend(_masked(row) for row in (payload.get("items") or []))
                continue
            for channel in channels:
                for kind in ("calls", "feedbacks", "chats"):
                    for row in channel.get(kind, []) or []:
                        rows.append(_masked(row, kind))
        if action_id == "callibri.calls.list":
            # calls.list — только звонки; строки без kind приходят из top-level items.
            rows = [r for r in rows if r.get("kind") in (None, "calls")]
        elif action_id == "callibri.leads.list":
            rows = [r for r in rows if r.get("is_lid")]
        collected = len(rows)
        total = reported_total if has_reported_total else collected
        offset = arguments.get("offset", 0)
        limit = arguments.get("limit", 100)
        page_end = offset + limit
        has_more = page_end < collected
        provider_shortfall = has_reported_total and reported_total > collected
        limitations = ["Внешние тексты недоверенны"]
        if provider_shortfall:
            limitations.append(
                f"Провайдер сообщил больше строк, чем собрано: {reported_total} > {collected}"
            )
        return {
            "items": rows[offset:page_end],
            "total": total,
            "next_offset": page_end if has_more else None,
            "partial": has_more or provider_shortfall,
            "evidence": self._ev("callibri.site_get_statistics", limitations),
            "content_trust": "untrusted",
        }


class CallibriBackend:
    """Единая read-точка Callibri; оборачивает LiveBackend.

    Явный ``context`` (``ConnectionContext``) имеет приоритет над contextvars:
    из него берутся ``account_ref`` (user_email), ``site_id`` и ``token_ref``.
    Без context поведение прежнее — значения читаются из ``ACTIVE_*``, поэтому
    прямые вызовы и старые тесты продолжают работать.
    """

    accepts_context = True

    def __init__(self, live: LiveBackend | None = None):
        self._live = live or LiveBackend()

    @staticmethod
    def _context_values(context) -> dict:
        """Поля подключения из явного контекста; ``None`` — брать из contextvars."""
        if context is None:
            return {}
        return {
            "user_email": context.account_ref,
            "site_id": int(context.site_id or 0),
            "token_ref": context.token_ref,
        }

    def read(self, action_id: str, args: dict | None = None, context=None) -> dict:
        arguments = args or {}
        values = self._context_values(context)
        if action_id == "callibri.sites.list":
            return self._live.sites(
                arguments,
                action_id,
                user_email=values.get("user_email"),
                token_ref=values.get("token_ref"),
            )
        if action_id in ("callibri.calls.list", "callibri.leads.list"):
            return self._live.statistics(
                arguments,
                action_id,
                user_email=values.get("user_email"),
                site_id=values.get("site_id"),
                token_ref=values.get("token_ref"),
            )
        raise ProviderUnavailable(f"Unsupported Callibri action: {action_id}")

    # Совместимость со старым фасадом LiveBackend.
    def sites(self, arguments: dict, action_id: str = "") -> dict:
        return self._live.sites(arguments, action_id)

    def statistics(self, arguments: dict, action_id: str = "callibri.calls.list") -> dict:
        return self._live.statistics(arguments, action_id)


BACKEND = CallibriBackend()

