"""Статус источников: live/blocked/fixture, подключения и известные блокеры.

`kind` — честное состояние доступа: ``live`` (credential есть и был успех за
24 часа), ``degraded`` (ошибка после успеха), ``blocked`` (нет credential,
внешний блокер или успех не подтверждён), ``fixture`` (источник в демо-режиме).
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

from auth.store import STORE
from mais_mcp.handlers import list_integrations as handler_integrations
from reports.public_status import FAILURES

FRESH_FOR = timedelta(hours=24)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ago(hours: int) -> str:
    return (_now() - timedelta(hours=hours)).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _last(owner: str, source: str) -> tuple[str | None, str | None]:
    from storage import db

    ok = db.query_one(
        "SELECT at FROM audit_events WHERE owner=? AND outcome='ok' AND action_id LIKE ?"
        " ORDER BY id DESC LIMIT 1",
        (owner, source + ".%"),
    )
    err = db.query_one(
        "SELECT at FROM audit_events WHERE owner=? AND outcome IN ("
        + ",".join("?" * len(FAILURES)) + ") AND action_id LIKE ? ORDER BY id DESC LIMIT 1",
        (owner, *FAILURES, source + ".%"),
    )
    return (ok["at"] if ok else None, err["at"] if err else None)


def _has_credential(source: str, connections: list[dict]) -> bool:
    if any(str(c.get("token_ref") or "").strip() for c in connections):
        return True
    if source == "wordstat":
        return bool(os.environ.get("YANDEX_FOLDER_ID", "").strip())
    return False


def sources(owner: str) -> list[dict]:
    backend = os.environ.get("MAIS_MCP_PROVIDER_BACKEND", "fixture")
    live = {x.strip() for x in os.environ.get("MAIS_MCP_LIVE_SOURCES", "").split(",") if x.strip()}
    integrations = handler_integrations({}, {"owner": owner})["integrations"]
    rows = []
    for i in integrations:
        code = i["integration_id"]
        is_live = backend == "live" or code in live
        conns = STORE.connections_for(owner, code)
        credential = _has_credential(code, conns)
        ok_at, err_at = _last(owner, code) if is_live else (None, None)
        note = ""
        if code == "metrica":
            demo = any(str(c.get("account_ref") or "") == "12345678" for c in conns)
            note = "демо-счётчик 12345678" if demo else "нет демо-счётчика"
        elif code == "direct":
            note = os.environ.get("MAIS_MCP_DIRECT_STATUS", "заявка API на рассмотрении")
        elif code == "wordstat":
            mode = os.environ.get("MAIS_MCP_WORDSTAT_BACKEND", "yandex")
            note = f"backend: {mode}; ключи Cloud/XmlRiver нужны для live"
        elif code == "callibri":
            site = next((c.get("site_id") for c in conns if c.get("site_id")), None)
            note = "site_id не задан" if site in (None, 12345) else f"site_id {site}"

        if not is_live:
            state, reason = "fixture", "fixture backend"
        elif not credential:
            state, reason = "blocked", "нет credential"
        elif err_at and ok_at is None:
            state, reason = "blocked", "нет успешного вызова; последний вызов — ошибка"
        elif err_at and err_at > ok_at:
            state, reason = "degraded", "последний вызов завершился ошибкой"
        elif ok_at and ok_at >= _ago(24):
            state, reason = "live", "успешный вызов за 24 часа"
        else:
            state, reason = "blocked", "нет успешного вызова за 24 часа"

        rows.append(
            {
                "code": code,
                "title": i["title"],
                "kind": state,
                "state": state,
                "live": is_live,
                "credential": credential,
                "connections": len(conns),
                "note": note,
                "reason": reason,
                "last_ok": ok_at,
                "last_error": err_at,
            }
        )
    return rows
