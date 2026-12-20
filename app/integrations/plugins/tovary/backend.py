"""Живой read-адаптер Yandex Merchants (Товары) API.

Документация (база): https://api.merchants.yandex.net (Merchants feeds API).
Токен читается из зашифрованного SecretStore по ref подключения и передаётся
только в заголовке ``Authorization: OAuth <token>``; в ответы и логи не попадает.

Только чтение (read-only MVP): список фидов и получение фида/статуса по id.
"""

from __future__ import annotations

from mais_mcp import evidence
from providers.yandex.common import ProviderError, request_json

BASE = "https://api.merchants.yandex.net"
EVIDENCE_SOURCE = "live://yandex-merchants"

READ_ACTIONS = {
    "tovary.feeds.list": "feeds_list",
    "tovary.feed.get": "feed_get",
}


def _invalid(message: str, field: str | None = None) -> ProviderError:
    return ProviderError(
        "invalid_input",
        message,
        retryable=False,
        details={"field": field} if field else None,
        request_state="not_sent",
        stage="validation",
    )


def _feed_id(args: dict, action_id: str) -> int:
    value = args.get("feed_id")
    if value is None or value == "" or isinstance(value, bool):
        raise _invalid(f"feed_id is required for {action_id}", "feed_id")
    if isinstance(value, float) and not value.is_integer():
        raise _invalid(f"feed_id must be a positive integer for {action_id}", "feed_id")
    try:
        feed_id = int(value)
    except (TypeError, ValueError):
        raise _invalid(
            f"feed_id must be a positive integer for {action_id}", "feed_id"
        ) from None
    if feed_id < 1:
        raise _invalid(f"feed_id must be a positive integer for {action_id}", "feed_id")
    return feed_id


def _as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _as_list(value) -> list:
    return value if isinstance(value, list) else []


def _extract_items(payload: dict, *keys: str) -> list[dict]:
    """Достаёт список объектов из типичных обёрток ответа Merchants API."""
    for key in keys:
        items = payload.get(key)
        if isinstance(items, list):
            return [item for item in items if isinstance(item, dict)]
    result = payload.get("result")
    if isinstance(result, dict):
        for key in keys:
            items = result.get(key)
            if isinstance(items, list):
                return [item for item in items if isinstance(item, dict)]
        # Некоторые ответы кладут список прямо в result.
        if isinstance(result.get("items"), list):
            return [item for item in result["items"] if isinstance(item, dict)]
    if isinstance(result, list):
        return [item for item in result if isinstance(item, dict)]
    data = payload.get("data")
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        for key in keys:
            items = data.get(key)
            if isinstance(items, list):
                return [item for item in items if isinstance(item, dict)]
    return []


def _extract_feed(payload: dict) -> dict:
    """Достаёт объект фида из типичных обёрток ответа."""
    for key in ("feed",):
        value = payload.get(key)
        if isinstance(value, dict):
            return value
    result = payload.get("result")
    if isinstance(result, dict):
        for key in ("feed",):
            value = result.get(key)
            if isinstance(value, dict):
                return value
        # Если result сам похож на объект фида.
        if result and ("id" in result or "feedId" in result or "status" in result):
            return result
    # Fallback: сам payload может быть фидом.
    if payload and ("id" in payload or "feedId" in payload or "status" in payload):
        # Не возвращаем обёртки со списками.
        if not any(isinstance(payload.get(k), list) for k in ("feeds", "items")):
            return payload
    return {}


class TovaryBackend:
    """Read-точка Yandex Merchants (Товары) API.

    Явный ``context`` (``ConnectionContext``) имеет приоритет над contextvars:
    токен читается по ``context.token_ref``. Без context поведение прежнее —
    явный токен конструктора или ``ACTIVE_TOKEN_REF``.
    """

    accepts_context = True

    def __init__(self, *, token: str = ""):
        self._token = token

    def _resolve_token(self, context=None) -> str:
        if context is not None:
            from providers.yandex.live import _token

            return _token(context.token_ref)
        if self._token:
            return self._token
        from providers.yandex.live import ACTIVE_TOKEN_REF, _token

        return _token(ACTIVE_TOKEN_REF.get())

    def _get(self, path: str, params: dict | None = None, context=None) -> dict:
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
            locator=f"tovary:{action_id}",
            authority="observed-response",
            confidence="high",
            limitations=(limitations or [])
            + ["Ответ Live API, не локальные тестовые данные"],
        )

    def feeds_list(self, args: dict | None = None, context=None) -> dict:
        _ = dict(args or {})
        payload = self._get("/v1/feeds", params=None, context=context)
        items = _extract_items(payload, "feeds", "items")
        limitations: list[str] = []
        if not items:
            limitations.append(
                "0 фидов доступно владельцу токена: пустой список, "
                "данные не подставлены"
            )
        out = {
            "items": items,
            "evidence": self._evidence("tovary.feeds.list", limitations),
        }
        # Пробрасываем paging/nextPageToken, если API их вернул.
        paging = payload.get("paging")
        if not isinstance(paging, dict):
            result = _as_dict(payload.get("result"))
            paging = result.get("paging")
        if isinstance(paging, dict):
            out["paging"] = paging
            next_page = paging.get("nextPageToken") or paging.get("next_page_token")
            if next_page:
                out["next_page_token"] = next_page
        return out

    def feed_get(self, args: dict | None = None, context=None) -> dict:
        args = dict(args or {})
        feed_id = _feed_id(args, "tovary.feed.get")
        payload = self._get(f"/v1/feeds/{feed_id}", params=None, context=context)
        feed = _extract_feed(payload)
        return {
            "feed": feed,
            "feed_id": feed_id,
            "evidence": self._evidence("tovary.feed.get"),
        }

    def read(self, action_id: str, args: dict | None = None, context=None) -> dict:
        """Read-действие каталога Tovary; неизвестное — KeyError."""
        method_name = READ_ACTIONS.get(action_id)
        if method_name is None:
            raise KeyError(action_id)
        return getattr(self, method_name)(dict(args or {}), context=context)


BACKEND = TovaryBackend()
