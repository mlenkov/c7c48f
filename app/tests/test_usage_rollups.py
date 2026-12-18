"""Usage rollups: проверка лимитов читает O(1)-агрегат, а не SUM по истории.

`usage_rollups` — денормализованный агрегат `usage_events` по окнам лимитов.
`record_usage` пишет событие и инкремент rollup в одной транзакции
(`BEGIN IMMEDIATE`), а `check_limits` читает одну строку на окно. Если строки
ещё нет (данные, записанные до появления rollups), агрегат лениво
восстанавливается из `usage_events` и сохраняется.

Каждый тест работает на временной SQLite-базе.
"""

from __future__ import annotations

import threading
import unittest
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from billing import service as billing_service
from billing.limits import window_start
from billing.service import check_limits, record_usage, rollup_buckets, subscribe
from mais_mcp.handlers import record_usage as handler_record_usage
from storage import db
from tests.db_isolation import TemporaryDatabaseTest

NOW = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
MSK = timezone(timedelta(hours=3))
OWNER = "rollup.owner"
ACTION = "direct.campaigns.list"


def iso(value: datetime) -> str:
    """ISO 8601 UTC с секундами и суффиксом `Z`, как в схеме."""
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


def insert_usage(owner: str, units: int, at: datetime) -> None:
    """Событие с точным временем — без ожидания и реальных часов."""
    db.execute(
        "INSERT INTO usage_events(owner,at,action_id,source,units,cost_rub,outcome,"
        "request_id) VALUES(?,?,?,?,?,0,'ok',NULL)",
        (owner, iso(at), ACTION, "direct", units),
    )


def daily_row(owner: str):
    """Единственная дневная rollup-строка владельца."""
    return db.query_one(
        "SELECT * FROM usage_rollups WHERE owner=? AND window='daily'", (owner,)
    )


@contextmanager
def sql_spy():
    """Записать все SQL-запросы, выполненные через `storage.db`.

    Перехватываются `db.query`/`db.query_one` — именно через них читают и
    `check_limits`, и ленивое восстановление rollup.
    """
    statements: list[str] = []
    real_query = db.query
    real_query_one = db.query_one

    def query(sql: str, params: tuple = ()):
        statements.append(sql)
        return real_query(sql, params)

    def query_one(sql: str, params: tuple = ()):
        statements.append(sql)
        return real_query_one(sql, params)

    with patch.object(db, "query", new=query), patch.object(
        db, "query_one", new=query_one
    ):
        yield statements


def sum_statements(statements: list[str]) -> list[str]:
    """SQL с `SUM(units)` — запросы по истории вместо rollup-строки."""
    return [sql for sql in statements if "SUM(units)" in sql]


class RecordUsageTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_record_usage_writes_event_and_rollup_once(self):
        record_usage(OWNER, ACTION, "read", "ok", units=2, cost_rub=1.5)

        events = db.query("SELECT * FROM usage_events WHERE owner=?", (OWNER,))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["units"], 2)

        rows = db.query("SELECT * FROM usage_rollups WHERE owner=?", (OWNER,))
        by_window = {row["window"]: row for row in rows}
        # Без подписки месячного окна нет: только daily и weekly.
        self.assertEqual(set(by_window), {"daily", "weekly"})
        for window, row in by_window.items():
            self.assertEqual(row["units"], 2, window)
            self.assertEqual(row["calls"], 1, window)
            self.assertAlmostEqual(row["cost_rub"], 1.5, places=6)

    def test_handlers_delegates_to_billing_record_usage(self):
        # Позиционная сигнатура mcp.handlers: (owner, action_id, source, units,
        # cost_rub, outcome, request_id).
        handler_record_usage("delegate.owner", ACTION, "direct", 3, 0.25, "ok")

        events = db.query(
            "SELECT * FROM usage_events WHERE owner=?", ("delegate.owner",)
        )
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["units"], 3)
        self.assertEqual(events[0]["source"], "direct")

        row = daily_row("delegate.owner")
        self.assertIsNotNone(row)
        self.assertEqual(row["units"], 3)
        self.assertEqual(row["calls"], 1)

    def test_repeated_calls_accumulate_units_and_cost(self):
        for _ in range(3):
            record_usage(OWNER, ACTION, "read", "ok", units=2, cost_rub=0.5)

        row = daily_row(OWNER)
        self.assertEqual(row["units"], 6)
        self.assertEqual(row["calls"], 3)
        self.assertAlmostEqual(row["cost_rub"], 1.5, places=6)

    def test_zero_unit_event_is_recorded_without_using_units(self):
        # status/reconcile: событие пишется, но units не расходуются.
        record_usage(OWNER, ACTION, "read", "ok", units=2)
        record_usage(OWNER, ACTION, "status", "ok", units=0)

        events = db.query("SELECT * FROM usage_events WHERE owner=?", (OWNER,))
        self.assertEqual(len(events), 2)

        row = daily_row(OWNER)
        self.assertEqual(row["units"], 2)
        self.assertEqual(row["calls"], 2)

        result = check_limits(OWNER, ACTION)
        self.assertEqual(result["used"], 2)


class CheckLimitsRollupTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_check_limits_reads_rollup_without_sum_query(self):
        record_usage(OWNER, ACTION, "read", "ok", units=3)

        with sql_spy() as statements:
            result = check_limits(OWNER, ACTION)

        self.assertTrue(result["allowed"])
        self.assertEqual(result["used"], 3)
        self.assertEqual(sum_statements(statements), [])

    def test_fallback_backfills_rollup_once_from_history(self):
        start = window_start("daily", NOW)
        insert_usage(OWNER, 2, start + timedelta(hours=1))
        insert_usage(OWNER, 3, start + timedelta(hours=2))

        with sql_spy() as statements:
            first = check_limits(OWNER, ACTION, now=NOW)
        self.assertEqual(first["used"], 5)
        self.assertTrue(sum_statements(statements))
        self.assertEqual(daily_row(OWNER)["units"], 5)
        self.assertEqual(daily_row(OWNER)["bucket"], start.date().isoformat())

        with sql_spy() as statements:
            second = check_limits(OWNER, ACTION, now=NOW)
        self.assertEqual(second["used"], 5)
        self.assertEqual(sum_statements(statements), [])

    def test_event_exactly_at_window_start_is_counted(self):
        insert_usage(OWNER, 1, window_start("daily", NOW))

        result = check_limits(OWNER, ACTION, now=NOW)
        self.assertEqual(result["used"], 1)

    def test_event_one_second_before_window_start_is_excluded(self):
        insert_usage(OWNER, 1, window_start("daily", NOW) - timedelta(seconds=1))

        result = check_limits(OWNER, ACTION, now=NOW)
        self.assertEqual(result["used"], 0)


class RollupBucketsTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_free_plan_has_daily_and_weekly_only(self):
        owner = "free.buckets"
        record_usage(owner, ACTION, "read", "ok", units=1)
        billing_service.current_subscription(owner)

        buckets = rollup_buckets(owner, NOW)
        self.assertEqual(set(buckets), {"daily", "weekly"})
        self.assertEqual(buckets["daily"], window_start("daily", NOW).date().isoformat())
        self.assertEqual(
            buckets["weekly"], window_start("weekly", NOW).date().isoformat()
        )

        check_limits(owner, ACTION, now=NOW)
        monthly = db.query(
            "SELECT * FROM usage_rollups WHERE owner=? AND window='monthly'", (owner,)
        )
        self.assertEqual(monthly, [])

    def test_paid_monthly_bucket_is_subscription_period_start(self):
        owner = "paid.buckets"
        subscribed = subscribe(owner, "start", now=NOW)
        record_usage(owner, ACTION, "read", "ok", units=2)

        self.assertEqual(subscribed["plan_code"], "start")
        buckets = rollup_buckets(owner, NOW)
        self.assertIn("monthly", buckets)
        self.assertEqual(buckets["monthly"], subscribed["period_start"])

        row = db.query_one(
            "SELECT * FROM usage_rollups WHERE owner=? AND window='monthly'", (owner,)
        )
        self.assertIsNotNone(row)
        self.assertEqual(row["bucket"], buckets["monthly"])
        self.assertEqual(row["units"], 2)


class ConcurrentRollupTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_concurrent_record_usage_does_not_lose_units(self):
        threads = 8
        per_thread = 10
        barrier = threading.Barrier(threads)
        errors: list[BaseException] = []

        def worker() -> None:
            try:
                barrier.wait(timeout=10)
                for _ in range(per_thread):
                    record_usage(OWNER, ACTION, "read", "ok", units=1)
            except BaseException as exc:  # pragma: no cover - диагностика
                errors.append(exc)

        workers = [threading.Thread(target=worker) for _ in range(threads)]
        for thread in workers:
            thread.start()
        for thread in workers:
            thread.join(timeout=30)

        self.assertEqual(errors, [])
        self.assertTrue(all(not thread.is_alive() for thread in workers))

        total = threads * per_thread
        events = db.query_one(
            "SELECT COUNT(*) AS n FROM usage_events WHERE owner=?", (OWNER,)
        )
        self.assertEqual(events["n"], total)

        # Разбиение по бакетам (например, переход через полночь MSK) не должно
        # терять units: сумма по дневным и недельным строкам равна числу событий.
        for window in ("daily", "weekly"):
            row = db.query_one(
                "SELECT COALESCE(SUM(units), 0) AS units,"
                " COALESCE(SUM(calls), 0) AS calls FROM usage_rollups"
                " WHERE owner=? AND window=?",
                (OWNER, window),
            )
            self.assertEqual(row["units"], total, window)
            self.assertEqual(row["calls"], total, window)


if __name__ == "__main__":
    unittest.main()
