"""Атомарность IntentStore.prepare (B4, P0).

Проверка ключа идемпотентности и оба INSERT (intents + idempotency) должны
идти в одной ``BEGIN IMMEDIATE`` транзакции. Иначе сбой между INSERT'ами
оставляет intent-сироту, а повтор с тем же ключом падает на ``KeyError``.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from mcp.errors import ToolError
from retention import prune

from reports.intents import IntentStore
from storage import db
from tests.db_isolation import TemporaryDatabaseTest

OWNER = "owner-atomic"


class IntentAtomicityTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        db.reset_pool()
        self.store = IntentStore()

    def tearDown(self):
        try:
            db.reset_pool()
        finally:
            super().tearDown()

    def _prepare(self, key: str, store: IntentStore | None = None):
        return (store or self.store).prepare(
            OWNER, "direct.campaigns.create", "conn-1", {"name": "test"}, key
        )

    def _count(self, table: str) -> int:
        return db.query_one(f"SELECT COUNT(*) FROM {table}")[0]

    def test_success_creates_intent_and_idempotency_rows(self):
        intent, created = self._prepare("key-success")

        self.assertTrue(created)
        self.assertEqual(intent["status"], "prepared")
        self.assertEqual(intent["plan"]["input"], {"name": "test"})
        self.assertEqual(self._count("intents"), 1)
        self.assertEqual(self._count("idempotency"), 1)
        row = db.query_one("SELECT intent_id FROM idempotency WHERE idem_key=?", ("key-success",))
        self.assertEqual(row["intent_id"], intent["intent_id"])

    def test_failed_second_insert_rolls_back_intent(self):
        # Второй INSERT падает по-настоящему, внутри транзакции: триггер
        # отменяет вставку idempotency, как это сделал бы сбой/IntegrityError.
        db.execute(
            "CREATE TRIGGER fail_idem BEFORE INSERT ON idempotency"
            " BEGIN SELECT RAISE(ABORT, 'idempotency insert failed'); END"
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self._prepare("key-fail")

        self.assertEqual(self._count("intents"), 0)
        self.assertEqual(self._count("idempotency"), 0)

        # Откат не оставил «занятого» ключа: тот же prepare проходит.
        db.execute("DROP TRIGGER fail_idem")
        intent, created = self._prepare("key-fail")
        self.assertTrue(created)
        self.assertEqual(self._count("intents"), 1)

    def test_repeat_with_same_key_returns_existing_intent(self):
        first, created_first = self._prepare("key-repeat")
        second, created_second = self._prepare("key-repeat")

        self.assertTrue(created_first)
        self.assertFalse(created_second)
        self.assertEqual(second["intent_id"], first["intent_id"])
        self.assertEqual(second["summary_hash"], first["summary_hash"])
        self.assertEqual(self._count("intents"), 1)
        self.assertEqual(self._count("idempotency"), 1)

    def test_concurrent_prepare_same_key_creates_one_intent(self):
        workers = 8
        barrier = threading.Barrier(workers)

        def run(_: int):
            store = IntentStore()
            barrier.wait(timeout=10)
            return self._prepare("key-concurrent", store)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(run, range(workers)))

        intent_ids = {intent["intent_id"] for intent, _ in results}
        self.assertEqual(len(intent_ids), 1)
        self.assertEqual(sum(1 for _, created in results if created), 1)
        self.assertEqual(self._count("intents"), 1)
        self.assertEqual(self._count("idempotency"), 1)


# --- D2/A7: confirm/execute atomicity + TTL + retention ---

def _confirmation(intent: dict) -> dict:
    return {
        "mode": "agent_chat_confirmed",
        "confirmed": True,
        "summary_hash": intent["summary_hash"],
    }


class IntentConfirmAtomicityTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.store = IntentStore()
        os.environ.pop("MAIS_MCP_INTENT_TTL_SECONDS", None)

    def _prepare(self, key="k1"):
        intent, _ = self.store.prepare("owner", "reports.export_metrica_csv", "c1", {"x": 1}, key)
        return intent

    def test_confirm_is_atomic_when_get_is_frozen_prepared(self):
        intent = self._prepare("race")
        frozen = dict(intent)
        original_get = self.store.get

        def frozen_get(intent_id, owner):
            if intent_id == intent["intent_id"]:
                return dict(frozen)
            return original_get(intent_id, owner)

        with patch.object(self.store, "get", side_effect=frozen_get):
            first = self.store.confirm(intent["intent_id"], "owner", _confirmation(intent))
            with self.assertRaises(ToolError) as err:
                self.store.confirm(intent["intent_id"], "owner", _confirmation(intent))
        self.assertEqual(first["status"], "confirmed")
        self.assertIn(err.exception.code, {"conflict", "invalid_state"})

    def test_parallel_confirms_single_winner(self):
        intent = self._prepare("parallel")
        n = 16
        barrier = threading.Barrier(n)
        results = []
        lock = threading.Lock()

        def worker():
            barrier.wait()
            try:
                self.store.confirm(intent["intent_id"], "owner", _confirmation(intent))
                with lock:
                    results.append("ok")
            except ToolError as exc:
                with lock:
                    results.append(exc.code)
            except Exception as exc:  # pragma: no cover
                with lock:
                    results.append(type(exc).__name__)

        threads = [threading.Thread(target=worker) for _ in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(results), n)
        self.assertEqual(results.count("ok"), 1)
        self.assertTrue(all(r in {"conflict", "invalid_state", "intent_expired"} for r in results if r != "ok"))

    def test_expired_intent_cannot_be_confirmed(self):
        intent = self._prepare("expired")
        past = (datetime.now(timezone.utc) - timedelta(seconds=10)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        db.execute("UPDATE intents SET expires_at=? WHERE intent_id=?", (past, intent["intent_id"]))
        with self.assertRaises(ToolError) as err:
            self.store.confirm(intent["intent_id"], "owner", _confirmation(intent))
        self.assertEqual(err.exception.code, "intent_expired")

    def test_mark_executed_requires_confirmed_state(self):
        intent = self._prepare("exec")
        with self.assertRaises(ToolError) as err:
            self.store.mark_executed(intent["intent_id"], "owner", {"ok": True})
        self.assertEqual(err.exception.code, "invalid_state")

    def test_happy_path_prepare_confirm_execute(self):
        intent, created = self.store.prepare("owner", "reports.export_metrica_csv", "c1", {"x": 1}, "happy")
        self.assertTrue(created)
        self.assertEqual(intent["status"], "prepared")
        self.assertTrue(intent.get("expires_at"))
        confirmed = self.store.confirm(intent["intent_id"], "owner", _confirmation(intent))
        self.assertEqual(confirmed["status"], "confirmed")
        done = self.store.mark_executed(intent["intent_id"], "owner", {"result": 1})
        self.assertEqual(done["status"], "executed")

    def test_prepare_idempotency_still_returns_same_intent(self):
        a, created_a = self.store.prepare("owner", "reports.export_metrica_csv", "c1", {"x": 1}, "idem")
        b, created_b = self.store.prepare("owner", "reports.export_metrica_csv", "c1", {"x": 1}, "idem")
        self.assertTrue(created_a)
        self.assertFalse(created_b)
        self.assertEqual(a["intent_id"], b["intent_id"])


class IntentRetentionTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        os.environ.pop("MAIS_MCP_INTENT_TTL_SECONDS", None)

    def test_prune_removes_expired_prepared_confirmed_and_old_executed(self):
        from retention import prune

        now = datetime(2026, 1, 10, tzinfo=timezone.utc)
        past = "2026-01-01T00:00:00Z"
        future = "2026-01-11T00:00:00Z"
        old = "2025-01-01T00:00:00Z"
        db.execute(
            "INSERT INTO intents(intent_id,owner,action_id,connection_id,status,plan,summary_hash,created_at,updated_at,artifact,expires_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            ("exp-prep", "o", "a", "c", "prepared", "{}", "h1", past, past, None, past),
        )
        db.execute(
            "INSERT INTO idempotency(owner,action_id,idem_key,intent_id) VALUES(?,?,?,?)",
            ("o", "a", "k1", "exp-prep"),
        )
        db.execute(
            "INSERT INTO intents(intent_id,owner,action_id,connection_id,status,plan,summary_hash,created_at,updated_at,artifact,expires_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            ("ok-prep", "o", "a", "c", "prepared", "{}", "h2", past, past, None, future),
        )
        db.execute(
            "INSERT INTO idempotency(owner,action_id,idem_key,intent_id) VALUES(?,?,?,?)",
            ("o", "a", "k2", "ok-prep"),
        )
        db.execute(
            "INSERT INTO intents(intent_id,owner,action_id,connection_id,status,plan,summary_hash,created_at,updated_at,artifact,expires_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            ("old-exec", "o", "a", "c", "executed", "{}", "h3", old, old, "{}", None),
        )
        db.execute(
            "INSERT INTO idempotency(owner,action_id,idem_key,intent_id) VALUES(?,?,?,?)",
            ("o", "a", "k3", "old-exec"),
        )

        result = prune(now=now)

        ids = {row["intent_id"] for row in db.query("SELECT intent_id FROM intents")}
        self.assertNotIn("exp-prep", ids)
        self.assertNotIn("old-exec", ids)
        self.assertIn("ok-prep", ids)
        idem = {row["intent_id"] for row in db.query("SELECT intent_id FROM idempotency")}
        self.assertNotIn("exp-prep", idem)
        self.assertIn("ok-prep", idem)
        self.assertGreaterEqual(result.get("intents", 0), 2)


if __name__ == "__main__":
    unittest.main()


class IdempotencyPayloadConflictTest(TemporaryDatabaseTest, unittest.TestCase):
    """A8: same idempotency key with different payload must conflict."""

    def setUp(self):
        super().setUp()
        self.store = IntentStore()
        os.environ.pop("MAIS_MCP_INTENT_TTL_SECONDS", None)

    def test_same_key_different_input_conflicts_and_keeps_original_plan(self):
        first, created = self.store.prepare("owner", "reports.export_metrica_csv", "c1", {"x": 1}, "idem-a8")
        self.assertTrue(created)
        with self.assertRaises(ToolError) as err:
            self.store.prepare("owner", "reports.export_metrica_csv", "c1", {"x": 999}, "idem-a8")
        self.assertEqual(err.exception.code, "conflict")
        # original intent unchanged
        stored = self.store.get(first["intent_id"], "owner")
        self.assertEqual(stored["plan"]["input"], {"x": 1})
        self.assertEqual(stored["summary_hash"], first["summary_hash"])

    def test_same_key_same_input_is_idempotent_reuse(self):
        first, created1 = self.store.prepare("owner", "reports.export_metrica_csv", "c1", {"x": 1}, "idem-same")
        second, created2 = self.store.prepare("owner", "reports.export_metrica_csv", "c1", {"x": 1}, "idem-same")
        self.assertTrue(created1)
        self.assertFalse(created2)
        self.assertEqual(first["intent_id"], second["intent_id"])

    def test_same_key_different_connection_id_conflicts(self):
        self.store.prepare("owner", "reports.export_metrica_csv", "c1", {"x": 1}, "idem-conn")
        with self.assertRaises(ToolError) as err:
            self.store.prepare("owner", "reports.export_metrica_csv", "c2", {"x": 1}, "idem-conn")
        self.assertEqual(err.exception.code, "conflict")

    def test_different_key_creates_new_intent(self):
        first, created1 = self.store.prepare("owner", "reports.export_metrica_csv", "c1", {"x": 1}, "idem-k1")
        second, created2 = self.store.prepare("owner", "reports.export_metrica_csv", "c1", {"x": 1}, "idem-k2")
        self.assertTrue(created1)
        self.assertTrue(created2)
        self.assertNotEqual(first["intent_id"], second["intent_id"])
