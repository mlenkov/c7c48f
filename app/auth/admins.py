"""Администраторы продукта: env-список + добавленные через /admin/system."""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone

from storage import db

DEFAULT = "analytics.mais"
_SPLIT = re.compile(r"[,;\s]+")


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _norm(owner: str) -> str:
    return (owner or "").strip().lower()


def env_owners() -> list[str]:
    raw = os.environ.get("MAIS_MCP_ADMIN_OWNERS", DEFAULT)
    seen: list[str] = []
    for item in _SPLIT.split(raw):
        value = _norm(item)
        if value and value not in seen:
            seen.append(value)
    return seen


def db_owners() -> list[str]:
    return [r["owner"] for r in db.query("SELECT owner FROM admins ORDER BY created_at")]


def owner_role_owners() -> list[str]:
    try:
        rows = db.query("SELECT owner FROM users WHERE role='owner' ORDER BY created_at")
    except Exception:
        return []
    return [r["owner"] for r in rows]


def all_owners() -> list[str]:
    result = list(env_owners())
    for owner in owner_role_owners():
        if owner not in result:
            result.append(owner)
    for owner in db_owners():
        if owner not in result:
            result.append(owner)
    return result


def is_admin(owner: str) -> bool:
    return _norm(owner) in set(all_owners())


def list_admins() -> list[dict]:
    env = set(env_owners())
    rows = {r["owner"]: dict(r) for r in db.query("SELECT * FROM admins")}
    out = []
    for owner in all_owners():
        row = rows.get(owner, {})
        out.append({"owner": owner, "source": "env" if owner in env else "db",
                    "added_by": row.get("added_by", ""), "created_at": row.get("created_at", "")})
    return out


def add_admin(owner: str, added_by: str = "") -> None:
    value = _norm(owner)
    if not value:
        raise ValueError("Укажите логин пользователя")
    user = db.query_one("SELECT owner FROM users WHERE owner=?", (value,))
    if user is None:
        raise ValueError("Пользователь не найден — сначала войдите через Яндекс")
    db.execute("INSERT OR IGNORE INTO admins(owner,added_by,created_at) VALUES(?,?,?)",
               (value, _norm(added_by), _now()))


def remove_admin(owner: str) -> None:
    value = _norm(owner)
    if value in set(env_owners()):
        raise ValueError("Этот администратор задан в MAIS_MCP_ADMIN_OWNERS и удаляется только там")
    if value in set(owner_role_owners()):
        raise ValueError("Владельца платформы нельзя лишить прав администратора")
    db.execute("DELETE FROM admins WHERE owner=?", (value,))
