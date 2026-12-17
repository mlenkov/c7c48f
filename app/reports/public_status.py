"""Публичный статус платформы: только агрегаты, без owner-данных."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

from storage import db
from storage import telemetry_health as _th

# Совместимость для reports.public_data и существующих тестов.
FAILURES = _th.FAILURES

SOURCE_LABELS = {
    "direct": "Яндекс Директ",
    "metrica": "Яндекс Метрика",
    "wordstat": "Wordstat",
    "callibri": "Callibri",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ago(hours: int) -> str:
    return (_now() - timedelta(hours=hours)).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _last(source: str) -> tuple[str | None, str | None]:
    # Совместимый helper: "последний" без окна (для старых потребителей).
    ok = db.query_one(
        "SELECT at FROM audit_events WHERE outcome='ok' AND action_id LIKE ? ORDER BY id DESC LIMIT 1",
        (source + ".%",),
    )
    err = db.query_one(
        "SELECT at FROM audit_events WHERE outcome IN (" + ",".join("?" * len(FAILURES)) + ")"
        " AND action_id LIKE ? ORDER BY id DESC LIMIT 1",
        FAILURES + (source + ".%",),
    )
    return (ok["at"] if ok else None, err["at"] if err else None)


def _has_credential(source: str) -> bool:
    """Есть ли у платформы сохранённый credential источника (агрегат, без owner)."""
    row = db.query_one(
        "SELECT COUNT(*) n FROM connections"
        " WHERE source=? AND token_ref IS NOT NULL AND token_ref<>''",
        (source,),
    )
    if row and row["n"]:
        return True
    return source == "wordstat" and bool(os.environ.get("YANDEX_FOLDER_ID", "").strip())


_STATE_NOTE = {
    "not_checked": "Нет данных в окне наблюдения (не проверено)",
    "unknown": "Состояние не определено",
    "ok": "Успешные чтения в окне наблюдения",
    "degraded": "В окне наблюдения есть ошибки провайдера",
    "error": "Последние чтения в окне завершились ошибкой",
    "disabled": "Источник выключен",
}

_CONFIG_NOTE = {
    "not_required": "Подключение не требуется",
    "not_configured": "Конфигурация/OAuth не настроены",
    "configured": "Конфигурация сохранена",
    "oauth": "OAuth настроен",
}


def sources(window_hours: int = _th.DEFAULT_WINDOW_HOURS) -> list[dict]:
    """Пер-источниковый статус (без owner/секретов/connection_id)."""
    rows = []
    for item in _th.source_statuses(window_hours=window_hours):
        code = item["source"]
        mode = item["backend_mode"]
        config = item["oauth_config_state"]
        state = item["health_state"]
        last_ok = item["last_successful_read_at"]
        last_err = item["last_error_class"]
        # Совместимость: существующие тесты патчат _has_credential().
        credential = _has_credential(code)
        if not credential and config in {"configured", "oauth"}:
            config = "not_configured"
        if config == "not_required":
            credential = True

        # Live без подтверждённой конфигурации — не "ok".
        if mode == "live" and not credential and state in {"ok", "operational"}:
            state = "blocked"
        elif mode == "live" and not credential and state in {"not_checked", "unknown"}:
            # Нет конфига и нет данных — блокирован/ожидает настройку.
            state = "blocked"

        # Совместимое имя для "ok".
        if state == "ok":
            state = "operational"

        note = _STATE_NOTE.get(state, "Состояние не определено")
        # Уточняем note контекстом конфигурации (без раскрытия владельца).
        if state == "blocked" and not credential:
            note = "Нет credential: подключение не настроено"
        elif state == "blocked":
            note = "Доступ не подтверждён"
        elif state == "not_checked" and config == "not_configured":
            note = "Нет данных: конфигурация/OAuth не настроены"
        elif state == "not_checked" and mode == "fixture":
            note = "Нет данных в окне (fixture-режим, не проверено)"
        rows.append({
            "code": code,
            "label": item["label"],
            "live": mode == "live",
            "backend_mode": mode,
            "credential": credential,
            "oauth_config_state": config,
            "oauth_config_note": _CONFIG_NOTE.get(config, config),
            "state": state,
            "note": note,
            "last_ok": last_ok,
            "last_error": item["last_error_at"],
            "last_error_class": last_err,
            "window_hours": item["window_hours"],
            "window_counts": item["window_counts"],
        })
    return rows


OUTCOME_LABELS = {
    "provider_unavailable": "Провайдер недоступен",
    "provider_error": "Ошибка провайдера",
    "timeout": "Таймаут",
    "internal_error": "Внутренняя ошибка",
    "error": "Сбой",
    "exception": "Исключение",
    "failed": "Не выполнено",
    "reauth_required": "Требуется повторная авторизация",
    "quota_exceeded": "Превышена квота провайдера",
    "forbidden": "Доступ запрещён",
    "conflict": "Конфликт состояния",
    "not_found": "Объект не найден",
}


def _days(days: int = 90) -> list[str]:
    today = _now().date()
    return [(today - timedelta(days=i)).isoformat() for i in range(days - 1, -1, -1)]


def history(days: int = 90) -> dict:
    """Дневная история: платформа и источники. Только фактические события журнала."""
    since = (_now() - timedelta(days=days)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    rows = db.query(
        "SELECT substr(at,1,10) d, action_id, outcome FROM audit_events"
        " WHERE owner IS NOT NULL AND at>=?", (since,))
    day_list = _days(days)
    platform = {d: "unknown" for d in day_list}
    if day_list:
        platform[day_list[-1]] = "operational"
    sources = {c: {d: "unknown" for d in day_list} for c in SOURCE_LABELS}
    for r in rows:
        d = r["d"]
        if d not in platform:
            continue
        platform[d] = "operational"
        action = r["action_id"] or ""
        source = action.split(".")[0] if "." in action else ""
        if source in sources:
            if r["outcome"] in FAILURES:
                sources[source][d] = "degraded"
            elif r["outcome"] == "ok" and sources[source][d] != "degraded":
                sources[source][d] = "operational"
    return {"days": day_list, "platform": platform, "sources": sources}


def active_incident() -> dict | None:
    row = db.query_one(
        "SELECT MIN(at) first, MAX(at) last, COUNT(*) n, action_id FROM audit_events"
        " WHERE outcome IN (" + ",".join("?" * len(FAILURES)) + ")"
        " AND at>=?",
        FAILURES + (_ago(24),),
    )
    if row is None or not row["first"]:
        return None
    start = datetime.fromisoformat(row["first"].replace("Z", "+00:00"))
    minutes = max(1, int((_now() - start).total_seconds() // 60))
    source = (row["action_id"] or "").split(".")[0]
    label = SOURCE_LABELS.get(source, "Платформа")
    return {"start": row["first"], "minutes": minutes, "count": row["n"],
            "component": label, "title": "Сбой провайдера"}


def recent_incidents(limit: int = 12) -> list[dict]:
    rows = db.query(
        "SELECT at, action_id, outcome FROM audit_events"
        " WHERE outcome IN (" + ",".join("?" * len(FAILURES)) + ")"
        " ORDER BY id DESC LIMIT ?",
        FAILURES + (limit,),
    )
    out = []
    for r in rows:
        source = (r["action_id"] or "").split(".")[0]
        out.append({
            "at": r["at"],
            "date": (r["at"] or "")[:10],
            "time": (r["at"] or "")[11:16],
            "component": SOURCE_LABELS.get(source, "Платформа"),
            "title": OUTCOME_LABELS.get(r["outcome"], r["outcome"] or "Сбой"),
        })
    return out


def incidents(days: int = 90, limit: int = 10) -> list[dict]:
    since = (_now() - timedelta(days=days)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    rows = db.query(
        "SELECT substr(at,1,10) d, outcome event, COUNT(*) n"
        " FROM audit_events WHERE outcome IN (" + ",".join("?" * len(FAILURES)) + ")"
        " AND at>=? GROUP BY d, outcome ORDER BY d DESC LIMIT ?",
        FAILURES + (since, limit),
    )
    return [{"date": r["d"], "event": r["event"], "count": r["n"]} for r in rows]


def overview(window_hours: int = _th.DEFAULT_WINDOW_HOURS) -> dict:
    rows = sources(window_hours=window_hours)
    degraded = [r for r in rows if r["state"] in {"degraded", "error"}]
    blocked = [r for r in rows if r["state"] == "blocked"]
    not_checked = [r for r in rows if r["state"] in {"not_checked", "unknown"}]
    oks = [r for r in rows if r["state"] in {"ok", "operational"}]
    live = [r for r in rows if r["live"]]
    if degraded:
        level, title = "degraded", "Есть деградация"
        text = "Часть источников отвечает с ошибками — подробности в списке ниже."
    elif blocked:
        level, title = "blocked", "Часть источников ждёт доступ"
        text = ("Платформа работает, но у части источников нет подтверждённого "
                "доступа — подробности в списке ниже.")
    elif oks and not not_checked:
        level, title = "operational", "Все системы работают"
        text = "Источники отвечают успешно в окне наблюдения."
    elif oks:
        level, title = "operational", "Часть источников работает"
        text = "Есть успешные чтения, но по части источников данных в окне нет."
    elif not_checked and len(not_checked) == len(rows):
        # Нет наблюдений — не заявляем "ok".
        level, title = "unknown", "Нет данных наблюдения"
        text = ("За окно наблюдения нет подтверждённых успешных чтений. "
                "Статус источников не проверен.")
    else:
        level, title = "unknown", "Статус не подтверждён"
        text = "Недостаточно данных для подтверждения статуса источников."
    first = db.query_one("SELECT MIN(at) at FROM audit_events WHERE owner IS NOT NULL")
    return {"level": level, "title": title, "text": text, "sources": rows,
            "incidents": incidents(), "recent": recent_incidents(),
            "active": active_incident(), "history": history(),
            "since": first["at"] if first else None,
            "window_hours": window_hours,
            "updated": _now().replace(microsecond=0).isoformat().replace("+00:00", "Z")}
