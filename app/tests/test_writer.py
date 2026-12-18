"""Тесты батчевого writer'а телеметрии и его интеграции с биллингом/аудитом.

Проверяется контракт `storage.writer.Writer`: результаты Future, group commit
(меньше коммитов, чем вызовов), порядок, откат пачки с повторным выполнением
по одному, `submit_many` (один queue-item и одна транзакция на список),
fallback при переполнении, flush/stop и синхронный режим
`MAIS_MCP_TELEMETRY_ASYNC=0`.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
import unittest
from concurrent.futures import Future
from unittest.mock import patch

from billing import service as billing_service
from billing.service import record_usage
from mais_mcp import audit as audit_module
from storage import db
from storage import writer as telemetry_writer
from storage.writer import Writer
from tests.db_isolation import TemporaryDatabaseTest

ACTION = "direct.campaigns.list"
OWNER = "writer.owner"


class _CountingWriter(Writer):
    """Writer со счётчиком фактических коммитов (spy на commit)."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.commit_calls = 0

    def _commit(self, con):
        self.commit_calls += 1
        super()._commit(con)


class WriterTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self._writers: list[Writer] = []
        db.execute("CREATE TABLE IF NOT EXISTS probe(v INTEGER UNIQUE)")
        self.addCleanup(self._stop_writers)

    def _writer(self, **kwargs) -> Writer:
        writer = Writer(**kwargs)
        self._writers.append(writer)
        return writer

    def _stop_writers(self) -> None:
        for writer in reversed(self._writers):
            writer.stop()
        telemetry_writer.shutdown()

    # 1. Отправленные функции выполняются, Future получает результат.
    def test_submitted_function_runs_and_returns_result(self):
        writer = self._writer()
        future = writer.submit(
            lambda con: con.execute("INSERT INTO probe(v) VALUES(7)").rowcount,
            wait=True,
        )
        self.assertEqual(future.result(timeout=2), 1)
        row = db.query_one("SELECT COUNT(*) AS n FROM probe")
        self.assertEqual(row["n"], 1)

    # 2. N вызовов из разных потоков коммитятся меньшим числом транзакций.
    def test_concurrent_submits_use_group_commit(self):
        writers = 16
        writer = _CountingWriter(batch_size=1000, linger=0.05)
        self._writers.append(writer)
        barrier = threading.Barrier(writers)

        def worker(index: int) -> None:
            barrier.wait(timeout=10)
            writer.submit(
                lambda con, index=index: con.execute(
                    "INSERT INTO probe(v) VALUES(?)", (index,)
                ).rowcount
            )

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(writers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)

        self.assertTrue(writer.flush(timeout=10))
        self.assertEqual(db.query_one("SELECT COUNT(*) AS n FROM probe")["n"], writers)
        self.assertLess(writer.commit_calls, writers)
        self.assertGreaterEqual(writer.commit_calls, 1)

    # 3. Порядок функций сохраняется.
    def test_functions_run_in_submission_order(self):
        writer = self._writer(batch_size=1000, linger=0.05)
        seen: list[int] = []
        for value in range(200):
            writer.submit(lambda con, value=value: seen.append(value))

        self.assertTrue(writer.flush(timeout=10))
        self.assertEqual(seen, list(range(200)))

    # 4. Ошибка одного элемента не теряет остальные.
    def test_batch_error_rolls_back_and_retries_individually(self):
        writer = self._writer(batch_size=1000, linger=0.05)
        futures = [
            writer.submit(
                lambda con, value=value: con.execute(
                    "INSERT INTO probe(v) VALUES(?)", (value,)
                ).rowcount
            )
            for value in (1, 2, 2, 4, 5)
        ]
        self.assertTrue(writer.flush(timeout=10))

        rows = db.query("SELECT v FROM probe ORDER BY v")
        self.assertEqual([row["v"] for row in rows], [1, 2, 4, 5])
        # Дубликат (третий элемент) получил исключение, остальные — результат.
        with self.assertRaises(sqlite3.IntegrityError):
            futures[2].result(timeout=2)
        for index in (0, 1, 3, 4):
            self.assertEqual(futures[index].result(timeout=2), 1)
        stats = writer.stats()
        self.assertGreaterEqual(stats["batch_errors"], 1)
        self.assertGreaterEqual(stats["errors"], 1)
        self.assertEqual(stats["pending"], 0)

    # 5. Переполнение очереди → синхронный fallback, событие не потеряно.
    def test_overflow_falls_back_without_losing_event(self):
        writer = self._writer(queue_size=1, batch_size=1, linger=0.0)
        started = threading.Event()
        release = threading.Event()

        def blocked(con):
            started.set()
            release.wait(5)
            return "blocked"

        first = writer.submit(blocked)
        self.assertTrue(started.wait(5), "writer должен был взять первый элемент")
        second = writer.submit(blocked)  # занимает единственный слот очереди
        # Writer держит write-lock, пока blocked() ждёт: fallback обязан
        # дождаться коммита пачки, поэтому отпускаем её из другого потока.
        threading.Thread(
            target=lambda: (time.sleep(0.2), release.set()), daemon=True
        ).start()
        third = writer.submit(
            lambda con: con.execute("INSERT INTO probe(v) VALUES(3)").rowcount,
            wait=True,
        )

        self.assertEqual(third.result(timeout=5), 1)
        for future in (first, second):
            self.assertEqual(future.result(timeout=5), "blocked")
        self.assertTrue(writer.flush(timeout=5))
        self.assertEqual(db.query_one("SELECT COUNT(*) AS n FROM probe")["n"], 1)
        self.assertGreaterEqual(writer.stats()["overflow"], 1)

    # 6. flush() гарантирует коммит всех отправленных элементов.
    def test_flush_commits_everything(self):
        writer = self._writer()
        for value in range(50):
            writer.submit(
                lambda con, value=value: con.execute(
                    "INSERT INTO probe(v) VALUES(?)", (value,)
                ).rowcount
            )
        self.assertTrue(writer.flush(timeout=10))
        self.assertEqual(db.query_one("SELECT COUNT(*) AS n FROM probe")["n"], 50)
        stats = writer.stats()
        self.assertEqual(stats["pending"], 0)
        self.assertEqual(stats["enqueued"], 50)

    # 7. stop() останавливает поток и закрывает соединение.
    def test_stop_stops_thread_and_closes_connection(self):
        writer = self._writer()
        writer.submit(lambda con: 1, wait=True)
        thread, con = writer._thread, writer._con
        self.assertIsNotNone(thread)
        self.assertIsNotNone(con)

        writer.stop(timeout=10)

        self.assertFalse(thread.is_alive())
        self.assertIsNone(writer._con)
        self.assertFalse(writer.stats()["running"])

    # 8. MAIS_MCP_TELEMETRY_ASYNC=0 → прежняя синхронная запись.
    def test_sync_flag_bypasses_writer(self):
        with patch.dict(os.environ, {telemetry_writer.ASYNC_FLAG: "0"}):
            with patch.object(
                telemetry_writer,
                "get_writer",
                side_effect=AssertionError("async writer must not be used"),
            ):
                record_usage(OWNER, ACTION, "read", "ok", units=2)
                audit_module.log_event("execute_action", owner=OWNER, tool="mcp")

            # Сразу после возврата строки уже закоммичены.
            events = db.query_one(
                "SELECT COUNT(*) AS n FROM usage_events WHERE owner=?", (OWNER,)
            )
            audits = db.query_one(
                "SELECT COUNT(*) AS n FROM audit_events WHERE owner=?", (OWNER,)
            )
            self.assertEqual(events["n"], 1)
            self.assertEqual(audits["n"], 1)

    # 9. submit_many: результаты возвращаются в порядке переданных функций.
    def test_submit_many_preserves_order_and_returns_results(self):
        writer = self._writer()
        futures = writer.submit_many(
            [
                lambda con, value=1: (
                    value,
                    con.execute("INSERT INTO probe(v) VALUES(?)", (value,)).rowcount,
                ),
                lambda con, value=2: (
                    value,
                    con.execute("INSERT INTO probe(v) VALUES(?)", (value,)).rowcount,
                ),
            ],
            wait=True,
        )

        self.assertEqual(len(futures), 2)
        self.assertEqual([future.result(timeout=2) for future in futures], [(1, 1), (2, 1)])
        self.assertEqual(db.query_one("SELECT COUNT(*) AS n FROM probe")["n"], 2)

    # 10. submit_many: весь список — один queue-item и один коммит.
    def test_submit_many_uses_one_commit_for_whole_list(self):
        writer = _CountingWriter(batch_size=1000, linger=0.05)
        self._writers.append(writer)
        before = writer.commit_calls

        futures = writer.submit_many(
            [
                lambda con, value=value: con.execute(
                    "INSERT INTO probe(v) VALUES(?)", (value,)
                ).rowcount
                for value in (1, 2, 3)
            ],
            wait=True,
        )

        self.assertTrue(all(future.done() for future in futures))
        self.assertEqual([future.result(timeout=2) for future in futures], [1, 1, 1])
        self.assertEqual(writer.commit_calls - before, 1)
        self.assertLess(writer.commit_calls - before, len(futures))

    # 11. submit_many: ошибка одного элемента не теряет остальные.
    def test_submit_many_error_keeps_other_results(self):
        db.execute("INSERT INTO probe(v) VALUES(2)")
        writer = self._writer(batch_size=1000, linger=0.05)

        futures = writer.submit_many(
            [
                lambda con, value=1: con.execute(
                    "INSERT INTO probe(v) VALUES(?)", (value,)
                ).rowcount,
                lambda con, value=2: con.execute(
                    "INSERT INTO probe(v) VALUES(?)", (value,)
                ).rowcount,
                lambda con, value=3: con.execute(
                    "INSERT INTO probe(v) VALUES(?)", (value,)
                ).rowcount,
            ],
            wait=True,
        )

        self.assertEqual(futures[0].result(timeout=2), 1)
        with self.assertRaises(sqlite3.IntegrityError):
            futures[1].result(timeout=2)
        self.assertEqual(futures[2].result(timeout=2), 1)
        rows = db.query("SELECT v FROM probe ORDER BY v")
        self.assertEqual([row["v"] for row in rows], [1, 2, 3])
        stats = writer.stats()
        self.assertGreaterEqual(stats["batch_errors"], 1)
        self.assertGreaterEqual(stats["errors"], 1)
        self.assertEqual(stats["pending"], 0)

    # 12. submit_many при переполнении — inline одним коммитом на весь список.
    def test_submit_many_overflow_runs_inline_in_one_transaction(self):
        writer = _CountingWriter(queue_size=1, batch_size=10, linger=0.0)
        self._writers.append(writer)
        # Занимаем единственный слот очереди; поток не запускаем, чтобы
        # фоновый writer не мог его забрать и коммиты считались детерминированно.
        writer._queue.put_nowait(((lambda con: None, Future()),))
        before = writer.commit_calls

        with patch.object(writer, "_ensure_started", return_value=None):
            futures = writer.submit_many(
                [
                    lambda con, value=value: con.execute(
                        "INSERT INTO probe(v) VALUES(?)", (value,)
                    ).rowcount
                    for value in (1, 2, 3)
                ],
                wait=True,
            )

        self.assertEqual([future.result(timeout=2) for future in futures], [1, 1, 1])
        self.assertEqual(writer.commit_calls - before, 1)
        self.assertEqual(
            db.query_one("SELECT COUNT(*) AS n FROM probe")["n"], 3
        )
        self.assertEqual(writer.stats()["overflow"], 3)

    # 13. submit_many с пустым списком — no-op без коммита.
    def test_submit_many_empty_list_is_noop(self):
        writer = _CountingWriter()
        self._writers.append(writer)
        self.assertEqual(writer.submit_many([], wait=True), [])
        self.assertEqual(writer.commit_calls, 0)
        self.assertEqual(writer.stats()["pending"], 0)
        self.assertIsNone(writer._thread)

    # 14. Интеграция: record_usage + flush → события и rollup согласованы.
    def test_record_usage_and_rollup_stay_consistent(self):
        record_usage(OWNER, ACTION, "read", "ok", units=2, cost_rub=1.5)
        record_usage(OWNER, ACTION, "read", "ok", units=3, cost_rub=0.5)
        self.assertTrue(telemetry_writer.flush(timeout=10))

        totals = db.query_one(
            "SELECT COALESCE(SUM(units), 0) AS units, COUNT(*) AS calls,"
            " COALESCE(SUM(cost_rub), 0) AS cost FROM usage_events WHERE owner=?",
            (OWNER,),
        )
        self.assertEqual(totals["units"], 5)
        self.assertEqual(totals["calls"], 2)

        for window in ("daily", "weekly"):
            rollup = db.query_one(
                "SELECT COALESCE(SUM(units), 0) AS units,"
                " COALESCE(SUM(calls), 0) AS calls,"
                " COALESCE(SUM(cost_rub), 0) AS cost FROM usage_rollups"
                " WHERE owner=? AND window=?",
                (OWNER, window),
            )
            self.assertEqual(rollup["units"], totals["units"], window)
            self.assertEqual(rollup["calls"], totals["calls"], window)
            self.assertAlmostEqual(rollup["cost"], totals["cost"], places=6)


class WriterQueueUnitTest(TemporaryDatabaseTest, unittest.TestCase):
    """Поведение очереди без БД: приём, синхронный fallback, flush."""

    def setUp(self):
        super().setUp()
        self.writer: Writer | None = None
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        if self.writer is not None:
            self.writer.stop()
        telemetry_writer.shutdown()

    def test_flush_waits_for_blocked_batch(self):
        self.writer = Writer(batch_size=1, linger=0.0)
        release = threading.Event()
        started = threading.Event()

        def slow(con):
            started.set()
            release.wait(5)
            return "done"

        future = self.writer.submit(slow)
        self.assertTrue(started.wait(5))
        threading.Thread(target=lambda: (time.sleep(0.05), release.set()), daemon=True).start()

        self.assertTrue(self.writer.flush(timeout=5))
        self.assertEqual(future.result(timeout=1), "done")

    def test_stats_snapshot_has_counters(self):
        self.writer = Writer()
        self.writer.submit(lambda con: None)
        self.assertTrue(self.writer.flush(timeout=5))
        stats = self.writer.stats()
        for key in ("enqueued", "batches", "commits", "items", "overflow", "pending"):
            self.assertIn(key, stats)
        self.assertEqual(stats["pending"], 0)


if __name__ == "__main__":
    unittest.main()
