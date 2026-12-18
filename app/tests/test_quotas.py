"""Task 12 gate: daily/weekly/monthly quotas and usage metering."""

from __future__ import annotations

import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from auth.store import STORE
from mais_mcp import protocol
from mais_mcp.errors import ToolError
from mais_mcp.handlers import check_quota, record_usage
from storage import db

ACTION_READ = "wordstat.regions.tree.get"
# Аккаунтному действию нужен connection_id владельца (граница аккаунта).
ACTION_WRITE = "direct.campaigns.budget.set"
CONNECTION_ID = "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071"
ACTION_DYNAMICS = "wordstat.dynamics.get"
DYNAMICS_INPUT = {"phrase": "купить", "period": "monthly", "from_date": "2026-11-01"}


class _QuotaDbTest(unittest.TestCase):
    """Каждый тест получает отдельную SQLite-базу: события не протекают."""

    ENV_KEYS = (
        "MAIS_MCP_DB_PATH",
        "MAIS_MCP_SKIP_LEGACY",
        "MAIS_MCP_OWNER",
        "MAIS_MCP_PROVIDER_BACKEND",
        "MAIS_MCP_LIVE_SOURCES",
        "MAIS_MCP_WRITE_ENABLED",
        "MAIS_MCP_DAILY_REQUESTS",
        "MAIS_MCP_WEEKLY_REQUESTS",
        "MAIS_MCP_MONTHLY_REQUESTS",
        "MAIS_MCP_DAILY_UNITS_WORDSTAT",
        "MAIS_MCP_DAILY_COST_RUB",
    )

    def setUp(self):
        self.old_env = {key: os.environ.get(key) for key in self.ENV_KEYS}
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["MAIS_MCP_DB_PATH"] = str(Path(self.tmp.name) / "quota.sqlite3")
        os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
        os.environ["MAIS_MCP_OWNER"] = "quota.owner"
        os.environ["MAIS_MCP_PROVIDER_BACKEND"] = "fixture"
        os.environ["MAIS_MCP_LIVE_SOURCES"] = ""
        os.environ["MAIS_MCP_WRITE_ENABLED"] = "false"
        # Явные значения, чтобы локальный .env не менял результат.
        os.environ["MAIS_MCP_DAILY_REQUESTS"] = "1000"
        os.environ["MAIS_MCP_WEEKLY_REQUESTS"] = "5000"
        os.environ["MAIS_MCP_MONTHLY_REQUESTS"] = "15000"
        os.environ["MAIS_MCP_DAILY_UNITS_WORDSTAT"] = "20"
        os.environ["MAIS_MCP_DAILY_COST_RUB"] = "0"
        STORE._knowledge.clear()

    def tearDown(self):
        for key, value in self.old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    def add_direct_connection(self) -> None:
        """Подключение Direct, принадлежащее quota.owner (legacy выключен)."""
        db.execute(
            "INSERT INTO connections(connection_id,source,owner,label,account_ref,site_id,"
            "token_ref,full_access) VALUES(?,?,?,?,?,?,?,0)",
            (CONNECTION_ID, "direct", "quota.owner", "Direct test", "login", None,
             "yandex-direct-token"),
        )

    @staticmethod
    def call(name: str, arguments: dict) -> dict:
        response = protocol.dispatch(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        return response["result"]["structuredContent"]

    @staticmethod
    def usage_count() -> int:
        return db.query_one("SELECT COUNT(*) AS n FROM usage_events")["n"]

    @staticmethod
    def usage_rows() -> list:
        return db.query("SELECT * FROM usage_events ORDER BY id")


class QuotaWindowTest(_QuotaDbTest):
    def test_daily_limit_blocks_second_request(self):
        os.environ["MAIS_MCP_DAILY_REQUESTS"] = "1"
        record_usage("quota.owner", "direct.campaigns.list", "direct", 1, 0.0, "ok")

        with self.assertRaises(ToolError) as ctx:
            check_quota("quota.owner", "direct")

        error = ctx.exception
        self.assertEqual(error.code, "quota_exceeded")
        self.assertEqual(error.details["window"], "daily")
        self.assertEqual(error.details["limit"], 1)
        self.assertEqual(error.details["used"], 1)
        self.assertGreater(error.details["retry_after"], 0)

    def test_weekly_limit(self):
        os.environ["MAIS_MCP_DAILY_REQUESTS"] = "100"
        os.environ["MAIS_MCP_WEEKLY_REQUESTS"] = "1"
        record_usage("quota.owner", "direct.campaigns.list", "direct", 1, 0.0, "ok")

        with self.assertRaises(ToolError) as ctx:
            check_quota("quota.owner", "direct")

        self.assertEqual(ctx.exception.details["window"], "weekly")
        self.assertEqual(ctx.exception.details["limit"], 1)
        self.assertEqual(ctx.exception.details["used"], 1)
        self.assertGreater(ctx.exception.details["retry_after"], 0)

    def test_monthly_limit(self):
        os.environ["MAIS_MCP_DAILY_REQUESTS"] = "100"
        os.environ["MAIS_MCP_WEEKLY_REQUESTS"] = "100"
        os.environ["MAIS_MCP_MONTHLY_REQUESTS"] = "1"
        record_usage("quota.owner", "direct.campaigns.list", "direct", 1, 0.0, "ok")

        with self.assertRaises(ToolError) as ctx:
            check_quota("quota.owner", "direct")

        self.assertEqual(ctx.exception.details["window"], "monthly")
        self.assertEqual(ctx.exception.details["limit"], 1)
        self.assertGreater(ctx.exception.details["retry_after"], 0)

    def test_wordstat_daily_units_are_source_scoped(self):
        os.environ["MAIS_MCP_DAILY_UNITS_WORDSTAT"] = "2"
        record_usage("quota.owner", ACTION_READ, "wordstat", 2, 0.0, "ok")

        with self.assertRaises(ToolError) as ctx:
            check_quota("quota.owner", "wordstat", units=1)

        self.assertEqual(ctx.exception.details["window"], "daily")
        self.assertEqual(ctx.exception.details["limit"], 2)
        self.assertEqual(ctx.exception.details["used"], 2)
        # Другие источники не тратят Wordstat units.
        check_quota("quota.owner", "direct")

    def test_daily_cost_budget(self):
        os.environ["MAIS_MCP_DAILY_COST_RUB"] = "10"
        record_usage("quota.owner", ACTION_READ, "wordstat", 1, 10.0, "ok")

        with self.assertRaises(ToolError) as ctx:
            check_quota("quota.owner", "wordstat", cost_rub=1.0)

        details = ctx.exception.details
        self.assertEqual(details["window"], "daily")
        self.assertEqual(details["limit"], 10)
        self.assertEqual(details["used"], 10)
        self.assertTrue(details["reset_at"].endswith("Z"))

    def test_zero_cost_limit_disables_budget(self):
        # 0 — бюджет не задан: нулевые и прочие вызовы не блокируются.
        os.environ["MAIS_MCP_DAILY_COST_RUB"] = "0"
        record_usage("quota.owner", ACTION_READ, "wordstat", 1, 50.0, "ok")

        check_quota("quota.owner", "wordstat", cost_rub=0.0)
        check_quota("quota.owner", "wordstat", cost_rub=99.0)


class UsageEventTest(_QuotaDbTest):
    def test_usage_events_schema_has_no_input_or_secret_columns(self):
        columns = {row["name"] for row in db.query("PRAGMA table_info(usage_events)")}
        self.assertEqual(
            columns,
            {
                "id",
                "owner",
                "at",
                "action_id",
                "source",
                "units",
                "cost_rub",
                "outcome",
                "request_id",
            },
        )

    def test_read_records_usage(self):
        self.call("get_action_knowledge", {"action_id": ACTION_READ})
        result = self.call(
            "execute_action",
            {
                "action_id": ACTION_READ,
                "connection_id": None,
                "mode": "read",
                "input": {},
            },
        )
        self.assertNotIn("error", result)
        rows = self.usage_rows()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["owner"], "quota.owner")
        self.assertEqual(row["action_id"], ACTION_READ)
        self.assertEqual(row["source"], "wordstat")
        self.assertEqual(row["units"], 1)
        self.assertEqual(row["cost_rub"], 0.0)
        self.assertEqual(row["outcome"], "ok")

    def test_wordstat_expected_cost_blocks_before_provider(self):
        os.environ["MAIS_MCP_DAILY_COST_RUB"] = "0.01"
        self.call("get_action_knowledge", {"action_id": ACTION_DYNAMICS})
        blocked = self.call(
            "execute_action",
            {
                "action_id": ACTION_DYNAMICS,
                "connection_id": None,
                "mode": "read",
                "input": DYNAMICS_INPUT,
            },
        )
        self.assertEqual(blocked["error"]["code"], "quota_exceeded")
        details = blocked["error"]["details"]
        self.assertEqual(details["window"], "daily")
        self.assertEqual(details["limit"], 0.01)
        self.assertEqual(details["used"], 0)
        self.assertTrue(details["reset_at"].endswith("Z"))
        self.assertEqual(self.usage_count(), 0)

    @patch(
        "mais_mcp.handlers.call_provider",
        return_value={"usage": {"cost_rub": 0.02}, "evidence": {"source": "test"}},
    )
    def test_wordstat_actual_cost_is_recorded(self, _call):
        self.call("get_action_knowledge", {"action_id": ACTION_DYNAMICS})
        result = self.call(
            "execute_action",
            {
                "action_id": ACTION_DYNAMICS,
                "connection_id": None,
                "mode": "read",
                "input": DYNAMICS_INPUT,
            },
        )
        self.assertNotIn("error", result)
        rows = self.usage_rows()
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(rows[0]["cost_rub"], 0.02)

    def test_wordstat_expected_cost_is_recorded_without_provider_usage(self):
        self.call("get_action_knowledge", {"action_id": ACTION_DYNAMICS})
        result = self.call(
            "execute_action",
            {
                "action_id": ACTION_DYNAMICS,
                "connection_id": None,
                "mode": "read",
                "input": DYNAMICS_INPUT,
            },
        )
        self.assertNotIn("error", result)
        rows = self.usage_rows()
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(rows[0]["cost_rub"], 0.02)

    def test_source_is_prefix_before_dot(self):
        record_usage("quota.owner", "wordstat.regions.tree.get", "wordstat.regions", 1, 0.0, "ok")
        row = self.usage_rows()[0]
        self.assertEqual(row["source"], "wordstat")

    @patch("mais_mcp.handlers.call_provider", side_effect=ToolError("provider_unavailable", "boom"))
    def test_provider_failure_is_recorded(self, _call):
        self.call("get_action_knowledge", {"action_id": ACTION_READ})
        result = self.call(
            "execute_action",
            {
                "action_id": ACTION_READ,
                "connection_id": None,
                "mode": "read",
                "input": {},
            },
        )
        self.assertEqual(result["error"]["code"], "provider_unavailable")
        rows = self.usage_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["outcome"], "provider_unavailable")
        self.assertEqual(rows[0]["units"], 1)

    def test_prepare_and_execute_consume_quota(self):
        os.environ["MAIS_MCP_DAILY_REQUESTS"] = "2"
        os.environ["MAIS_MCP_WRITE_ENABLED"] = "true"
        self.add_direct_connection()
        self.call("get_action_knowledge", {"action_id": ACTION_WRITE})
        prepared = self.call(
            "execute_action",
            {
                "action_id": ACTION_WRITE,
                "connection_id": CONNECTION_ID,
                "mode": "prepare",
                "input": {"campaign_id": 1001, "daily_limit": 6000},
                "idempotency_key": str(uuid.uuid4()),
            },
        )
        self.assertNotIn("error", prepared)
        executed = self.call(
            "execute_action",
            {
                "action_id": ACTION_WRITE,
                "connection_id": CONNECTION_ID,
                "mode": "execute",
                "intent_id": prepared["result"]["intent_id"],
                "confirmation": {
                    "mode": "agent_chat_confirmed",
                    "confirmed": True,
                    "summary_hash": prepared["result"]["summary_hash"],
                },
            },
        )
        self.assertNotIn("error", executed)
        self.assertEqual(self.usage_count(), 2)

        # Третья платная операция упирается в дневной лимит.
        self.call("get_action_knowledge", {"action_id": ACTION_READ})
        blocked = self.call(
            "execute_action",
            {
                "action_id": ACTION_READ,
                "connection_id": None,
                "mode": "read",
                "input": {},
            },
        )
        self.assertEqual(blocked["error"]["code"], "quota_exceeded")
        self.assertEqual(blocked["error"]["details"]["window"], "daily")
        self.assertEqual(self.usage_count(), 2)

    def test_status_and_reconcile_are_free(self):
        from reports.intents import STORE as INTENTS

        self.add_direct_connection()
        self.call("get_action_knowledge", {"action_id": ACTION_WRITE})
        intent, _created = INTENTS.prepare(
            "quota.owner",
            ACTION_WRITE,
            CONNECTION_ID,
            {"campaign_id": 1001, "daily_limit": 6000},
            str(uuid.uuid4()),
        )
        # Ноль доступных запросов: status/reconcile всё равно должны работать.
        os.environ["MAIS_MCP_DAILY_REQUESTS"] = "0"
        before = self.usage_count()

        status = self.call(
            "execute_action",
            {
                "action_id": ACTION_WRITE,
                "connection_id": CONNECTION_ID,
                "mode": "status",
                "intent_id": intent["intent_id"],
            },
        )
        reconciled = self.call(
            "execute_action",
            {
                "action_id": ACTION_WRITE,
                "connection_id": CONNECTION_ID,
                "mode": "reconcile",
                "intent_id": intent["intent_id"],
            },
        )
        self.assertNotIn("error", status)
        self.assertNotIn("error", reconciled)
        self.assertEqual(status["result"]["status"], "prepared")
        self.assertTrue(reconciled["result"]["read_only"])
        self.assertEqual(self.usage_count(), before)


if __name__ == "__main__":
    unittest.main()
