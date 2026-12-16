"""Конфигурация приложения из окружения."""

from __future__ import annotations

import os
import secrets
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _secret_key() -> str:
    for name in ("MAIS_MCP_SECRET_KEY", "FLASK_SECRET_KEY"):
        value = os.environ.get(name)
        if value:
            return value
    try:
        from storage import app_config
        value = str(app_config.load().get("secret_key") or "").strip()
        if value:
            return value
    except Exception:
        pass
    # Dev/test fallback: без env ключ живёт только в памяти процесса.
    return secrets.token_hex(32)


def _flag(name: str, default: str = "0") -> bool:
    return os.environ.get(name, default).lower() in ("1", "true", "yes", "on")


class Config:
    SECRET_KEY = _secret_key()
    PERMANENT_SESSION_LIFETIME = timedelta(days=30)
    SESSION_COOKIE_NAME = "mais_session"
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _flag("MAIS_MCP_COOKIE_SECURE", "0")
    MAX_CONTENT_LENGTH = 2 * 1024 * 1024
    WTF_CSRF_TIME_LIMIT = None
    PUBLIC_BASE = os.environ.get("MAIS_MCP_PUBLIC_BASE", "").rstrip("/")
    ADMIN_OWNERS = os.environ.get("MAIS_MCP_ADMIN_OWNERS", "analytics.mais")
