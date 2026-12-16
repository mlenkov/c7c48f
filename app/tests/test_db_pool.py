"""Пул SQLite-соединений: переиспользование, границы и изоляция.

`storage.db.connect()` теперь отдаёт соединение из пула, а `close()` у
выданного соединения возвращает его в пул (с rollback открытой транзакции),
поэтому вызывающий код, который сам открывает и закрывает соединение, не
платит за новый файловый дескриптор на каждую операцию.
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from storage import db
from tests.db_isolation import TemporaryDatabaseTest


class PoolTestCase(TemporaryDatabaseTest, unittest.TestCase):
    """Свежий пул и свежая БД на каждый тест."""

    def setUp(self):
        super().setUp()
        db.reset_pool()

    def tearDown(self):
        try:
            db.reset_pool()
        finally:
            super().tearDown()


class ConnectionReuseTest(PoolTestCase):
    def test_repeated_queries_share_one_underlying_connection(self):
        real_connect = sqlite3.connect
        with patch.object(db.sqlite3, "connect", wraps=real_connect) as spy:
            db.query_one("SELECT 1 AS n")
            db.query_one("SELECT 2 AS n")
        self.assertEqual(spy.call_count, 1)

    def test_repeated_writes_share_one_underlying_connection(self):
        real_connect = sqlite3.connect
        with patch.object(db.sqlite3, "connect", wraps=real_connect) as spy:
            for i in range(3):
                db.execute(
                    "INSERT INTO users(owner, login) VALUES(?, ?)",
                    (f"owner-{i}", f"login-{i}"),
                )
        self.assertEqual(spy.call_count, 1)
        self.assertEqual(
            db.query_one(
                "SELECT COUNT(*) FROM users WHERE owner LIKE 'owner-%'"
            )[0],
            3,
        )

    def test_different_paths_get_different_connections(self):
        first_path = os.environ["MAIS_MCP_DB_PATH"]
        first = db.connect()
        first.close()

        with tempfile.TemporaryDirectory() as other_dir:
            os.environ["MAIS_MCP_DB_PATH"] = str(
                Path(other_dir) / "other.sqlite3"
            )
            second = db.connect()
            second.close()
            self.assertIsNot(second, first)

        os.environ["MAIS_MCP_DB_PATH"] = first_path
        again = db.connect()
        try:
            self.assertIs(again, first)
        finally:
            again.close()


class CloseReturnsToPoolTest(PoolTestCase):
    def test_explicit_close_does_not_close_underlying_connection(self):
        con = db.connect()
        con.execute("SELECT 1").fetchone()
        con.close()

        # Живое соединение: sqlite не бросил ProgrammingError.
        self.assertEqual(con.execute("SELECT 1").fetchone()[0], 1)
        # И следующий connect выдаёт ровно его, а не новое соединение.
        self.assertIs(db.connect(), con)

    def test_close_is_idempotent(self):
        con = db.connect()
        con.close()
        con.close()  # не должно вернуть занятое соединение в пул повторно
        self.assertIs(db.connect(), con)


class PoolBoundsTest(PoolTestCase):
    def test_pool_is_bounded_and_evicts_oldest(self):
        first = db.connect()
        first.close()

        for i in range(12):
            with tempfile.TemporaryDirectory() as directory:
                os.environ["MAIS_MCP_DB_PATH"] = str(
                    Path(directory) / f"db-{i}.sqlite3"
                )
                con = db.connect()
                con.close()

        stats = db._pool.stats()
        self.assertLessEqual(stats["open"], db._POOL_MAX_TOTAL)
        self.assertLessEqual(stats["per_thread"], db._POOL_MAX_PER_THREAD)

        # Самое старое соединение действительно закрыто, а не висит fd-ом.
        with self.assertRaises(sqlite3.ProgrammingError):
            first.execute("SELECT 1")


class TransactionResetTest(PoolTestCase):
    def test_open_transaction_is_rolled_back_on_return(self):
        con = db.connect()
        try:
            con.execute("BEGIN")
            con.execute(
                "INSERT INTO users(owner, login) VALUES('rolled-back', 'x')"
            )
            self.assertTrue(con.in_transaction)
        finally:
            con.close()

        again = db.connect()
        try:
            self.assertIs(again, con)
            self.assertFalse(again.in_transaction)
            count = again.execute(
                "SELECT COUNT(*) FROM users WHERE owner='rolled-back'"
            ).fetchone()[0]
            self.assertEqual(count, 0)
        finally:
            again.close()


class InitOnceWithPoolTest(PoolTestCase):
    def test_schema_init_is_not_repeated(self):
        calls = []
        real_init = db._init

        def counting(con):
            calls.append(1)
            return real_init(con)

        with patch.object(db, "_init", side_effect=counting):
            for _ in range(3):
                db.query_one("SELECT 1 AS n")
        self.assertEqual(len(calls), 1)

    def test_schema_is_rebuilt_when_file_is_recreated(self):
        calls = []
        real_init = db._init

        def counting(con):
            calls.append(1)
            return real_init(con)

        path = Path(os.environ["MAIS_MCP_DB_PATH"])
        with patch.object(db, "_init", side_effect=counting):
            db.query_one("SELECT 1 AS n")
            path.unlink(missing_ok=True)
            db.query_one("SELECT 1 AS n")
        self.assertEqual(len(calls), 2)


class ThreadIsolationTest(PoolTestCase):
    def test_connection_is_not_shared_between_threads(self):
        barrier = threading.Barrier(2, timeout=5)
        connections: dict[str, sqlite3.Connection] = {}
        errors: list[BaseException] = []

        def worker(name: str) -> None:
            try:
                con = db.connect()
                connections[name] = con
                barrier.wait()
                con.execute("SELECT 1").fetchone()
                con.close()
            except BaseException as exc:  # noqa: BLE001 — тест обязан увидеть сбой
                errors.append(exc)

        threads = [
            threading.Thread(target=worker, args=(name,)) for name in ("a", "b")
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)

        self.assertEqual(errors, [])
        self.assertIsNot(connections["a"], connections["b"])


if __name__ == "__main__":
    unittest.main()


class BusyRetryCounterTest(unittest.TestCase):
    def setUp(self):
        from storage import db

        self.db = db
        db.reset_busy_retries()

    def test_lock_error_is_counted_and_retried(self):
        import sqlite3
        from unittest.mock import MagicMock, patch

        cursor = MagicMock()
        cursor.rowcount = 1
        fake = MagicMock()
        fake.execute.side_effect = [
            sqlite3.OperationalError("database is locked"),
            cursor,
        ]
        with patch.object(self.db, "connect", return_value=fake), \
             patch.object(self.db, "_WRITE_RETRY_SLEEP", 0), \
             patch.object(self.db.time, "sleep"):
            self.assertEqual(self.db.execute("UPDATE x SET y=1"), 1)
        self.assertEqual(self.db.busy_retries(), 1)
        self.assertEqual(fake.execute.call_count, 2)
