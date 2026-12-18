"""Долгие операции в SQLite: intent_id, summary_hash, статусы, идемпотентность."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone

from mais_mcp.errors import conflict, intent_expired, intent_not_found, invalid_confirmation, invalid_state
from storage import db

DEFAULT_INTENT_TTL_SECONDS = 1800


def _ttl_seconds() -> int:
    raw = os.environ.get("MAIS_MCP_INTENT_TTL_SECONDS")
    if raw is None or not str(raw).strip():
        return DEFAULT_INTENT_TTL_SECONDS
    try:
        value = int(str(raw).strip())
    except ValueError:
        return DEFAULT_INTENT_TTL_SECONDS
    return value if value > 0 else DEFAULT_INTENT_TTL_SECONDS


def canonical_plan(plan: dict) -> str:
    return json.dumps(plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def summary_hash(plan: dict) -> str:
    return hashlib.sha256(canonical_plan(plan).encode("utf-8")).hexdigest()


def _now_dt() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _now() -> str:
    return _now_dt().isoformat().replace("+00:00", "Z")


def _expires_at(now: datetime | None = None) -> str:
    base = now or _now_dt()
    return (base + timedelta(seconds=_ttl_seconds())).isoformat().replace("+00:00", "Z")


def _row_to_intent(row) -> dict:
    data = {
        "intent_id": row["intent_id"],
        "owner": row["owner"],
        "action_id": row["action_id"],
        "connection_id": row["connection_id"],
        "status": row["status"],
        "plan": json.loads(row["plan"]),
        "summary_hash": row["summary_hash"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "artifact": json.loads(row["artifact"]) if row["artifact"] else None,
    }
    keys = set(row.keys()) if hasattr(row, "keys") else set()
    if "expires_at" in keys:
        data["expires_at"] = row["expires_at"]
    return data


class IntentStore:
    def prepare(self, owner: str, action_id: str, connection_id: str | None,
                arguments: dict, idempotency_key: str) -> tuple[dict, bool]:
        """Создать intent или вернуть уже созданный по idempotency_key.

        Проверка ключа и оба INSERT идут в одной ``BEGIN IMMEDIATE``
        транзакции: сбой между INSERT'ами не оставляет intent-сироту, а
        конкурентный prepare с тем же ключом видит закоммиченную строку и
        возвращает её с ``created=False`` вместо ``KeyError``/гонки.
        Повтор того же ключа с другим payload (summary_hash отличается)
        отклоняется как conflict: иначе клиент мог бы исполнить старый план.
        """
        intent_id = str(uuid.uuid4())
        plan = {"action_id": action_id, "connection_id": connection_id, "input": arguments}
        new_hash = summary_hash(plan)
        now_dt = _now_dt()
        now = now_dt.isoformat().replace("+00:00", "Z")
        expires_at = _expires_at(now_dt)
        try:
            with db.write_transaction() as con:
                existing = con.execute(
                    "SELECT intent_id FROM idempotency WHERE owner=? AND action_id=? AND idem_key=?",
                    (owner, action_id, idempotency_key),
                ).fetchone()
                if existing is not None:
                    intent_id = existing["intent_id"]
                    row = con.execute(
                        "SELECT * FROM intents WHERE intent_id=? AND owner=?",
                        (intent_id, owner),
                    ).fetchone()
                    if row is None:
                        raise intent_not_found(intent_id)
                    if row["summary_hash"] != new_hash:
                        raise conflict(
                            "Idempotency key was already used with a different payload.",
                        )
                    return _row_to_intent(row), False

                con.execute(
                    "INSERT INTO intents(intent_id,owner,action_id,connection_id,status,plan,summary_hash,created_at,updated_at,expires_at)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (intent_id, owner, action_id, connection_id, "prepared", canonical_plan(plan), new_hash, now, now, expires_at),
                )
                con.execute(
                    "INSERT INTO idempotency(owner,action_id,idem_key,intent_id) VALUES(?,?,?,?)",
                    (owner, action_id, idempotency_key, intent_id),
                )
                created = True
        except sqlite3.IntegrityError:
            # Другой путь мог записать тот же ключ вне write_transaction:
            # транзакция уже откатилась (сироты нет), читаем победителя.
            row = db.query_one(
                "SELECT intent_id FROM idempotency WHERE owner=? AND action_id=? AND idem_key=?",
                (owner, action_id, idempotency_key),
            )
            if row is None:
                raise
            existing_intent = self.get(row["intent_id"], owner)
            if existing_intent["summary_hash"] != new_hash:
                raise conflict(
                    "Idempotency key was already used with a different payload.",
                )
            return existing_intent, False
        return self.get(intent_id, owner), created

    def get(self, intent_id: str, owner: str) -> dict:
        row = db.query_one("SELECT * FROM intents WHERE intent_id=?", (intent_id,))
        if row is None or row["owner"] != owner:
            raise KeyError(intent_id)
        return _row_to_intent(row)

    def confirm(self, intent_id: str, owner: str, confirmation: dict) -> dict:
        if confirmation.get("mode") != "agent_chat_confirmed" or confirmation.get("confirmed") is not True:
            raise invalid_confirmation("confirmation must be agent_chat_confirmed with confirmed=true")
        confirmation_hash = confirmation.get("summary_hash")
        if not isinstance(confirmation_hash, str) or not confirmation_hash:
            raise invalid_confirmation("summary_hash is required")
        now = _now()
        with db.write_transaction() as con:
            cur = con.execute(
                "UPDATE intents SET status='confirmed', updated_at=? "
                "WHERE intent_id=? AND owner=? AND status='prepared' "
                "AND expires_at > ? AND summary_hash=?",
                (now, intent_id, owner, now, confirmation_hash),
            )
            if cur.rowcount == 1:
                row = con.execute("SELECT * FROM intents WHERE intent_id=?", (intent_id,)).fetchone()
                return _row_to_intent(row)

            row = con.execute("SELECT * FROM intents WHERE intent_id=?", (intent_id,)).fetchone()
            if row is None:
                raise intent_not_found(intent_id)
            if row["owner"] != owner:
                raise intent_not_found(intent_id)
            if row["status"] != "prepared":
                raise conflict(
                    f"Intent is already {row['status']}; cannot confirm.",
                )
            expires_at = row["expires_at"] if "expires_at" in row.keys() else None
            if not expires_at or str(expires_at) <= now:
                raise intent_expired(intent_id)
            if row["summary_hash"] != confirmation_hash:
                raise invalid_confirmation("summary_hash does not match the prepared plan")
            raise conflict("Intent could not be confirmed due to a concurrent update.")

    def mark_executed(self, intent_id: str, owner: str, artifact: dict) -> dict:
        now = _now()
        with db.write_transaction() as con:
            cur = con.execute(
                "UPDATE intents SET status='executed', artifact=?, updated_at=? "
                "WHERE intent_id=? AND owner=? AND status='confirmed'",
                (json.dumps(artifact, ensure_ascii=False), now, intent_id, owner),
            )
            if cur.rowcount == 1:
                row = con.execute("SELECT * FROM intents WHERE intent_id=?", (intent_id,)).fetchone()
                return _row_to_intent(row)

            row = con.execute("SELECT * FROM intents WHERE intent_id=?", (intent_id,)).fetchone()
            if row is None or row["owner"] != owner:
                raise intent_not_found(intent_id)
            raise invalid_state(
                f"intent is {row['status']}, expected confirmed",
                details={"intent_id": intent_id, "status": row["status"]},
            )

    def mark_unknown(self, intent_id: str, owner: str, reason: str) -> dict:
        self.get(intent_id, owner)
        db.execute(
            "UPDATE intents SET status=?, artifact=?, updated_at=? WHERE intent_id=?",
            ("unknown", json.dumps({"reason": reason}, ensure_ascii=False), _now(), intent_id),
        )
        return self.get(intent_id, owner)


def write_enabled() -> bool:
    return os.environ.get("MAIS_MCP_WRITE_ENABLED", "false").lower() in {"1", "true", "yes"}


STORE = IntentStore()
