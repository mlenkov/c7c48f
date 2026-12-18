"""Подключения в SQLite и проверка владельца до обращения к провайдеру.

Knowledge-grants персистентны (SQLite) и живут ровно час: после перезапуска
процесса знание остаётся действительным до истечения TTL.
"""

from __future__ import annotations

import os
import threading
from datetime import datetime, timedelta, timezone

from mais_mcp.errors import AuthError, ToolError, forbidden, reauth_required
from storage import db

# OAuth-токен обновляем заранее, чтобы запрос не ушёл с почти истёкшим токеном.
REFRESH_WINDOW = timedelta(minutes=5)

# Срок жизни knowledge-grant: после него карточку нужно перечитать.
KNOWLEDGE_TTL = timedelta(hours=1)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_expiry(value) -> datetime | None:
    """Разобрать ISO-время из БД; некорректное значение считается неизвестным."""
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


class _KnowledgeCompat:
    """Совместимость со старым in-memory атрибутом ``STORE._knowledge``.

    Тесты и evals исторически вызывают ``STORE._knowledge.clear()``. Фасад
    сохраняет этот вызов, но данные читает и пишет только SQLite.
    """

    def __init__(self, store: "ConnectionStore"):
        self._store = store

    def clear(self) -> None:
        self._store.clear_knowledge()

    def add(self, item: tuple[str, str]) -> None:
        self._store.mark_knowledge(*item)

    def discard(self, item: tuple[str, str]) -> None:
        self._store.revoke_knowledge(*item)

    def __contains__(self, item: tuple[str, str]) -> bool:
        return self._store.has_knowledge(*item)

    def __len__(self) -> int:
        return db.query_one("SELECT COUNT(*) n FROM knowledge_grants")["n"]


class ConnectionStore:
    def __init__(self):
        self._lock = threading.Lock()
        self._knowledge = _KnowledgeCompat(self)

    def connections_for(self, owner: str, source: str | None = None) -> list[dict]:
        if source:
            rows = db.query(
                "SELECT * FROM connections WHERE owner=? AND source=? ORDER BY label",
                (owner, source),
            )
        else:
            rows = db.query("SELECT * FROM connections WHERE owner=? ORDER BY label", (owner,))
        return [
            {
                "connection_id": r["connection_id"],
                "source": r["source"],
                "label": r["label"],
                "account_ref": r["account_ref"],
                "site_id": r["site_id"],
                "token_ref": r["token_ref"],
                "requires_connection": True,
                "full_access": bool(r["full_access"]),
            }
            for r in rows
        ]

    def resolve(self, connection_id: str | None, owner: str, source: str | None = None) -> dict | None:
        if connection_id is None:
            return None
        row = db.query_one("SELECT * FROM connections WHERE connection_id=?", (connection_id,))
        if row is None:
            raise forbidden("connection_id was not issued by list_integrations")
        if row["owner"] != owner:
            raise forbidden("connection_id belongs to another owner")
        if source and row["source"] != source:
            raise ToolError(
                "source_mismatch",
                "connection_id belongs to a different source.",
                "Use a connection_id from list_integrations for this source.",
                {"expected_source": source, "actual_source": row["source"]},
            )
        row = dict(row)
        if (row.get("auth_type") or "manual") == "oauth":
            row = self._ensure_fresh_oauth(connection_id, row)
        return row

    @staticmethod
    def _ensure_fresh_oauth(connection_id: str, row: dict) -> dict:
        """Обновить OAuth-токен заранее; без refresh — предсказуемый reauth_required."""
        expires = _parse_expiry(row.get("expires_at"))
        tokens: dict = {}
        if expires is None:
            # Legacy/edge-строки могут не иметь expires_at в БД: срок хранится
            # в зашифрованном SecretStore вместе с токеном.
            try:
                from storage.cabinet import oauth_tokens

                tokens = oauth_tokens(connection_id) or {}
            except Exception:
                tokens = {}
            expires = _parse_expiry(tokens.get("expires_at"))
        now = datetime.now(timezone.utc)
        if expires is not None:
            if expires > now + REFRESH_WINDOW:
                return row
        elif not tokens.get("refresh_token"):
            # Нет ни срока действия, ни refresh_token: свежесть не доказана.
            raise reauth_required(
                "Не удалось подтвердить срок действия токена: переподключите источник."
            )
        try:
            # Ленивый импорт разрывает цикл auth.store ↔ storage.cabinet.
            from storage.cabinet import refresh_connection_token

            refresh_connection_token(connection_id)
        except Exception as exc:
            from auth.yandex_provider import ProviderOAuthError

            if isinstance(exc, ProviderOAuthError):
                message = str(exc)
                if "переподключ" not in message.lower():
                    message = (f"Не удалось обновить токен: {message}. "
                               "Переподключите источник.")
                raise reauth_required(message) from exc
            raise reauth_required(
                "Подключение источника истекло: обновить токен автоматически не удалось."
            ) from exc
        refreshed = db.query_one(
            "SELECT * FROM connections WHERE connection_id=?", (connection_id,)
        )
        if refreshed is None:
            raise reauth_required("Подключение источника больше не найдено.")
        row = dict(refreshed)
        expires = _parse_expiry(row.get("expires_at"))
        if expires is not None and expires <= datetime.now(timezone.utc):
            raise reauth_required(
                "Подключение источника истекло: переподключите источник."
            )
        return row

    def clear_knowledge(self) -> None:
        """Сбросить все grants (тестовая изоляция и явный отзыв знания)."""
        db.execute("DELETE FROM knowledge_grants")

    def mark_knowledge(self, owner: str, action_id: str) -> None:
        now = datetime.now(timezone.utc)
        db.execute(
            "INSERT OR REPLACE INTO knowledge_grants(owner, action_id, granted_at, expires_at)"
            " VALUES(?,?,?,?)",
            (owner, action_id, _iso(now), _iso(now + KNOWLEDGE_TTL)),
        )

    def revoke_knowledge(self, owner: str, action_id: str) -> None:
        db.execute(
            "DELETE FROM knowledge_grants WHERE owner=? AND action_id=?", (owner, action_id)
        )

    def has_knowledge(self, owner: str, action_id: str) -> bool:
        row = db.query_one(
            "SELECT expires_at FROM knowledge_grants WHERE owner=? AND action_id=?",
            (owner, action_id),
        )
        if row is None:
            return False
        expires = _parse_expiry(row["expires_at"])
        if expires is None or expires <= datetime.now(timezone.utc):
            self.revoke_knowledge(owner, action_id)
            return False
        return True


def current_owner() -> str:
    owner = os.environ.get("MAIS_MCP_OWNER")
    if not owner:
        raise AuthError("MCP token owner is not configured")
    return owner


STORE = ConnectionStore()
