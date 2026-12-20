"""Read-only backend for Yandex MediaMetrica (AdMetrica) API.

Документация: https://yandex.ru/dev/admetrica/
Базовый URL API: https://api.media.metrika.yandex.net

Реализованы только безопасные read-действия. Токен передаётся только в
заголовке OAuth и никогда не попадает в ответы/логи.
"""

from __future__ import annotations

import re
from datetime import date

from mais_mcp import evidence
from providers.yandex.common import ProviderError, request_json

BASE = "https://api.media.metrika.yandex.net"
EVIDENCE_SOURCE = "live://yandex-mediametrica"
CLIENTS_PATH = "/v1/clients"
CAMPAIGNS_PATH = "/v1/campaigns"
REPORT_PATH = "/v1/stat/data"

DEFAULT_LIMIT = 100
MIN_LIMIT = 1
MAX_LIMIT = 1000
MAX_REPORT_DAYS = 366

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ID_RE = re.compile(r"^[A-Za-z0-9:_-]{1,128}$")

READ_ACTIONS = {
    "mediametrica.clients.list": "clients_list",
    "mediametrica.campaigns.list": "campaigns_list",
    "mediametrica.campaign.get": "campaign_get",
    "mediametrica.report.get": "report_get",
}


def _invalid(message: str, field: str | None = None) -> ProviderError:
    """Ошибка входных данных до отправки запроса в провайдер."""
    return ProviderError(
        "invalid_input",
        message,
        retryable=False,
        details={"field": field} if field else None,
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
    value = args.get(field)
    if value is None:
        return default
    if not _is_int(value):
        raise _invalid(f"{field} must be an integer", field)
    if value < minimum or (maximum is not None and value > maximum):
        bounds = f"{minimum}..{maximum}" if maximum is not None else f">= {minimum}"
        raise _invalid(f"{field} must be in {bounds}", field)
    return value


def _str_id_arg(args: dict, field: str, *, required: bool = False) -> str | None:
    value = args.get(field)
    if value is None or value == "":
        if required:
            raise _invalid(f"{field} is required", field)
        return None
    if _is_int(value):
        if value < 1:
            raise _invalid(f"{field} must be a positive integer", field)
        return str(value)
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise _invalid(f"{field} must be a safe identifier string", field)
    return value


def _date_arg(args: dict, field: str) -> date:
    value = args.get(field)
    if not isinstance(value, str) or not _DATE_RE.fullmatch(value):
        raise _invalid(f"{field} must be an ISO date (YYYY-MM-DD)", field)
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise _invalid(f"{field} must be an ISO date (YYYY-MM-DD)", field) from None


def _items(payload, *keys: str) -> list[dict]:
    """Извлечь список элементов из известной формы ответа."""
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    for key in keys:
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    result = payload.get("result")
    if isinstance(result, list):
        return [item for item in result if isinstance(item, dict)]
    if isinstance(result, dict):
        for key in keys:
            value = result.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
    return []


def _object(payload) -> dict:
    if isinstance(payload, dict):
        result = payload.get("result")
        if isinstance(result, dict):
            return result
        return payload
    return {}


class MediaMetricaBackend:
    """Read-only точка MediaMetrica.

    Явный ``context`` (``ConnectionContext``) имеет приоритет над contextvars:
    токен читается по ``context.token_ref``. Без context — явный токен
    конструктора или ``ACTIVE_TOKEN_REF``.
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

    def _get(self, path: str, params: dict | None = None, context=None) -> dict | list:
        data = request_json(
            BASE + path,
            token=self._resolve_token(context),
            auth_header="OAuth",
            params=params,
            data=None,
        )
        if isinstance(data, (dict, list)):
            return data
        return {}

    def _evidence(self, action_id: str, limitations: list[str] | None = None) -> dict:
        return evidence.make(
            source=EVIDENCE_SOURCE,
            locator=f"mediametrica:{action_id}",
            authority="observed-response",
            confidence="high",
            limitations=(limitations or [])
            + ["Ответ Live API, не локальные тестовые данные"],
        )

    def clients_list(self, args: dict, context=None) -> dict:
        limit = _int_arg(
            args, "limit", default=DEFAULT_LIMIT, minimum=MIN_LIMIT, maximum=MAX_LIMIT
        )
        offset = _int_arg(args, "offset", default=0, minimum=0)
        params: dict = {"limit": limit, "offset": offset}

        payload = self._get(CLIENTS_PATH, params, context)
        items = _items(payload, "clients", "items", "data")
        limitations: list[str] = []
        if not items and isinstance(payload, dict):
            raw_keys = sorted(str(k) for k in payload.keys())[:10]
            if raw_keys and not any(k in payload for k in ("clients", "items", "data", "result")):
                limitations.append(
                    "Ответ API не содержит ожидаемого массива clients/items; "
                    "проверьте формат ответа провайдера"
                )
        return {
            "items": items,
            "limit": limit,
            "offset": offset,
            "total": len(items),
            "next_offset": offset + limit if len(items) == limit else None,
            "evidence": self._evidence("mediametrica.clients.list", limitations),
        }

    def campaigns_list(self, args: dict, context=None) -> dict:
        limit = _int_arg(
            args, "limit", default=DEFAULT_LIMIT, minimum=MIN_LIMIT, maximum=MAX_LIMIT
        )
        offset = _int_arg(args, "offset", default=0, minimum=0)
        client_id = _str_id_arg(args, "client_id")
        params: dict = {"limit": limit, "offset": offset}
        if client_id is not None:
            params["client_id"] = client_id

        payload = self._get(CAMPAIGNS_PATH, params, context)
        items = _items(payload, "campaigns", "items", "data")
        limitations: list[str] = []
        if not items and isinstance(payload, dict):
            raw_keys = sorted(str(k) for k in payload.keys())[:10]
            if raw_keys and not any(k in payload for k in ("campaigns", "items", "data", "result")):
                limitations.append(
                    "Ответ API не содержит ожидаемого массива campaigns/items; "
                    "проверьте формат ответа провайдера"
                )
        return {
            "items": items,
            "client_id": client_id,
            "limit": limit,
            "offset": offset,
            "total": len(items),
            "next_offset": offset + limit if len(items) == limit else None,
            "evidence": self._evidence("mediametrica.campaigns.list", limitations),
        }

    def campaign_get(self, args: dict, context=None) -> dict:
        campaign_id = _str_id_arg(args, "campaign_id", required=True)
        payload = self._get(f"{CAMPAIGNS_PATH}/{campaign_id}", None, context)
        item = _object(payload)
        return {
            "campaign_id": campaign_id,
            "item": item,
            "evidence": self._evidence("mediametrica.campaign.get"),
        }

    def report_get(self, args: dict, context=None) -> dict:
        date_from = _date_arg(args, "date_from")
        date_to = _date_arg(args, "date_to")
        if date_from > date_to:
            raise _invalid("date_from must be <= date_to", "date_from")
        if (date_to - date_from).days > MAX_REPORT_DAYS:
            raise _invalid(
                f"report period must be at most {MAX_REPORT_DAYS} days", "date_to"
            )

        limit = _int_arg(
            args, "limit", default=DEFAULT_LIMIT, minimum=MIN_LIMIT, maximum=MAX_LIMIT
        )
        offset = _int_arg(args, "offset", default=0, minimum=0)
        campaign_id = _str_id_arg(args, "campaign_id")
        client_id = _str_id_arg(args, "client_id")
        group = args.get("group")
        if group is not None and (not isinstance(group, str) or not _ID_RE.fullmatch(group)):
            raise _invalid("group must be a safe identifier string", "group")

        params: dict = {
            "date1": args["date_from"],
            "date2": args["date_to"],
            "limit": limit,
            "offset": offset,
        }
        if campaign_id is not None:
            params["campaign_id"] = campaign_id
        if client_id is not None:
            params["client_id"] = client_id
        if group is not None:
            params["group"] = group

        payload = self._get(REPORT_PATH, params, context)
        rows = _items(payload, "data", "rows", "items", "result")
        limitations: list[str] = []
        if not rows and isinstance(payload, dict):
            raw_keys = sorted(str(k) for k in payload.keys())[:10]
            if raw_keys and not any(k in payload for k in ("data", "rows", "items", "result", "totals")):
                limitations.append(
                    "Ответ API не содержит ожидаемого массива data/rows; "
                    "проверьте формат ответа провайдера"
                )
        totals = payload.get("totals") if isinstance(payload, dict) else None
        out = {
            "rows": rows,
            "date_from": args["date_from"],
            "date_to": args["date_to"],
            "campaign_id": campaign_id,
            "client_id": client_id,
            "group": group,
            "limit": limit,
            "offset": offset,
            "total": len(rows),
            "next_offset": offset + limit if len(rows) == limit else None,
            "evidence": self._evidence("mediametrica.report.get", limitations),
        }
        if isinstance(totals, dict):
            out["totals"] = totals
        return out

    def read(self, action_id: str, args: dict | None = None, context=None) -> dict:
        """Read-действие каталога MediaMetrica; неизвестное — KeyError."""
        method_name = READ_ACTIONS.get(action_id)
        if method_name is None:
            raise KeyError(action_id)
        return getattr(self, method_name)(dict(args or {}), context=context)


BACKEND = MediaMetricaBackend()
