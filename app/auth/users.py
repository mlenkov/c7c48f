"""Пользователи продукта в SQLite: регистрация через Яндекс ID."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from werkzeug.security import check_password_hash, generate_password_hash

from storage import db

_LOGIN_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
ROLE_OWNER = "owner"
ROLE_USER = "user"


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def normalize_login(login: str) -> str:
    value = (login or "").strip().lower()
    if not _LOGIN_RE.fullmatch(value):
        raise ValueError("invalid Yandex login")
    return value


def count_users() -> int:
    row = db.query_one("SELECT COUNT(*) AS n FROM users")
    return int(row["n"] if row else 0)


def get(owner: str) -> dict | None:
    row = db.query_one("SELECT * FROM users WHERE owner=?", (owner,))
    return dict(row) if row else None


def list_users() -> list[dict]:
    return [dict(r) for r in db.query("SELECT * FROM users ORDER BY created_at")]


def is_owner(owner: str) -> bool:
    row = db.query_one("SELECT role FROM users WHERE owner=?", ((owner or "").strip().lower(),))
    return bool(row and row["role"] == ROLE_OWNER)


def owner_logins() -> list[str]:
    rows = db.query("SELECT owner FROM users WHERE role=? ORDER BY created_at", (ROLE_OWNER,))
    return [r["owner"] for r in rows]


def set_password(owner: str, password: str) -> None:
    value = (owner or "").strip().lower()
    pw = (password or "")
    if len(pw) < 8:
        raise ValueError("Пароль должен быть не короче 8 символов")
    db.execute("UPDATE users SET password_hash=?, updated_at=? WHERE owner=?",
               (generate_password_hash(pw), _now(), value))


def verify_password(login: str, password: str) -> dict | None:
    owner = (login or "").strip().lower()
    row = db.query_one("SELECT * FROM users WHERE owner=? OR login=?", (owner, owner))
    if not row:
        return None
    ph = row["password_hash"] or ""
    if not ph or not check_password_hash(ph, password or ""):
        return None
    return dict(row)


def upsert(login: str, email: str = "", name: str = "", *, make_owner: bool = False) -> dict:
    owner = normalize_login(login)
    now = _now()
    con = db.connect()
    try:
        con.execute("BEGIN IMMEDIATE")
        try:
            existing = con.execute("SELECT * FROM users WHERE owner=?", (owner,)).fetchone()
            if existing:
                role = existing["role"] or ROLE_USER
                if make_owner and role != ROLE_OWNER and int(con.execute("SELECT COUNT(*) FROM users WHERE role=?", (ROLE_OWNER,)).fetchone()[0]) == 0:
                    role = ROLE_OWNER
                con.execute(
                    "UPDATE users SET login=?, email=?, name=?, role=?, updated_at=? WHERE owner=?",
                    (owner, email or existing["email"], name or existing["name"], role, now, owner),
                )
            else:
                has_any = int(con.execute("SELECT COUNT(*) FROM users").fetchone()[0]) > 0
                has_owner = int(con.execute("SELECT COUNT(*) FROM users WHERE role=?", (ROLE_OWNER,)).fetchone()[0]) > 0
                role = ROLE_OWNER if (make_owner and not has_owner and not has_any) else ROLE_USER
                con.execute(
                    "INSERT INTO users(owner,login,email,name,status,created_at,updated_at,role) VALUES(?,?,?,?,?,?,?,?)",
                    (owner, owner, email, name, "active", now, now, role),
                )
            con.commit()
        except Exception:
            con.rollback()
            raise
    finally:
        con.close()
    return get(owner) or {}
