"""Атомарность IntentStore.prepare (B4, P0).

Проверка ключа идемпотентности и оба INSERT (intents + idempotency) должны
идти в одной ``BEGIN IMMEDIATE`` транзакции. Иначе сбой между INSERT'ами
оставляет intent-сироту, а повтор с тем же ключом падает на ``KeyError``.
"""

from __future__ import annotations

import sqlite3
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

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
