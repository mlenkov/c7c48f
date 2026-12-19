"""Read-only live adapter for VK Ads (VK Реклама) API.

T-5.4 / ADR-09: first new integration, proves architecture without handlers edits.

Safety:
- Access token is read from SecretStore by token_ref only; never logged or returned.
- Read-only allowlist: only READ_ACTIONS are dispatched.
- MAIS_MCP_VK_ADS_ENABLED defaults to "0" (off) until smoke is confirmed.
- Explicit ConnectionContext has priority over contextvars.

API reference (official): https://ads.vk.com/help/articles/help_api
Base URL defaults to https://ads.vk.com/api/v2 (overridable by VK_ADS_API_BASE).
"""

from __future__ import annotations

import json
import os
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from mais_mcp import evidence
from providers.yandex.common import DEFAULT_TIMEOUT, ProviderError, map_http_error, redact

DEFAULT_BASE = "https://ads.vk.com/api/v2"
EVIDENCE_SOURCE = "live://vk-ads"

# Read-only allowlist (T-5.4). No write/delete methods exist.
READ_ACTIONS: dict[str, dict[str, Any]] = {
    "vk_ads.account.get": {"method": "GET", "path": "/user.json"},
    "vk_ads.clients.list": {"method": "GET", "path": "/agency/clients.json"},
    "vk_ads.campaigns.list": {"method": "GET", "path": "/ad_plans.json"},
    "vk_ads.campaigns.get": {"method": "GET", "path": "/ad_plans/{campaign_id}.json", "id_field": "campaign_id"},
    "vk_ads.ad_groups.list": {"method": "GET", "path": "/ad_groups.json"},
    "vk_ads.ad_groups.get": {"method": "GET", "path": "/ad_groups/{ad_group_id}.json", "id_field": "ad_group_id"},
    "vk_ads.ads.list": {"method": "GET", "path": "/banners.json"},
    "vk_ads.ads.get": {"method": "GET", "path": "/banners/{ad_id}.json", "id_field": "ad_id"},
    "vk_ads.statistics.get": {"method": "GET", "path": "/statistics/{object_type}/{id}/day.json", "kind": "statistics"},
    "vk_ads.demographics.get": {"method": "GET", "path": "/statistics/{object_type}/{id}/day.json", "kind": "demographics"},
    "vk_ads.countries.list": {"method": "GET", "path": "/dictionaries/countries.json"},
    "vk_ads.regions.list": {"method": "GET", "path": "/dictionaries/regions.json"},
}

_ALLOWED_WRITE_MARKERS = ("create", "update", "delete", "remove", "mute", "pause", "start", "stop", "write")
_BASE_LIMITATIONS = ["Ответ Live API VK Рекламы, не локальные тестовые данные"]


def _enabled() -> bool:
    return os.environ.get("MAIS_MCP_VK_ADS_ENABLED", "0").strip() == "1"


def _base() -> str:
    base = (os.environ.get("VK_ADS_API_BASE") or DEFAULT_BASE).strip()
    return base.rstrip("/")


def _invalid(message: str, field: str | None = None) -> ProviderError:
    return ProviderError(
        "invalid_input",
        message,
        retryable=False,
        details={"field": field} if field else None,
        request_state="not_sent",
        stage="validation",
    )


def _token(token_ref: str) -> str:
    from providers.yandex.live import _token as resolve

    return resolve(token_ref)


def _assert_read_only(action_id: str) -> dict[str, Any]:
    spec = READ_ACTIONS.get(action_id)
    if spec is None:
        # Defensive: never allow an unknown/unmapped action to be executed as live.
        # This also blocks any write/delete action_id even if it slips into catalog.
        lower = action_id.lower()
        if any(marker in lower for marker in _ALLOWED_WRITE_MARKERS):
            raise _invalid(f"Action is not allowed in VK Ads read-only wave: {action_id}")
        raise ProviderError(
            "provider_unavailable",
            f"VK Ads read action is not implemented: {action_id}",
            retryable=False,
            details={"action_id": action_id},
            request_state="not_sent",
            stage="validation",
        )
    if spec.get("method") != "GET":
        raise _invalid(f"Action is not allowed in VK Ads read-only wave: {action_id}")
    return spec


def _int_or_str(args: dict, field: str, *, required: bool) -> str | None:
    value = args.get(field)
    if value is None or value == "":
        if required:
            raise _invalid(f"{field} is required", field)
        return None
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise _invalid(f"{field} must be an integer or string", field)
    text = str(value).strip()
    if not text:
        if required:
            raise _invalid(f"{field} is required", field)
        return None
    return text


def _date(args: dict, field: str) -> str:
    value = args.get(field)
    if not isinstance(value, str) or not value.strip():
        raise _invalid(f"{field} is required (YYYY-MM-DD)", field)
    text = value.strip()
    # Minimal validation: format guard, no heavy parsing.
    parts = text.split("-")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        raise _invalid(f"{field} must be YYYY-MM-DD", field)
    return text


def _paging(args: dict) -> dict[str, str]:
    params: dict[str, str] = {}
    limit = args.get("limit")
    offset = args.get("offset")
    if limit is not None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 500:
            raise _invalid("limit must be an integer in 1..500", "limit")
        params["limit"] = str(limit)
    if offset is not None:
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise _invalid("offset must be an integer >= 0", "offset")
        params["offset"] = str(offset)
    return params


def _request_json(
    method: str,
    url: str,
    *,
    token: str,
    params: dict[str, str] | None = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> Any:
    full = url
    if params:
        full = f"{url}?{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(
        full,
        data=None,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        },
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", errors="replace")
        except Exception:
            detail = str(exc)
        raise map_http_error(exc.code, detail, getattr(exc, "headers", None)) from exc
    except urllib.error.URLError as exc:
        raise ProviderError(
            "provider_unavailable",
            redact(f"VK Ads network error: {exc.reason}"),
            retryable=True,
            request_state="sent",
            stage="provider",
        ) from exc
    except (TimeoutError, socket.timeout) as exc:
        raise ProviderError(
            "provider_unavailable",
            redact(f"VK Ads timeout: {exc}"),
            retryable=True,
            request_state="sent",
            stage="provider",
        ) from exc
    if not raw.strip():
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ProviderError(
            "provider_error",
            "VK Ads returned invalid JSON",
            retryable=False,
            details={"action": "parse_json"},
            request_state="sent",
            stage="provider",
        ) from exc


def _ev(action_id: str, locator: str, limitations: list[str] | None = None) -> dict:
    return evidence.make(
        source=EVIDENCE_SOURCE,
        locator=locator,
        authority="observed-response",
        confidence="high",
        limitations=list(_BASE_LIMITATIONS) + list(limitations or []),
    )


def _normalize_items(payload: Any) -> dict:
    if isinstance(payload, list):
        return {"items": payload, "count": len(payload)}
    if isinstance(payload, dict):
        # common VK Ads shapes: {"items":[...], "count":N} or {"items":{...}}
        if "items" in payload:
            out = {"items": payload.get("items")}
            if "count" in payload:
                out["count"] = payload.get("count")
            return out
        return {"item": payload}
    return {"value": payload}


class VkAdsBackend:
    """Read-only VK Ads backend.

    `accepts_context=True` so handlers pass ConnectionContext explicitly.
    """

    accepts_context = True

    def __init__(self, *, base: str | None = None, timeout: int = DEFAULT_TIMEOUT):
        self.base = (base or _base()).rstrip("/")
        self.timeout = timeout

    def read(self, action_id: str, args: dict, *, context=None) -> dict:
        if not _enabled():
            raise ProviderError(
                "provider_unavailable",
                "VK Ads integration is disabled (set MAIS_MCP_VK_ADS_ENABLED=1 after smoke)",
                retryable=False,
                details={"action_id": action_id, "flag": "MAIS_MCP_VK_ADS_ENABLED"},
                request_state="not_sent",
                stage="validation",
            )
        spec = _assert_read_only(action_id)
        if context is None:
            raise _invalid("connection context is required")
        token_ref = (getattr(context, "token_ref", "") or "").strip()
        if not token_ref:
            raise ProviderError(
                "provider_unavailable",
                f"Provider token is not configured for this connection ({action_id}).",
                retryable=False,
                details={"action_id": action_id, "reason": "token_missing"},
                request_state="not_sent",
                stage="validation",
            )
        token = _token(token_ref)

        path = spec["path"]
        params: dict[str, str] = {}
        if spec.get("id_field"):
            field = spec["id_field"]
            ident = _int_or_str(args, field, required=True)
            path = path.replace("{" + field + "}", urllib.parse.quote(str(ident), safe=""))

        if spec.get("kind") in ("statistics", "demographics"):
            object_type = _int_or_str(args, "object_type", required=True)
            ident = _int_or_str(args, "id", required=True)
            path = path.replace("{object_type}", urllib.parse.quote(str(object_type), safe=""))
            path = path.replace("{id}", urllib.parse.quote(str(ident), safe=""))
            params["date_from"] = _date(args, "date_from")
            params["date_to"] = _date(args, "date_to")
            metrics = args.get("metrics")
            if metrics is not None:
                if not isinstance(metrics, list) or not all(isinstance(m, str) and m.strip() for m in metrics):
                    raise _invalid("metrics must be an array of strings", "metrics")
                params["metrics"] = ",".join(m.strip() for m in metrics)
        else:
            params.update(_paging(args))
            for key in ("campaign_id", "ad_group_id", "country_id", "client_id"):
                if key in args and args[key] not in (None, ""):
                    val = _int_or_str(args, key, required=False)
                    if val is not None:
                        # campaign_id/ad_group_id are filters for list endpoints.
                        params[key] = val

        url = self.base + path
        payload = _request_json(spec["method"], url, token=token, params=params, timeout=self.timeout)
        result = _normalize_items(payload)
        result["evidence"] = _ev(action_id, f"vk_ads:{action_id}")
        return result


BACKEND = VkAdsBackend()
