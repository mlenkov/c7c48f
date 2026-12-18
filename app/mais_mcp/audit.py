"""Аудит в SQLite: только allowlisted поля, без токенов и входных данных."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable
from datetime import datetime, timezone

from storage import db
from storage import writer as telemetry_writer

_INSERT_SQL = (
    "INSERT INTO audit_events(at,event,owner,tool,action_id,mode,connection_id,outcome,input_sha256)"
    " VALUES(?,?,?,?,?,?,?,?,?)"
)


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _prepare_event(
    event: str,
    *,
    owner: str | None = None,
    tool: str | None = None,
    action_id: str | None = None,
    mode: str | None = None,
    connection_id: str | None = None,
    outcome: str | None = None,
    input_data: dict | None = None,
) -> tuple[tuple, Callable[[sqlite3.Connection], None]]:
    """Параметры INSERT и write-функция для очереди телеметрии.

    Хэш входа считается здесь, до постановки в очередь: в writer уходит
    только готовый INSERT, без чтения пользовательских данных.
    """
    digest = hashlib.sha256(
        json.dumps(input_data or {}, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    params = (
        _now(), event, owner, tool, action_id, mode, connection_id, outcome, digest,
    )

    def write(con: sqlite3.Connection) -> None:
        con.execute(_INSERT_SQL, params)

    return params, write


def build_event_write(
    event: str,
    *,
    owner: str | None = None,
    tool: str | None = None,
    action_id: str | None = None,
    mode: str | None = None,
    connection_id: str | None = None,
    outcome: str | None = None,
    input_data: dict | None = None,
) -> Callable[[sqlite3.Connection], None]:
    """Собрать write-функцию аудита для очереди телеметрии.

    Все вычисления (время, хэш входа) выполняются при построении, поэтому
    функцию можно объединить с другими записями в один `submit_many`/коммит.
    """
    _params, write = _prepare_event(
        event,
        owner=owner,
        tool=tool,
        action_id=action_id,
        mode=mode,
        connection_id=connection_id,
        outcome=outcome,
        input_data=input_data,
    )
    return write


def log_event(event: str, *, owner: str | None = None, tool: str | None = None,
              action_id: str | None = None, mode: str | None = None,
              connection_id: str | None = None, outcome: str | None = None,
              input_data: dict | None = None) -> None:
    """Записать аудит-событие через батчевый writer телеметрии.

    Хэш входа считается здесь; в очередь уходит только INSERT. `wait=True`
    сохраняет read-after-write (админские страницы и тесты читают аудит сразу
    после действия), а group commit убирает отдельный коммит на событие.
    `MAIS_MCP_TELEMETRY_ASYNC=0` — прежняя синхронная запись через `db.execute`.
    """
    params, write = _prepare_event(
        event,
        owner=owner,
        tool=tool,
        action_id=action_id,
        mode=mode,
        connection_id=connection_id,
        outcome=outcome,
        input_data=input_data,
    )
    if telemetry_writer.telemetry_async():
        telemetry_writer.get_writer().submit(write, wait=True)
        return
    db.execute(_INSERT_SQL, params)
