"""MCP API-токены в SQLite: plaintext один раз, хранится SHA-256.

Единственный источник истины — ``agent_tokens`` (срок, отзыв, ``last_used_at``).
``api_tokens`` — только legacy-fallback чтения в :func:`verify`; новые токены
туда не пишутся. Значение токена никогда не логируется и не возвращается.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
import threading
import time
import uuid
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from typing import Callable

from mais_mcp.errors import invalid_input
from storage import db

# Анти-abuse: один владелец не может держать больше 20 действующих токенов.
MAX_TOKENS_PER_OWNER = 20
TOKEN_SCOPE_READ_ONLY = "read_only"
TOKEN_SCOPE_READ_WRITE = "read_write"
TOKEN_SCOPES = {TOKEN_SCOPE_READ_ONLY, TOKEN_SCOPE_READ_WRITE}
DEFAULT_TOKEN_TTL_DAYS = 30

# `last_used_at` пишется не чаще окна на токен: UPDATE на каждый verify
# создавал лишний коммит и конкуренцию за write-lock. Окно in-memory;
# рестарт процесса означает максимум одну лишнюю запись на токен.
DEFAULT_LAST_USED_INTERVAL_SECONDS = 60.0
MAX_LAST_USED_ENTRIES = 4096

_last_used_lock = threading.Lock()
# token_hash -> monotonic-время последней (запланированной) записи.
# OrderedDict: при переполнении вытесняется давнее всего обновлённый токен.
_last_used: "OrderedDict[str, float]" = OrderedDict()


def _last_used_interval() -> float:
    raw = os.environ.get("MAIS_MCP_LAST_USED_INTERVAL_SECONDS")
    if raw is None or not raw.strip():
        return DEFAULT_LAST_USED_INTERVAL_SECONDS
    try:
        interval = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_LAST_USED_INTERVAL_SECONDS
    if interval != interval:  # NaN
        return DEFAULT_LAST_USED_INTERVAL_SECONDS
    return max(0.0, interval)


def reset_last_used_cache() -> None:
    """Сбросить in-memory окно ``last_used_at`` (тесты, смена окружения)."""
    with _last_used_lock:
        _last_used.clear()


def _reserve_last_used(digest: str) -> float | None:
    """Зарезервировать запись ``last_used_at``, если окно истекло.

    Возвращает monotonic-отметку для :func:`_release_last_used` либо ``None``,
    если запись в этом окне уже была. Резерв ставится до UPDATE: параллельный
    verify того же токена не должен дублировать запись.
    """
    now = time.monotonic()
    interval = _last_used_interval()
    with _last_used_lock:
        previous = _last_used.get(digest)
        if previous is not None and now - previous < interval:
            return None
        _last_used[digest] = now
        _last_used.move_to_end(digest)
        while len(_last_used) > MAX_LAST_USED_ENTRIES:
            _last_used.popitem(last=False)
        return now


def _release_last_used(digest: str, stamp: float) -> None:
    """Снять резерв после неудачного UPDATE, чтобы следующий вызов повторил."""
    with _last_used_lock:
        if _last_used.get(digest) == stamp:
            del _last_used[digest]


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def normalize_scope(scope: str | None) -> str:
    value = (scope or TOKEN_SCOPE_READ_ONLY).strip().lower()
    if value not in TOKEN_SCOPES:
        raise invalid_input(
            "Invalid token scope",
            "Use read_only or read_write.",
            {"scope": scope, "allowed": sorted(TOKEN_SCOPES)},
        )
    return value


def default_expires_at(days: int | None = None) -> str:
    ttl = DEFAULT_TOKEN_TTL_DAYS if days is None else int(days)
    if ttl <= 0:
        raise invalid_input("Token TTL must be positive", details={"days": ttl})
    return (datetime.now(timezone.utc) + timedelta(days=ttl)).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def insert_token(
    owner: str,
    token_hash: str,
    label: str,
    created: str,
    extra_insert: Callable[[sqlite3.Connection], None] | None = None,
) -> None:
    """Атомарно вставить токен в ``agent_tokens``, если owner не выбрал лимит.

    `BEGIN IMMEDIATE` берёт write-lock до `COUNT`, поэтому параллельные
    создания сериализуются и не могут обойти cap (TOCTOU закрыт). Cap и
    вставка идут в одной транзакции по ``agent_tokens`` — единственной
    таблице токенов; считаются действующие строки (``revoked_at IS NULL``),
    поэтому отзыв освобождает слот. ``extra_insert`` позволяет кабинету добавить строку с
    собственным ``token_id``/``prefix``/``expires_at``; без него строка
    создаётся здесь (legacy-путь ``create``). В ``api_tokens`` запись больше
    не дублируется.
    """
    con = db.connect()
    try:
        con.execute("BEGIN IMMEDIATE")
        used = con.execute(
            "SELECT COUNT(*) FROM agent_tokens"
            " WHERE owner=? AND revoked_at IS NULL",
            (owner,),
        ).fetchone()[0]
        used = int(used or 0)
        if used >= MAX_TOKENS_PER_OWNER:
            raise invalid_input(
                f"API token limit reached ({MAX_TOKENS_PER_OWNER} per owner).",
                "Revoke an unused token before creating a new one.",
                {"reason": "token_limit", "limit": MAX_TOKENS_PER_OWNER, "used": used},
            )
        if extra_insert is not None:
            extra_insert(con)
        else:
            con.execute(
                "INSERT INTO agent_tokens"
                "(token_id,owner,name,prefix,token_hash,created_at,expires_at,scope)"
                " VALUES(?,?,?,'',?,?,?,?)",
                (str(uuid.uuid4()), owner, label, token_hash, created, default_expires_at(), TOKEN_SCOPE_READ_ONLY),
            )
        con.commit()
    except BaseException:
        con.rollback()
        raise
    finally:
        con.close()


def _expired(value) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        expires = datetime.fromisoformat(text)
    except ValueError:
        # Некорректный срок не доказывает валидность токена.
        return True
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    return expires <= datetime.now(timezone.utc)


def create(owner: str, label: str = "agent") -> str:
    token = secrets.token_urlsafe(32)
    insert_token(owner, _digest(token), label, _now())
    return token


def verify_info(token: str) -> dict | None:
    """Проверить токен и вернуть метаданные (owner, scope, token_id).

    Возвращает None если токен недействителен/отозван/истёк. Для env-токена
    scope считается read_write (операторский токен окружения).
    """
    if not isinstance(token, str) or not token:
        return None
    preview = os.environ.get("MAIS_MCP_API_TOKEN")
    if preview and secrets.compare_digest(token, preview):
        owner = os.environ.get("MAIS_MCP_OWNER")
        if not owner:
            return None
        return {"owner": owner, "scope": TOKEN_SCOPE_READ_WRITE, "token_id": None, "source": "env"}
    digest = _digest(token)
    row = db.query_one(
        "SELECT token_id, owner, expires_at, revoked_at, scope FROM agent_tokens WHERE token_hash=?",
        (digest,),
    )
    if row is not None:
        if row["revoked_at"]:
            return None
        if _expired(row["expires_at"]):
            return None
        stamp = _reserve_last_used(digest)
        if stamp is not None:
            try:
                db.execute(
                    "UPDATE agent_tokens SET last_used_at=? WHERE token_hash=?",
                    (_now(), digest),
                )
            except BaseException:
                _release_last_used(digest, stamp)
                raise
        scope = (row["scope"] or TOKEN_SCOPE_READ_WRITE).strip().lower()
        if scope not in TOKEN_SCOPES:
            scope = TOKEN_SCOPE_READ_WRITE
        return {"owner": row["owner"], "scope": scope, "token_id": row["token_id"], "source": "agent_tokens"}
    # Совместимость с токенами, созданными до появления agent_tokens.
    legacy = db.query_one("SELECT owner FROM api_tokens WHERE token_hash=?", (digest,))
    if legacy:
        return {"owner": legacy["owner"], "scope": TOKEN_SCOPE_READ_WRITE, "token_id": None, "source": "legacy"}
    return None


def verify(token: str) -> str | None:
    info = verify_info(token)
    return info["owner"] if info else None


def list_for_owner(owner: str) -> list[dict]:
    """Действующие токены владельца (``agent_tokens`` — источник истины)."""
    return [
        {"label": r["label"], "created_at": r["created_at"]}
        for r in db.query(
            "SELECT name AS label, created_at FROM agent_tokens"
            " WHERE owner=? AND revoked_at IS NULL ORDER BY created_at",
            (owner,),
        )
    ]
