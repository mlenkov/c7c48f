"""Долгие операции в SQLite: intent_id, summary_hash, статусы, идемпотентность."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import uuid
from datetime import datetime, timezone

from storage import db


def canonical_plan(plan: dict) -> str:
    return json.dumps(plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def summary_hash(plan: dict) -> str:
    return hashlib.sha256(canonical_plan(plan).encode("utf-8")).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _row_to_intent(row) -> dict:
    return {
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


class IntentStore:
    def prepare(self, owner: str, action_id: str, connection_id: str | None,
                arguments: dict, idempotency_key: str) -> tuple[dict, bool]:
        """Создать intent или вернуть уже созданный по idempotency_key.

        Проверка ключа и оба INSERT идут в одной ``BEGIN IMMEDIATE``
        транзакции: сбой между INSERT'ами не оставляет intent-сироту, а
        конкурентный prepare с тем же ключом видит закоммиченную строку и
        возвращает её с ``created=False`` вместо ``KeyError``/гонки.
        """
        intent_id = str(uuid.uuid4())
        plan = {"action_id": action_id, "connection_id": connection_id, "input": arguments}
        now = _now()
        try:
            with db.write_transaction() as con:
                existing = con.execute(
                    "SELECT intent_id FROM idempotency WHERE owner=? AND action_id=? AND idem_key=?",
                    (owner, action_id, idempotency_key),
                ).fetchone()
                if existing is not None:
                    intent_id = existing["intent_id"]
                    created = False
                else:
                    con.execute(
                        "INSERT INTO intents(intent_id,owner,action_id,connection_id,status,plan,summary_hash,created_at,updated_at)"
                        " VALUES(?,?,?,?,?,?,?,?,?)",
                        (intent_id, owner, action_id, connection_id, "prepared", canonical_plan(plan), summary_hash(plan), now, now),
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
            return self.get(row["intent_id"], owner), False
        return self.get(intent_id, owner), created

    def get(self, intent_id: str, owner: str) -> dict:
        row = db.query_one("SELECT * FROM intents WHERE intent_id=?", (intent_id,))
        if row is None or row["owner"] != owner:
            raise KeyError(intent_id)
        return _row_to_intent(row)

    def confirm(self, intent_id: str, owner: str, confirmation: dict) -> dict:
        intent = self.get(intent_id, owner)
        if confirmation.get("mode") != "agent_chat_confirmed" or confirmation.get("confirmed") is not True:
            raise ValueError("confirmation must be agent_chat_confirmed with confirmed=true")
        if confirmation.get("summary_hash") != intent["summary_hash"]:
            raise ValueError("summary_hash does not match the prepared plan")
        if intent["status"] != "prepared":
            raise ValueError(f"intent is already {intent['status']}")
        db.execute("UPDATE intents SET status=?, updated_at=? WHERE intent_id=?", ("confirmed", _now(), intent_id))
        return self.get(intent_id, owner)

    def mark_executed(self, intent_id: str, owner: str, artifact: dict) -> dict:
        self.get(intent_id, owner)
        db.execute(
            "UPDATE intents SET status=?, artifact=?, updated_at=? WHERE intent_id=?",
            ("executed", json.dumps(artifact, ensure_ascii=False), _now(), intent_id),
        )
        return self.get(intent_id, owner)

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
