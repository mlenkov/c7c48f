"""Агрегаты здоровья интеграций для status-страницы.

Только агрегаты: без owner, account_id, connection_id, токенов/секретов.
Окно агрегации ограничено (по умолчанию 24 часа), чтобы статус отражал
наблюдаемое состояние, а не всю историю.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

from integrations import registry
from storage import db

# Ошибки, которые считаются деградацией/сбоем источника.
FAILURES = (
    "provider_unavailable",
    "provider_error",
    "timeout",
    "internal_error",
    "error",
    "exception",
    "failed",
    "reauth_required",
    "quota_exceeded",
    "forbidden",
    "conflict",
    "not_found",
)

# Канонический порядок источников для публичной страницы.
SOURCE_CODES = ("direct", "metrica", "wordstat", "callibri")

DEFAULT_WINDOW_HOURS = 24


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _since(hours: int) -> str:
    return _iso(_now() - timedelta(hours=hours))


def _backend_mode(source: str) -> str:
    """Режим бэкенда источника: live / fixture / disabled.

    disabled — источник не зарегистрирован (защитный случай).
    live — глобально live-бэкенд или источник в allowlist.
    fixture — детерминированный demo/fixture режим.
    """
    if registry.get(source) is None:
        return "disabled"
    backend = (os.environ.get("MAIS_MCP_PROVIDER_BACKEND", "fixture") or "fixture").strip().lower()
    live = {
        s.strip().lower()
        for s in (os.environ.get("MAIS_MCP_LIVE_SOURCES", "") or "").split(",")
        if s.strip()
    }
    if backend == "live" or source in live:
        return "live"
    if backend == "fixture":
        return "fixture"
    # Неизвестное значение не считаем "ok" — трактуем как fixture-режим по умолчанию.
    return "fixture"


def _config_state(source: str) -> str:
    """Агрегированное состояние OAuth/конфига без owner-данных.

    not_required  — источник не требует подключения (accountless).
    not_configured — подключений нет.
    configured    — есть хотя бы одно подключение (учётные данные сохранены).
    oauth         — есть подключение с OAuth-типом авторизации.
    """
    spec = registry.get(source)
    if spec is None:
        return "not_configured"
    if not spec.requires_connection:
        return "not_required"

    row = db.query_one(
        "SELECT "
        "COUNT(*) AS n, "
        "SUM(CASE WHEN auth_type='oauth' THEN 1 ELSE 0 END) AS oauth_n, "
        "SUM(CASE WHEN token_ref IS NOT NULL AND token_ref<>'' THEN 1 ELSE 0 END) AS cred_n "
        "FROM connections WHERE source=?",
        (source,),
    )
    total = int(row["n"] or 0) if row else 0
    if total <= 0:
        # Wordstat может быть сконфигурирован через env без connection-записи.
        if source == "wordstat" and bool((os.environ.get("YANDEX_FOLDER_ID", "") or "").strip()):
            return "configured"
        return "not_configured"
    oauth_n = int(row["oauth_n"] or 0) if row else 0
    if oauth_n > 0:
        return "oauth"
    return "configured"


def _last_success(source: str, since: str) -> str | None:
    row = db.query_one(
        "SELECT at FROM audit_events "
        "WHERE outcome='ok' AND action_id LIKE ? AND at>=? "
        "ORDER BY id DESC LIMIT 1",
        (f"{source}.%", since),
    )
    return row["at"] if row and row["at"] else None


def _last_error(source: str, since: str) -> dict | None:
    placeholders = ",".join("?" * len(FAILURES))
    row = db.query_one(
        "SELECT at, outcome FROM audit_events "
        f"WHERE outcome IN ({placeholders}) AND action_id LIKE ? AND at>=? "
        "ORDER BY id DESC LIMIT 1",
        FAILURES + (f"{source}.%", since),
    )
    if not row:
        return None
    return {"at": row["at"], "class": row["outcome"] or "error"}


def _window_counts(source: str, since: str) -> dict:
    placeholders = ",".join("?" * len(FAILURES))
    row = db.query_one(
        "SELECT "
        "COUNT(*) AS total, "
        "SUM(CASE WHEN outcome='ok' THEN 1 ELSE 0 END) AS ok_n, "
        f"SUM(CASE WHEN outcome IN ({placeholders}) THEN 1 ELSE 0 END) AS err_n "
        "FROM audit_events WHERE action_id LIKE ? AND at>=?",
        FAILURES + (f"{source}.%", since),
    )
    total = int(row["total"] or 0) if row else 0
    ok_n = int(row["ok_n"] or 0) if row else 0
    err_n = int(row["err_n"] or 0) if row else 0
    return {"total": total, "ok": ok_n, "errors": err_n}


def _health_state(*, backend_mode: str, config_state: str, last_ok: str | None,
                  last_error: dict | None, counts: dict) -> str:
    """Состояние источника.

    not_checked — нет данных в окне (не показываем "ok" без наблюдений).
    disabled    — источник выключен.
    error       — есть ошибки и нет успешных чтений в окне.
    degraded    — были ошибки, но есть и успешные чтения / смешанное состояние.
    ok          — есть успешные чтения и нет ошибок в окне.
    """
    if backend_mode == "disabled":
        return "disabled"

    has_data = counts["total"] > 0
    if not has_data:
        # Нет наблюдений в окне — не заявляем "ok".
        return "not_checked"

    if counts["errors"] > 0 and counts["ok"] == 0:
        return "error"
    if counts["errors"] > 0:
        # Ошибка после успеха или смешанное окно — деградация.
        if last_error and last_ok and str(last_error["at"]) >= str(last_ok):
            return "degraded"
        return "degraded"
    if counts["ok"] > 0:
        return "ok"
    # Есть события, но ни ok, ни классифицированная ошибка — не уверены.
    return "unknown"


def source_statuses(window_hours: int = DEFAULT_WINDOW_HOURS) -> list[dict]:
    """Пер-источниковый статус для публичной/cabinet status-страницы.

    Возвращает только безопасные агрегаты. Без секретов, owner, account_id,
    connection_id.
    """
    window_hours = max(1, int(window_hours))
    since = _since(window_hours)
    rows: list[dict] = []
    for code in SOURCE_CODES:
        spec = registry.get(code)
        label = (getattr(spec, 'label', None) or getattr(spec, 'title', None) or code) if spec else code
        mode = _backend_mode(code)
        config = _config_state(code)
        last_ok = _last_success(code, since)
        last_err = _last_error(code, since)
        counts = _window_counts(code, since)
        state = _health_state(
            backend_mode=mode,
            config_state=config,
            last_ok=last_ok,
            last_error=last_err,
            counts=counts,
        )
        rows.append(
            {
                "source": code,
                "label": label,
                "backend_mode": mode,
                "last_successful_read_at": last_ok,
                "last_error_class": (last_err["class"] if last_err else None),
                "last_error_at": (last_err["at"] if last_err else None),
                "oauth_config_state": config,
                "health_state": state,
                "window_hours": window_hours,
                "window_counts": counts,
            }
        )
    return rows


def overview(window_hours: int = DEFAULT_WINDOW_HOURS) -> dict:
    """Сводка для status-страницы."""
    rows = source_statuses(window_hours=window_hours)
    return {
        "updated_at": _iso(_now()),
        "window_hours": max(1, int(window_hours)),
        "sources": rows,
    }
