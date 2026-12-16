"""Публичный статус платформы: только агрегаты, без owner-данных."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

from storage import db

FAILURES = ("provider_unavailable", "provider_error", "timeout", "internal_error",
            "error", "exception", "failed", "reauth_required", "quota_exceeded",
            "forbidden", "conflict", "not_found")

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


def sources() -> list[dict]:
    live = {x.strip() for x in os.environ.get("MAIS_MCP_LIVE_SOURCES", "").split(",") if x.strip()}
    backend = os.environ.get("MAIS_MCP_PROVIDER_BACKEND", "fixture")
    rows = []
    for code, label in SOURCE_LABELS.items():
        is_live = backend == "live" or code in live
        credential = _has_credential(code)
        ok_at, err_at = _last(code)
        if not is_live:
            state, note = "demo", "Демо-данные (fixture)"
        elif not credential:
            state, note = "blocked", "Нет credential: подключение не настроено"
        elif err_at and ok_at is None:
            state, note = "blocked", "Доступ не подтверждён: последний вызов завершился ошибкой"
        elif err_at and err_at > ok_at:
            state, note = "degraded", "Последний вызов завершился ошибкой"
        elif ok_at and ok_at >= _ago(24):
            state, note = "operational", "Успешные вызовы за 24 часа"
        else:
            state, note = "blocked", "Нет успешных вызовов за 24 часа"
        rows.append({"code": code, "label": label, "live": is_live,
                     "credential": credential, "state": state,
                     "note": note, "last_ok": ok_at, "last_error": err_at})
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


def overview() -> dict:
    rows = sources()
    degraded = [r for r in rows if r["state"] == "degraded"]
    blocked = [r for r in rows if r["state"] == "blocked"]
    live = [r for r in rows if r["live"]]
    if degraded:
        level, title = "degraded", "Есть деградация"
        text = "Часть источников отвечает с ошибками — подробности в списке ниже."
    elif blocked:
        level, title = "blocked", "Часть источников ждёт доступ"
        text = ("Платформа работает, но у части live-источников нет подтверждённого "
                "доступа — подробности в списке ниже.")
    elif live:
        demo = [r for r in rows if r["state"] == "demo"]
        level, title = "operational", "Все системы работают"
        text = ("Платформа работает. Часть источников в демо-режиме." if demo
                else "Платформа и подключённые источники работают штатно.")
    else:
        level, title = "operational", "Платформа работает"
        text = "Веб-интерфейс и MCP API доступны. Источники работают в демо-режиме."
    first = db.query_one("SELECT MIN(at) at FROM audit_events WHERE owner IS NOT NULL")
    return {"level": level, "title": title, "text": text, "sources": rows,
            "incidents": incidents(), "recent": recent_incidents(),
            "active": active_incident(), "history": history(),
            "since": first["at"] if first else None,
            "updated": _now().replace(microsecond=0).isoformat().replace("+00:00", "Z")}
