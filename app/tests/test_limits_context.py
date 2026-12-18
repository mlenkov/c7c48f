"""Task C2: переиспользование контекста лимитов вместо повторных SELECT'ов.

`check_limits` заполняет out-параметр `context` уже прочитанными подпиской,
bucket'ами и rollup-агрегатами; `record_usage`/`build_usage_write` не читают
их повторно. Legacy daily/weekly квоты `check_quota` читают calls/units/
cost_rub из `usage_rollups`, а при отсутствии строки падают обратно на
COUNT/SUM по `usage_events`.

Каждый тест работает на временной SQLite-базе.
"""

from __future__ import annotations

import os
import random
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from billing import service as billing_service
from billing.service import check_limits, record_usage, subscribe
from mais_mcp import handlers as handlers_module
from mais_mcp.errors import ToolError
from mais_mcp.handlers import _check_billing_limits, _quota_windows, check_quota
from storage import db
from tests.db_isolation import TemporaryDatabaseTest

NOW = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
MSK = timezone(timedelta(hours=3))
ACTION = "direct.campaigns.list"
ENV_KEYS = (
    "MAIS_MCP_BILLING_ENABLED",
    "MAIS_MCP_DAILY_REQUESTS",
    "MAIS_MCP_WEEKLY_REQUESTS",
    "MAIS_MCP_MONTHLY_REQUESTS",
    "MAIS_MCP_DAILY_UNITS_WORDSTAT",
    "MAIS_MCP_DAILY_COST_RUB",
)


def iso(value: datetime) -> str:
    """ISO 8601 UTC с секундами и суффиксом `Z`, как в схеме."""
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


def insert_event(
    owner: str, at: datetime, units: int, cost_rub: float = 0.0,
    source: str = "direct",
) -> None:
    """Событие с точным временем: окна проверяются без ожидания."""
    db.execute(
        "INSERT INTO usage_events(owner,at,action_id,source,units,cost_rub,outcome,"
        "request_id) VALUES(?,?,?,?,?,?,'ok',NULL)",
        (owner, iso(at), ACTION, source, units, cost_rub),
    )


def insert_rollup(
    owner: str, window: str, bucket: str, calls: int, units: int, cost_rub: float
) -> None:
    """Rollup-строка с заданными агрегатами (ручная фикстура)."""
    db.execute(
        "INSERT INTO usage_rollups(owner,window,bucket,units,calls,cost_rub)"
        " VALUES(?,?,?,?,?,?)",
        (owner, window, bucket, units, calls, cost_rub),
    )


@contextmanager
def sql_spy():
    """Записать все SQL-запросы, выполненные через `storage.db`.

    Патчится только `db.query`: реальный `db.query_one` сам вызывает модульный
    `query`, поэтому каждый SELECT учитывается ровно один раз.
    """
    statements: list[str] = []
    real_query = db.query

    def query(sql: str, params: tuple = ()):
        statements.append(sql)
        return real_query(sql, params)

    with patch.object(db, "query", new=query):
        yield statements


class _FixedDateTime(datetime):
    """Часы, зафиксированные на `NOW`: окна и retry_after детерминированы."""

    @classmethod
    def now(cls, tz=None):
        if tz is None:
            return NOW.replace(tzinfo=None)
        return NOW.astimezone(tz)


class _LimitsContextTest(TemporaryDatabaseTest, unittest.TestCase):
    """Изоляция env: локальный `.env` не должен менять лимиты и гейт."""

    def setUp(self):
        self._old_env = {key: os.environ.get(key) for key in ENV_KEYS}
        os.environ.update(
            {
                "MAIS_MCP_BILLING_ENABLED": "false",
                "MAIS_MCP_DAILY_REQUESTS": "1000",
                "MAIS_MCP_WEEKLY_REQUESTS": "5000",
                "MAIS_MCP_MONTHLY_REQUESTS": "15000",
                "MAIS_MCP_DAILY_UNITS_WORDSTAT": "20",
                "MAIS_MCP_DAILY_COST_RUB": "0",
            }
        )
        super().setUp()

    def tearDown(self):
        try:
            super().tearDown()
        finally:
            for key, value in self._old_env.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


class ContextEquivalenceTest(_LimitsContextTest):
    def test_random_events_same_result_with_and_without_context(self):
        for seed in range(6):
            with self.subTest(seed=seed):
                rng = random.Random(seed)
                events: list[tuple[datetime, int, str]] = []
                for _ in range(30):
                    at = NOW - timedelta(
                        days=rng.randint(0, 40),
                        hours=rng.randint(0, 23),
                        minutes=rng.randint(0, 59),
                    )
                    source = rng.choice(("direct", "wordstat"))
                    events.append((at, rng.randint(0, 9), source))
                if seed % 2 == 0:
                    # Серия за сегодня: суммарно превышает дневной лимит Free.
                    for _ in range(20):
                        events.append(
                            (NOW - timedelta(minutes=rng.randint(1, 600)),
                             rng.randint(1, 8), "direct")
                        )

                plain = f"ctx.plain.{seed}"
                reused = f"ctx.reused.{seed}"
                # Платный тариф даёт daily/weekly/monthly окна и их лимиты.
                subscribe(plain, "start", now=NOW)
                subscribe(reused, "start", now=NOW)
                for at, units, source in events:
                    insert_event(plain, at, units, source=source)
                    insert_event(reused, at, units, source=source)

                expected = check_limits(plain, ACTION, "read", now=NOW)
                context: dict = {}
                actual = check_limits(reused, ACTION, "read", now=NOW, context=context)

                self.assertEqual(expected, actual)
                self.assertEqual(context["plan_code"], "start")
                self.assertIn("daily", context["buckets"])
                self.assertIn("prepared", context)

    def test_plan_required_result_is_identical(self):
        # write-действие недоступно Free: ветка до окон лимитов тоже не
        # должна зависеть от наличия контекста.
        action = "direct.campaigns.budget.set"
        expected = check_limits("plan.plain", action, "prepare", now=NOW)
        context: dict = {}
        actual = check_limits(
            "plan.reused", action, "prepare", now=NOW, context=context
        )
        self.assertEqual(expected, actual)
        self.assertEqual(actual["reason"], "plan_required")


class RecordUsageContextTest(_LimitsContextTest):
    def test_record_usage_with_context_runs_fewer_selects(self):
        # Часы фиксированы: окна check_limits и записи гарантированно совпадают.
        with patch.object(billing_service, "datetime", _FixedDateTime):
            context: dict = {}
            check_limits("select.with", ACTION, "read", context=context)

            with sql_spy() as with_context:
                record_usage(
                    "select.with", ACTION, "read", "ok", units=1, context=context
                )

            with sql_spy() as without_context:
                record_usage("select.without", ACTION, "read", "ok", units=1)

        self.assertEqual(with_context, [])
        self.assertGreaterEqual(len(without_context) - len(with_context), 3)

        # Запись остаётся корректной: событие и оба окна Free.
        for owner in ("select.with", "select.without"):
            event = db.query_one(
                "SELECT units FROM usage_events WHERE owner=?", (owner,)
            )
            self.assertEqual(event["units"], 1)
            rows = db.query(
                "SELECT window, units, calls FROM usage_rollups WHERE owner=?",
                (owner,),
            )
            by_window = {row["window"]: row for row in rows}
            self.assertEqual(set(by_window), {"daily", "weekly"})
            for row in by_window.values():
                self.assertEqual(row["units"], 1)
                self.assertEqual(row["calls"], 1)


class ExecuteActionContextTest(_LimitsContextTest):
    def test_execute_action_reuses_context_for_usage_write(self):
        from auth.store import STORE
        from mais_mcp import protocol

        os.environ.update(
            {
                "MAIS_MCP_BILLING_ENABLED": "true",
                "MAIS_MCP_OWNER": "execute.ctx",
                "MAIS_MCP_PROVIDER_BACKEND": "fixture",
                "MAIS_MCP_LIVE_SOURCES": "",
            }
        )
        STORE._knowledge.clear()
        action = "wordstat.regions.tree.get"
        request = {
            "action_id": action,
            "connection_id": None,
            "mode": "read",
            "input": {},
        }
        with patch.object(billing_service, "datetime", _FixedDateTime):
            with patch(
                "mais_mcp.handlers.call_provider",
                return_value={"status": "running", "evidence": {"source": "test"}},
            ):
                protocol.dispatch(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {
                            "name": "get_action_knowledge",
                            "arguments": {"action_id": action},
                        },
                    }
                )
                # Если контекст не дошёл до записи, запись перечитает
                # подписку/rollup через `_prepared_rollups` — тест упадёт.
                with patch.object(
                    billing_service,
                    "_prepared_rollups",
                    side_effect=AssertionError("context was not reused"),
                ):
                    response = protocol.dispatch(
                        {
                            "jsonrpc": "2.0",
                            "id": 2,
                            "method": "tools/call",
                            "params": {
                                "name": "execute_action",
                                "arguments": request,
                            },
                        }
                    )
        STORE._knowledge.clear()
        self.assertNotIn("error", response["result"]["structuredContent"])
        event = db.query_one(
            "SELECT units, outcome FROM usage_events WHERE owner=?",
            ("execute.ctx",),
        )
        self.assertIsNotNone(event)
        self.assertEqual(event["units"], 1)
        self.assertEqual(event["outcome"], "ok")


class LegacyRollupQuotaTest(_LimitsContextTest):
    """Legacy daily/weekly квоты читают rollup; месячная — события."""

    OWNER = "legacy.rollup.owner"

    def _seed(self) -> dict[str, object]:
        """События «сегодня», «ранее на неделе» и «на прошлой неделе»."""
        windows = _quota_windows(NOW.astimezone(MSK))
        day_start = windows["daily"][0]
        week_start = windows["weekly"][0]
        events = [
            (day_start + timedelta(hours=2), 3, 1.0),
            (day_start + timedelta(hours=5), 2, 0.5),
            (day_start + timedelta(hours=9), 1, 0.25),
            (week_start + timedelta(days=2, hours=12), 4, 2.0),
            (week_start + timedelta(days=1, hours=12), 2, 1.0),
            (week_start - timedelta(days=2, hours=12), 5, 5.0),
        ]
        for at, units, cost in events:
            insert_event(self.OWNER, at, units, cost)
        # Ожидание — из событий: rollup ниже строится из тех же агрегатов,
        # поэтому тест сверяет чтение rollup с COUNT/SUM по истории.
        expected = {}
        for window in ("daily", "weekly"):
            start = windows[window][0]
            row = db.query_one(
                "SELECT COUNT(*) AS calls, COALESCE(SUM(units), 0) AS units,"
                " COALESCE(SUM(cost_rub), 0) AS cost FROM usage_events"
                " WHERE owner=? AND at>=?",
                (self.OWNER, iso(start)),
            )
            expected[window] = (
                int(row["calls"]), int(row["units"]), float(row["cost"])
            )
            insert_rollup(
                self.OWNER,
                window,
                start.date().isoformat(),
                expected[window][0],
                expected[window][1],
                expected[window][2],
            )
        return {
            "windows": windows,
            "expected": expected,
        }

    def test_daily_weekly_numbers_match_event_aggregates(self):
        seeded = self._seed()
        windows = seeded["windows"]
        expected = seeded["expected"]

        with patch.object(handlers_module, "datetime", _FixedDateTime):
            os.environ["MAIS_MCP_DAILY_REQUESTS"] = "3"
            with sql_spy() as statements:
                with self.assertRaises(ToolError) as ctx:
                    check_quota(self.OWNER, "direct")
            daily_calls, _units, _cost = expected["daily"]
            self.assertEqual(ctx.exception.details["window"], "daily")
            self.assertEqual(ctx.exception.details["used"], daily_calls)
            self.assertEqual(
                [sql for sql in statements if "COUNT(*)" in sql], []
            )

            os.environ["MAIS_MCP_DAILY_REQUESTS"] = "1000"
            os.environ["MAIS_MCP_WEEKLY_REQUESTS"] = "5"
            with sql_spy() as statements:
                with self.assertRaises(ToolError) as ctx:
                    check_quota(self.OWNER, "direct")
            weekly_calls, _units, _cost = expected["weekly"]
            self.assertEqual(ctx.exception.details["window"], "weekly")
            self.assertEqual(ctx.exception.details["used"], weekly_calls)
            self.assertEqual(
                [sql for sql in statements if "COUNT(*)" in sql], []
            )

            # Месячное окно legacy не берётся из rollup: bucket мог быть
            # привязан к периоду подписки, поэтому это COUNT по событиям.
            os.environ["MAIS_MCP_WEEKLY_REQUESTS"] = "5000"
            os.environ["MAIS_MCP_MONTHLY_REQUESTS"] = "5"
            with sql_spy() as statements:
                with self.assertRaises(ToolError) as ctx:
                    check_quota(self.OWNER, "direct")
            self.assertEqual(ctx.exception.details["window"], "monthly")
            # В календарный месяц попали 5 событий (кроме прошлой недели).
            self.assertEqual(ctx.exception.details["used"], 5)
            self.assertTrue(any("COUNT(*)" in sql for sql in statements))

            # Дневной бюджет стоимости тоже читается из rollup.
            os.environ["MAIS_MCP_MONTHLY_REQUESTS"] = "15000"
            os.environ["MAIS_MCP_DAILY_COST_RUB"] = "1.75"
            with sql_spy() as statements:
                with self.assertRaises(ToolError) as ctx:
                    check_quota(self.OWNER, "direct", cost_rub=0.01)
            self.assertEqual(ctx.exception.details["window"], "daily")
            self.assertAlmostEqual(ctx.exception.details["used"], 1.75)
            self.assertTrue(ctx.exception.details["reset_at"].endswith("Z"))
            self.assertEqual(
                [sql for sql in statements if "SUM(cost_rub)" in sql], []
            )

    def test_missing_rollup_falls_back_to_events(self):
        self._seed()
        db.execute("DELETE FROM usage_rollups WHERE owner=?", (self.OWNER,))
        windows = _quota_windows(NOW.astimezone(MSK))

        with patch.object(handlers_module, "datetime", _FixedDateTime):
            os.environ["MAIS_MCP_DAILY_REQUESTS"] = "3"
            with sql_spy() as statements:
                with self.assertRaises(ToolError) as ctx:
                    check_quota(self.OWNER, "direct")
            expected = db.query_one(
                "SELECT COUNT(*) AS n FROM usage_events WHERE owner=? AND at>=?",
                (self.OWNER, iso(windows["daily"][0])),
            )["n"]
            self.assertEqual(ctx.exception.details["used"], expected)
            self.assertTrue(any("COUNT(*)" in sql for sql in statements))

            os.environ["MAIS_MCP_DAILY_REQUESTS"] = "1000"
            os.environ["MAIS_MCP_WEEKLY_REQUESTS"] = "5"
            with self.assertRaises(ToolError) as ctx:
                check_quota(self.OWNER, "direct")
            expected_week = db.query_one(
                "SELECT COUNT(*) AS n FROM usage_events WHERE owner=? AND at>=?",
                (self.OWNER, iso(windows["weekly"][0])),
            )["n"]
            self.assertEqual(ctx.exception.details["window"], "weekly")
            self.assertEqual(ctx.exception.details["used"], expected_week)

            # Стоимость без rollup — прежний SUM по событиям.
            os.environ["MAIS_MCP_WEEKLY_REQUESTS"] = "5000"
            os.environ["MAIS_MCP_DAILY_COST_RUB"] = "1.75"
            with self.assertRaises(ToolError) as ctx:
                check_quota(self.OWNER, "direct", cost_rub=0.01)
            expected_cost = db.query_one(
                "SELECT COALESCE(SUM(cost_rub), 0) AS n FROM usage_events"
                " WHERE owner=? AND at>=?",
                (self.OWNER, iso(windows["daily"][0])),
            )["n"]
            self.assertAlmostEqual(ctx.exception.details["used"], expected_cost)

    def test_quota_exceeded_fields_identical_with_and_without_rollup(self):
        self._seed()
        with patch.object(handlers_module, "datetime", _FixedDateTime):
            os.environ["MAIS_MCP_DAILY_REQUESTS"] = "3"
            with self.assertRaises(ToolError) as ctx:
                check_quota(self.OWNER, "direct")
            with_rollup = (
                ctx.exception.code,
                ctx.exception.message,
                dict(ctx.exception.details),
            )

            db.execute("DELETE FROM usage_rollups WHERE owner=?", (self.OWNER,))
            with self.assertRaises(ToolError) as ctx:
                check_quota(self.OWNER, "direct")
            without_rollup = (
                ctx.exception.code,
                ctx.exception.message,
                dict(ctx.exception.details),
            )

        self.assertEqual(with_rollup, without_rollup)


class BillingQuotaErrorContextTest(_LimitsContextTest):
    def test_quota_exceeded_fields_identical_with_and_without_context(self):
        now = NOW
        windows = _quota_windows(now.astimezone(MSK))
        insert_event("billing.ctx", windows["daily"][0] + timedelta(hours=1), 20)

        with patch.object(billing_service, "datetime", _FixedDateTime):
            with self.assertRaises(ToolError) as ctx:
                _check_billing_limits("billing.ctx", ACTION, "read")
            plain = (
                ctx.exception.code,
                ctx.exception.message,
                dict(ctx.exception.details),
            )

            context: dict = {}
            with self.assertRaises(ToolError) as ctx:
                _check_billing_limits("billing.ctx", ACTION, "read", context=context)
            reused = (
                ctx.exception.code,
                ctx.exception.message,
                dict(ctx.exception.details),
            )

        self.assertEqual(plain, reused)
        self.assertEqual(reused[0], "quota_exceeded")
        self.assertEqual(reused[2]["window"], "daily")
        self.assertEqual(reused[2]["used"], 20)
        self.assertEqual(reused[2]["limit"], 20)


if __name__ == "__main__":
    unittest.main()
