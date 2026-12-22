"""Per-integration settings (non-secret) stored in DB.

Table: integration_settings(plugin_code, key, value JSON, updated_at, updated_by).

No secrets must be stored here. Keys are allowlisted; values are validated.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from typing import Any

from storage import db

# Known non-secret setting keys. Extending this requires explicit validation.
# Secrets (client_secret/secret_enc/token/password) must NEVER be stored here.
_ALLOWED_KEYS: dict[str, set[str]] = {
    "oauth_flow": {"code_flow", "web_redirect"},
}

# Keys that accept free-form validated values (not from a fixed enum).
_FREEFORM_STRING_KEYS: set[str] = {"client_id", "scopes"}
_BOOL_KEYS: set[str] = {"enabled"}
_SECRET_KEY_MARKERS = ("secret", "token", "password")

# Default oauth_flow per source (current behavior, byte-compatible).
# direct uses code flow (no web callback app); yandex sources use web redirect.
_DEFAULT_OAUTH_FLOW: dict[str, str] = {
    "direct": "code_flow",
    "direct2": "code_flow",
    "metrica": "web_redirect",
    "disk": "web_redirect",
    "audience": "web_redirect",
    "appmetrica": "web_redirect",
    "webmaster": "web_redirect",
    "market": "web_redirect",
    "mediametrica": "web_redirect",
    "tovary": "web_redirect",
    "spravochnik": "web_redirect",
}

_CACHE_TTL_SECONDS = 30
_cache: dict[tuple[str, str], tuple[float, Any]] = {}


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _is_secret_key(key: str) -> bool:
    lowered = key.lower()
    return any(marker in lowered for marker in _SECRET_KEY_MARKERS)


def _require_key(key: str) -> None:
    if _is_secret_key(key):
        raise ValueError(f"Secret setting is not allowed in integration_settings: {key}")
    if key not in _ALLOWED_KEYS and key not in _FREEFORM_STRING_KEYS and key not in _BOOL_KEYS:
        raise ValueError(f"Unknown integration setting: {key}")


def _validate_value(key: str, value: Any) -> Any:
    _require_key(key)
    if key in _ALLOWED_KEYS:
        allowed = _ALLOWED_KEYS[key]
        if not isinstance(value, str) or value not in allowed:
            raise ValueError(
                f"Invalid value for {key}: {value!r} (allowed: {', '.join(sorted(allowed))})"
            )
        return value
    if key in _BOOL_KEYS:
        if isinstance(value, bool):
            return value
        if isinstance(value, int) and value in (0, 1):
            return bool(value)
        raise ValueError(f"Invalid value for {key}: {value!r} (allowed: true/false)")
    # free-form string
    if not isinstance(value, str):
        raise ValueError(f"Invalid value for {key}: {value!r} (expected string)")
    return value


def allowed_keys() -> dict[str, set[str]]:
    builtin_set = __builtins__["set"] if isinstance(__builtins__, dict) else __builtins__.set
    return {k: builtin_set(v) for k, v in _ALLOWED_KEYS.items()}


def _cache_get(plugin_code: str, key: str) -> tuple[bool, Any]:
    item = _cache.get((plugin_code, key))
    if item is None:
        return False, None
    ts, value = item
    if time.monotonic() - ts > _CACHE_TTL_SECONDS:
        _cache.pop((plugin_code, key), None)
        return False, None
    return True, value


def _cache_set(plugin_code: str, key: str, value: Any) -> None:
    _cache[(plugin_code, key)] = (time.monotonic(), value)


def _cache_clear(plugin_code: str | None = None, key: str | None = None) -> None:
    if plugin_code is None:
        _cache.clear()
        return
    for k in list(_cache):
        if k[0] == plugin_code and (key is None or k[1] == key):
            _cache.pop(k, None)


def clear_cache() -> None:
    """Clear in-process settings cache (tests / process hooks)."""
    _cache.clear()


def get(plugin_code: str, key: str, default: Any = None) -> Any:
    """Read a setting value (JSON-decoded). Returns default when absent."""
    _require_key(key)
    hit, cached = _cache_get(plugin_code, key)
    if hit:
        return default if cached is None else cached
    row = db.query_one(
        "SELECT value FROM integration_settings WHERE plugin_code=? AND key=?",
        (plugin_code, key),
    )
    if row is None:
        _cache_set(plugin_code, key, None)
        return default
    try:
        value = json.loads(row["value"])
    except (TypeError, json.JSONDecodeError):
        value = default
    _cache_set(plugin_code, key, value)
    return value


def set_setting(plugin_code: str, key: str, value: Any, *, updated_by: str = "") -> None:
    """Upsert a validated non-secret setting."""
    if not isinstance(plugin_code, str) or not plugin_code.strip():
        raise ValueError("plugin_code is required")
    plugin_code = plugin_code.strip()
    value = _validate_value(key, value)
    db.execute(
        "INSERT INTO integration_settings(plugin_code,key,value,updated_at,updated_by)"
        " VALUES(?,?,?,?,?)"
        " ON CONFLICT(plugin_code,key) DO UPDATE SET"
        " value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
        (plugin_code, key, json.dumps(value, ensure_ascii=False), _now(), updated_by or ""),
    )
    _cache_clear(plugin_code, key)


# Public name requested by task brief.
def set(plugin_code: str, key: str, value: Any, *, updated_by: str = "") -> None:
    set_setting(plugin_code, key, value, updated_by=updated_by)


def reset_setting(plugin_code: str, key: str) -> None:
    """Delete DB override for a setting (falls back to env/default)."""
    if not isinstance(plugin_code, str) or not plugin_code.strip():
        raise ValueError("plugin_code is required")
    _require_key(key)
    db.execute(
        "DELETE FROM integration_settings WHERE plugin_code=? AND key=?",
        (plugin_code.strip(), key),
    )
    _cache_clear(plugin_code.strip(), key)


def list_settings(plugin_code: str | None = None) -> list[dict[str, Any]]:
    """List stored settings, optionally filtered by plugin_code."""
    if plugin_code:
        rows = db.query(
            "SELECT plugin_code,key,value,updated_at,updated_by"
            " FROM integration_settings WHERE plugin_code=? ORDER BY key",
            (plugin_code,),
        )
    else:
        rows = db.query(
            "SELECT plugin_code,key,value,updated_at,updated_by"
            " FROM integration_settings ORDER BY plugin_code,key"
        )
    out: list[dict[str, Any]] = []
    for row in rows:
        value = row["value"]
        try:
            value = json.loads(value)
        except (TypeError, json.JSONDecodeError):
            pass
        out.append(
            {
                "plugin_code": row["plugin_code"],
                "key": row["key"],
                "value": value,
                "updated_at": row["updated_at"] or "",
                "updated_by": row["updated_by"] or "",
            }
        )
    return out


def default_oauth_flow(source: str) -> str:
    """Default oauth flow for a source (manifest/default layer)."""
    # "manifest/default": no oauth_flow in manifests today; use known defaults.
    return _DEFAULT_OAUTH_FLOW.get(source, "code_flow")


def effective_oauth_flow(source: str) -> dict[str, str]:
    """Resolve effective oauth_flow with priority: env > db > manifest/default.

    Env MAIS_MCP_OAUTH_WEB_REDIRECT is a deprecated compatibility override and is
    highest priority when set (even to empty).
    """
    override = os.environ.get("MAIS_MCP_OAUTH_WEB_REDIRECT")
    if override is not None:
        selected = {item.strip() for item in override.split(",") if item.strip()}
        value = "web_redirect" if source in selected else "code_flow"
        return {"value": value, "source": "env"}

    db_value = get(source, "oauth_flow", default=None)
    if isinstance(db_value, str) and db_value in _ALLOWED_KEYS["oauth_flow"]:
        return {"value": db_value, "source": "db"}

    return {"value": default_oauth_flow(source), "source": "default"}


def effective_config(plugin_code: str) -> dict[str, dict[str, str]]:
    """Effective config for known settings of a plugin.

    Currently exposes oauth_flow for oauth integrations; returns empty for others.
    """
    from integrations import registry

    config: dict[str, dict[str, str]] = {}
    try:
        desc = registry.get(plugin_code)
    except KeyError:
        return config
    if desc.oauth:
        config["oauth_flow"] = effective_oauth_flow(plugin_code)
    return config


def effective_config_for_ui(plugin_code: str) -> list[dict[str, Any]]:
    """UI-friendly list of effective settings with source/default/options."""
    from integrations import registry

    try:
        desc = registry.get(plugin_code)
    except KeyError:
        return []
    rows: list[dict[str, Any]] = []
    if desc.oauth:
        effective = effective_oauth_flow(plugin_code)
        rows.append(
            {
                "key": "oauth_flow",
                "value": effective["value"],
                "source": effective["source"],
                "default": default_oauth_flow(plugin_code),
                "options": sorted(_ALLOWED_KEYS["oauth_flow"]),
            }
        )
    return rows
