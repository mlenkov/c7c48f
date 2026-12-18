"""Task 4 gate: лимиты тарифа и запись usage в MCP.

`check_limits` — чистая проверка поверх `usage_events` и подписки;
`record_usage` пишет событие с units из `units_for`. Интеграция с
`execute_action` включается только при `MAIS_MCP_BILLING_ENABLED=true`,
поэтому выключенный флаг сохраняет прежнее поведение.

Каждый тест работает на временной SQLite-базе.
"""

from __future__ import annotations

import os
import threading
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from auth import api_tokens
from auth.store import STORE
from billing.limits import window_start
from billing.service import (
    check_limits,
    extra_usage_allowed,
    plan_feature,
    record_usage,
    subscribe,
)
from mais_mcp import protocol
from mais_mcp.errors import ToolError, plan_required, quota_exceeded
from mais_mcp.handlers import check_quota
from mais_mcp.ratelimit import OwnerRateLimiter
from storage import db
from tests.db_isolation import TemporaryDatabaseTest

NOW = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
OWNER = "billing.mcp.owner"
# Не совпадает с legacy-подключениями из `auth/connections.json`.
CONNECTION_ID = "11111111-2222-4333-8444-555555555555"
ACTION_READ = "wordstat.regions.tree.get"
ACTION_HEAVY = "wordstat.semantics.get"
ACTION_WRITE = "direct.campaigns.budget.set"


def iso(value: datetime) -> str:
    """ISO 8601 UTC с секундами и суффиксом `Z`, как в ограничениях."""
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


def insert_usage(owner: str, units: int, at: datetime) -> None:
    """Событие с точным временем: так проверяются окна без ожидания."""
    db.execute(
        "INSERT INTO usage_events(owner,at,action_id,source,units,cost_rub,outcome,"
        "request_id) VALUES(?,?,?,?,?,0,'ok',NULL)",
        (owner, iso(at), "direct.campaigns.list", "direct", units),
    )


class FreeLimitTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_free_20_units_then_blocked(self):
        owner = "free-limit-owner"
        for _ in range(20):
            self.assertTrue(check_limits(owner, "direct.campaigns.list")["allowed"])
            record_usage(owner, "direct.campaigns.list", "read", "ok")

        result = check_limits(owner, "direct.campaigns.list")
        self.assertFalse(result["allowed"])
        self.assertEqual(result["plan"], "free")
        self.assertEqual(result["window"], "daily")
        self.assertEqual(result["limit"], 20)
        self.assertEqual(result["used"], 20)
        self.assertEqual(result["units"], 1)
        self.assertIsNotNone(result["reset_at"])
        self.assertTrue(result["reset_at"].endswith("Z"))

    def test_status_and_reconcile_are_free_and_always_allowed(self):
        owner = "free-status-owner"
        for _ in range(20):
            record_usage(owner, "direct.campaigns.list", "read", "ok")

        for mode in ("status", "reconcile"):
            result = check_limits(owner, "direct.campaigns.list", mode)
            self.assertTrue(result["allowed"], mode)
            self.assertEqual(result["units"], 0, mode)
            self.assertIsNone(result["window"], mode)
            self.assertIsNone(result["limit"], mode)
            self.assertIsNone(result["reset_at"], mode)

    def test_record_usage_uses_units_for_action(self):
        owner = "units-owner"
        record_usage(owner, "direct.reports.get", "read", "ok")
        row = db.query_one(
            "SELECT * FROM usage_events WHERE owner=? ORDER BY id DESC LIMIT 1", (owner,)
        )
        self.assertEqual(row["units"], 5)
        self.assertEqual(row["source"], "direct")

    def test_usage_at_window_start_is_counted(self):
        owner = "boundary-in-owner"
        insert_usage(owner, 1, window_start("daily", NOW))

        result = check_limits(owner, "direct.campaigns.list", now=NOW)
        self.assertEqual(result["used"], 1)

    def test_usage_one_second_before_window_start_is_excluded(self):
        owner = "boundary-out-owner"
        insert_usage(owner, 1, window_start("daily", NOW) - timedelta(seconds=1))

        result = check_limits(owner, "direct.campaigns.list", now=NOW)
        self.assertEqual(result["used"], 0)


class PaidPlanWindowTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.owner = "paid-window-owner"

    def test_daily_window(self):
        subscribe(self.owner, "start", now=NOW)
        insert_usage(self.owner, 100, NOW)

        result = check_limits(self.owner, "direct.campaigns.list", now=NOW)
        self.assertFalse(result["allowed"])
        self.assertEqual(result["plan"], "start")
        self.assertEqual(result["window"], "daily")
        self.assertEqual(result["limit"], 100)
        self.assertEqual(result["used"], 100)
        self.assertIsNotNone(result["reset_at"])

    def test_weekly_window(self):
        subscribe(self.owner, "start", now=NOW)
        insert_usage(self.owner, 400, window_start("weekly", NOW))

        result = check_limits(self.owner, "direct.campaigns.list", now=NOW)
        self.assertFalse(result["allowed"])
        self.assertEqual(result["window"], "weekly")
        self.assertEqual(result["limit"], 400)
        self.assertEqual(result["used"], 400)

    def test_monthly_window(self):
        period_start = NOW - timedelta(days=20)
        subscribe(self.owner, "start", now=period_start)
        insert_usage(self.owner, 1200, period_start)

        result = check_limits(self.owner, "direct.campaigns.list", now=NOW)
        self.assertFalse(result["allowed"])
        self.assertEqual(result["window"], "monthly")
        self.assertEqual(result["limit"], 1200)
        self.assertEqual(result["used"], 1200)


class PlanFeatureTest(unittest.TestCase):
    """Feature-флаги тарифа: неизвестное — fail-closed на Free."""

    def test_free_features(self):
        self.assertTrue(plan_feature("free", "read"))
        self.assertTrue(plan_feature("free", "unlimited_integrations"))
        self.assertFalse(plan_feature("free", "reports"))
        self.assertFalse(plan_feature("free", "write"))
        self.assertFalse(plan_feature("free", "wordstat_paid"))
        self.assertFalse(plan_feature("free", "export"))

    def test_paid_features(self):
        self.assertTrue(plan_feature("start", "reports"))
        self.assertTrue(plan_feature("start", "wordstat_paid"))
        self.assertFalse(plan_feature("start", "write"))
        self.assertTrue(plan_feature("pro", "write"))
        self.assertTrue(plan_feature("agency", "write"))

    def test_unknown_plan_falls_back_to_free(self):
        self.assertTrue(plan_feature("no-such-plan", "read"))
        self.assertFalse(plan_feature("no-such-plan", "write"))
        self.assertFalse(plan_feature("no-such-plan", "reports"))

    def test_unknown_feature_is_false(self):
        self.assertFalse(plan_feature("pro", "teleport"))


class FreePlanGateTest(TemporaryDatabaseTest, unittest.TestCase):
    """Free не получает запись, отчёты и платный Wordstat."""

    def test_free_cannot_write(self):
        result = check_limits("free-write-owner", ACTION_WRITE, "prepare")
        self.assertFalse(result["allowed"])
        self.assertEqual(result["reason"], "plan_required")
        self.assertEqual(result["plan"], "free")
        self.assertEqual(result["feature"], "write")

    def test_free_cannot_execute_either(self):
        result = check_limits("free-exec-owner", ACTION_WRITE, "execute")
        self.assertFalse(result["allowed"])
        self.assertEqual(result["reason"], "plan_required")
        self.assertEqual(result["feature"], "write")

    def test_free_cannot_use_wordstat_semantics(self):
        result = check_limits("free-wordstat-owner", ACTION_HEAVY, "read")
        self.assertFalse(result["allowed"])
        self.assertEqual(result["reason"], "plan_required")
        self.assertEqual(result["feature"], "wordstat_paid")
        self.assertEqual(result["units"], 5)

    def test_free_cannot_use_reports(self):
        for action_id in (
            "direct.reports.get",
            "direct.reports.submit",
            "direct.reports.capabilities",
            "metrica.reports.get",
        ):
            result = check_limits("free-reports-owner", action_id, "read")
            self.assertFalse(result["allowed"], action_id)
            self.assertEqual(result["reason"], "plan_required", action_id)
            self.assertEqual(result["feature"], "reports", action_id)

    def test_free_read_still_allowed(self):
        result = check_limits("free-read-owner", ACTION_READ, "read")
        self.assertTrue(result["allowed"])
        self.assertEqual(result["units"], 1)

    def test_paid_can_use_reports_and_wordstat(self):
        owner = "paid-feature-owner"
        subscribe(owner, "start", now=NOW)
        for action_id in ("direct.reports.get", "metrica.reports.get", ACTION_HEAVY):
            result = check_limits(owner, action_id, "read", now=NOW)
            self.assertTrue(result["allowed"], action_id)
            self.assertEqual(result["units"], 5, action_id)

    def test_paid_write_requires_pro_or_agency(self):
        start_owner = "start-write-owner"
        subscribe(start_owner, "start", now=NOW)
        blocked = check_limits(start_owner, ACTION_WRITE, "prepare", now=NOW)
        self.assertFalse(blocked["allowed"])
        self.assertEqual(blocked["reason"], "plan_required")
        self.assertEqual(blocked["feature"], "write")

        pro_owner = "pro-write-owner"
        subscribe(pro_owner, "pro", now=NOW)
        allowed = check_limits(pro_owner, ACTION_WRITE, "prepare", now=NOW)
        self.assertTrue(allowed["allowed"])
        self.assertEqual(allowed["units"], 5)


class ExtraUsageFlagTest(unittest.TestCase):
    """Extra Usage не включается в этой волне даже env-флагом."""

    def test_disabled_by_default(self):
        with patch.dict(os.environ, {"MAIS_MCP_EXTRA_USAGE_ENABLED": "false"}):
            self.assertFalse(extra_usage_allowed("extra-owner"))

    def test_disabled_when_flag_missing(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MAIS_MCP_EXTRA_USAGE_ENABLED", None)
            self.assertFalse(extra_usage_allowed("extra-owner"))

    def test_flag_is_not_honored_in_this_wave(self):
        for raw in ("true", "1", "yes", "on", "no", "0", "false"):
            with patch.dict(os.environ, {"MAIS_MCP_EXTRA_USAGE_ENABLED": raw}):
                self.assertFalse(extra_usage_allowed("extra-owner"), raw)


class TokenCapTest(TemporaryDatabaseTest, unittest.TestCase):
    """Один owner не может создать больше 20 API-токенов."""

    def test_owner_limited_to_20_tokens(self):
        owner = "token-cap-owner"
        for index in range(api_tokens.MAX_TOKENS_PER_OWNER):
            api_tokens.create(owner, f"token-{index}")

        with self.assertRaises(ToolError) as ctx:
            api_tokens.create(owner, "overflow")

        self.assertEqual(ctx.exception.code, "invalid_input")
        self.assertEqual(ctx.exception.details["reason"], "token_limit")
        self.assertEqual(ctx.exception.details["limit"], 20)
        rows = db.query("SELECT * FROM agent_tokens WHERE owner=?", (owner,))
        self.assertEqual(len(rows), 20)

    def test_other_owner_has_separate_cap(self):
        for index in range(api_tokens.MAX_TOKENS_PER_OWNER):
            api_tokens.create("token-cap-first", f"token-{index}")

        api_tokens.create("token-cap-second", "only-token")
        rows = db.query(
            "SELECT * FROM agent_tokens WHERE owner=?", ("token-cap-second",)
        )
        self.assertEqual(len(rows), 1)

    def test_cabinet_path_also_capped(self):
        from storage.cabinet import create_token

        owner = "cabinet-token-owner"
        for index in range(api_tokens.MAX_TOKENS_PER_OWNER):
            create_token(owner, f"token-{index}")

        with self.assertRaises(ToolError) as ctx:
            create_token(owner, "overflow")

        self.assertEqual(ctx.exception.code, "invalid_input")
        self.assertEqual(ctx.exception.details["reason"], "token_limit")
        self.assertEqual(
            len(db.query("SELECT * FROM api_tokens WHERE owner=?", (owner,))),
            0,
        )
        self.assertEqual(
            len(db.query("SELECT * FROM agent_tokens WHERE owner=?", (owner,))),
            api_tokens.MAX_TOKENS_PER_OWNER,
        )


class TokenCapConcurrencyTest(TemporaryDatabaseTest, unittest.TestCase):
    """Параллельные создания не могут обойти cap (TOCTOU закрыт)."""

    def test_concurrent_creates_never_exceed_cap(self):
        owner = "token-cap-race"
        workers = 25
        barrier = threading.Barrier(workers)
        outcomes: list[str] = []
        lock = threading.Lock()

        def create(index: int) -> None:
            barrier.wait()
            try:
                api_tokens.create(owner, f"thread-{index}")
                result = "ok"
            except ToolError as exc:
                result = exc.code
            with lock:
                outcomes.append(result)

        threads = [
            threading.Thread(target=create, args=(index,))
            for index in range(workers)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(outcomes.count("ok"), api_tokens.MAX_TOKENS_PER_OWNER)
        self.assertEqual(
            outcomes.count("invalid_input"),
            workers - api_tokens.MAX_TOKENS_PER_OWNER,
        )
        self.assertEqual(
            db.query_one(
                "SELECT COUNT(*) AS n FROM agent_tokens WHERE owner=?", (owner,)
            )["n"],
            api_tokens.MAX_TOKENS_PER_OWNER,
        )


class RateLimiterTest(unittest.TestCase):
    """In-process лимитер: 10 rps, инъекция часов, ограниченная память."""

    def test_eleventh_request_in_second_is_rejected(self):
        clock = [1000.0]
        limiter = OwnerRateLimiter(clock=lambda: clock[0])

        for _ in range(10):
            limiter.check("rate-owner")

        with self.assertRaises(ToolError) as ctx:
            limiter.check("rate-owner")

        self.assertEqual(ctx.exception.code, "quota_exceeded")
        self.assertEqual(ctx.exception.details["retry_after"], 1)
        self.assertEqual(ctx.exception.details["limit"], 10)
        self.assertNotIn("provider", ctx.exception.hint.lower())

    def test_window_slides_after_one_second(self):
        clock = [1000.0]
        limiter = OwnerRateLimiter(clock=lambda: clock[0])
        for _ in range(10):
            limiter.check("rate-owner")

        clock[0] += 1.0
        limiter.check("rate-owner")

    def test_other_owners_are_independent(self):
        limiter = OwnerRateLimiter(clock=lambda: 1000.0)
        for _ in range(10):
            limiter.check("rate-first")
        limiter.check("rate-second")

    def test_tracked_owners_are_bounded(self):
        limiter = OwnerRateLimiter(clock=lambda: 1000.0, max_owners=3)
        for index in range(25):
            limiter.check(f"rate-owner-{index}")

        self.assertLessEqual(limiter.tracked_owners, 3)


class BillingErrorTest(unittest.TestCase):
    def test_quota_exceeded_carries_plan_and_upgrade_url(self):
        error = quota_exceeded(
            "Daily quota exceeded",
            window="daily",
            limit=20,
            used=20,
            reset_at="2026-12-06T00:00:00Z",
            plan="free",
            upgrade_url="/billing",
        )
        self.assertEqual(error.code, "quota_exceeded")
        self.assertEqual(error.details["plan"], "free")
        self.assertEqual(error.details["upgrade_url"], "/billing")
        self.assertEqual(error.details["window"], "daily")

    def test_plan_required_exposes_plan_and_action(self):
        error = plan_required("Plan does not allow writes", "free", ACTION_WRITE, "write")
        self.assertEqual(error.code, "plan_required")
        self.assertEqual(error.details["plan"], "free")
        self.assertEqual(error.details["action_id"], ACTION_WRITE)
        self.assertEqual(error.details["feature"], "write")
        self.assertFalse(error.details["retryable"])


class _HandlerTest(TemporaryDatabaseTest, unittest.TestCase):
    ENV_KEYS = (
        "MAIS_MCP_OWNER",
        "MAIS_MCP_PROVIDER_BACKEND",
        "MAIS_MCP_LIVE_SOURCES",
        "MAIS_MCP_WRITE_ENABLED",
        "MAIS_MCP_BILLING_ENABLED",
        "MAIS_MCP_DAILY_REQUESTS",
        "MAIS_MCP_WEEKLY_REQUESTS",
        "MAIS_MCP_MONTHLY_REQUESTS",
        "MAIS_MCP_DAILY_UNITS_WORDSTAT",
        "MAIS_MCP_DAILY_COST_RUB",
    )

    def setUp(self):
        super().setUp()
        self.old_env = {key: os.environ.get(key) for key in self.ENV_KEYS}
        os.environ["MAIS_MCP_OWNER"] = OWNER
        os.environ["MAIS_MCP_PROVIDER_BACKEND"] = "fixture"
        os.environ["MAIS_MCP_LIVE_SOURCES"] = ""
        os.environ["MAIS_MCP_WRITE_ENABLED"] = "false"
        os.environ["MAIS_MCP_BILLING_ENABLED"] = "false"
        # Legacy-лимиты заведомо выше: тесты проверяют именно billing-гейт.
        os.environ["MAIS_MCP_DAILY_REQUESTS"] = "1000"
        os.environ["MAIS_MCP_WEEKLY_REQUESTS"] = "5000"
        os.environ["MAIS_MCP_MONTHLY_REQUESTS"] = "15000"
        os.environ["MAIS_MCP_DAILY_UNITS_WORDSTAT"] = "1000"
        os.environ["MAIS_MCP_DAILY_COST_RUB"] = "0"
        STORE._knowledge.clear()

    def tearDown(self):
        for key, value in self.old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        STORE._knowledge.clear()
        super().tearDown()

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
    def usage_rows() -> list:
        return db.query("SELECT * FROM usage_events ORDER BY id")

    def add_direct_connection(self) -> None:
        db.execute(
            "INSERT INTO connections(connection_id,source,owner,label,account_ref,"
            "site_id,token_ref,full_access) VALUES(?,?,?,?,?,?,?,0)",
            (CONNECTION_ID, "direct", OWNER, "Direct test", "login", None,
             "yandex-direct-token"),
        )

    def execute_read(self, action_id: str, input_data: dict) -> dict:
        self.call("get_action_knowledge", {"action_id": action_id})
        return self.call(
            "execute_action",
            {
                "action_id": action_id,
                "connection_id": None,
                "mode": "read",
                "input": input_data,
            },
        )


class BillingFlagOffTest(_HandlerTest):
    def test_disabled_billing_keeps_existing_behavior(self):
        # Free-лимит уже исчерпан, но без флага план не проверяется.
        for _ in range(20):
            record_usage(OWNER, ACTION_READ, "read", "ok")

        result = self.execute_read(ACTION_READ, {})
        self.assertNotIn("error", result)
        self.assertEqual(len(self.usage_rows()), 21)

    @patch(
        "mais_mcp.handlers.call_provider",
        return_value={"status": "running", "evidence": {"source": "test"}},
    )
    def test_heavy_action_records_one_unit_when_billing_off(self, _call):
        result = self.execute_read(ACTION_HEAVY, {"request_id": str(uuid.uuid4())})
        self.assertNotIn("error", result)

        rows = self.usage_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["action_id"], ACTION_HEAVY)
        self.assertEqual(rows[0]["units"], 1)

    @patch("mais_mcp.handlers.call_provider", side_effect=RuntimeError("boom"))
    def test_unexpected_error_records_error_outcome(self, _call):
        self.call("get_action_knowledge", {"action_id": ACTION_READ})
        response = protocol.dispatch(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "execute_action",
                    "arguments": {
                        "action_id": ACTION_READ,
                        "connection_id": None,
                        "mode": "read",
                        "input": {},
                    },
                },
            }
        )
        self.assertEqual(response["error"]["code"], -32603)

        rows = self.usage_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["outcome"], "error")
        self.assertNotEqual(rows[0]["outcome"], "ok")

    def test_prepare_and_execute_record_one_unit_when_billing_off(self):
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
        self.assertEqual([row["units"] for row in self.usage_rows()], [1, 1])

    def test_usage_row_has_no_input_or_secret_fields(self):
        result = self.execute_read(ACTION_READ, {})
        self.assertNotIn("error", result)

        fields = set(self.usage_rows()[0].keys())
        self.assertEqual(
            fields,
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
        for forbidden in (
            "input",
            "input_data",
            "arguments",
            "token",
            "token_ref",
            "secret",
        ):
            self.assertNotIn(forbidden, fields)


class BillingFlagOnTest(_HandlerTest):
    def setUp(self):
        super().setUp()
        os.environ["MAIS_MCP_BILLING_ENABLED"] = "true"

    def test_free_plan_limit_blocks_before_provider(self):
        for _ in range(20):
            record_usage(OWNER, ACTION_READ, "read", "ok")

        result = self.execute_read(ACTION_READ, {})
        self.assertEqual(result["error"]["code"], "quota_exceeded")
        details = result["error"]["details"]
        self.assertEqual(details["window"], "daily")
        self.assertEqual(details["limit"], 20)
        self.assertEqual(details["used"], 20)
        self.assertEqual(details["plan"], "free")
        self.assertEqual(details["upgrade_url"], "/billing")
        self.assertTrue(details["reset_at"].endswith("Z"))
        # Заблокированный вызов не пишет usage-событие.
        self.assertEqual(len(self.usage_rows()), 20)

    def test_legacy_request_cap_is_skipped_when_billing_on(self):
        os.environ["MAIS_MCP_DAILY_REQUESTS"] = "0"

        result = self.execute_read(ACTION_READ, {})
        self.assertNotIn("error", result)
        # План Free ещё не исчерпан: legacy request-cap не должен перекрывать тариф.
        self.assertEqual(self.usage_rows()[0]["units"], 1)

    @patch(
        "mais_mcp.handlers.call_provider",
        return_value={"status": "running", "evidence": {"source": "test"}},
    )
    def test_heavy_action_records_five_units_when_billing_on(self, _call):
        subscribe(OWNER, "start")
        result = self.execute_read(ACTION_HEAVY, {"request_id": str(uuid.uuid4())})
        self.assertNotIn("error", result)

        rows = self.usage_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["units"], 5)

    def test_idempotent_prepare_is_not_charged_twice(self):
        subscribe(OWNER, "pro")
        os.environ["MAIS_MCP_WRITE_ENABLED"] = "true"
        self.add_direct_connection()
        self.call("get_action_knowledge", {"action_id": ACTION_WRITE})
        arguments = {
            "action_id": ACTION_WRITE,
            "connection_id": CONNECTION_ID,
            "mode": "prepare",
            "input": {"campaign_id": 1001, "daily_limit": 6000},
            "idempotency_key": str(uuid.uuid4()),
        }

        first = self.call("execute_action", dict(arguments))
        second = self.call("execute_action", dict(arguments))
        self.assertNotIn("error", first)
        self.assertNotIn("error", second)
        self.assertTrue(second["result"]["idempotent_reuse"])

        rows = self.usage_rows()
        self.assertEqual([row["units"] for row in rows], [5, 0])
        self.assertEqual(rows[1]["outcome"], "idempotent_reuse")
        # Повтор не увеличил израсходованные units плана.
        self.assertEqual(check_limits(OWNER, ACTION_WRITE, "prepare")["used"], 5)

    @patch(
        "mais_mcp.handlers.call_provider",
        side_effect=ToolError("provider_unavailable", "boom"),
    )
    def test_provider_failure_records_exactly_one_five_unit_event(self, _call):
        subscribe(OWNER, "start")
        result = self.execute_read(ACTION_HEAVY, {"request_id": str(uuid.uuid4())})
        self.assertEqual(result["error"]["code"], "provider_unavailable")

        rows = self.usage_rows()
        self.assertEqual(len(rows), 1)
        # T-1.3: failed provider call is compensated (not charged) but recorded for audit.
        self.assertEqual(rows[0]["units"], 0)
        self.assertEqual(rows[0]["outcome"], "provider_unavailable")
        # Инвариант: rollup не расходует лимит на компенсированный сбой.
        self.assertEqual(check_limits(OWNER, ACTION_HEAVY, "read")["used"], 0)

    def test_status_and_reconcile_record_zero_units(self):
        from reports.intents import STORE as INTENTS

        self.add_direct_connection()
        for _ in range(20):
            record_usage(OWNER, ACTION_READ, "read", "ok")
        self.call("get_action_knowledge", {"action_id": ACTION_WRITE})
        intent, _created = INTENTS.prepare(
            OWNER,
            ACTION_WRITE,
            CONNECTION_ID,
            {"campaign_id": 1001, "daily_limit": 6000},
            str(uuid.uuid4()),
        )

        before = len(self.usage_rows())
        for mode in ("status", "reconcile"):
            result = self.call(
                "execute_action",
                {
                    "action_id": ACTION_WRITE,
                    "connection_id": CONNECTION_ID,
                    "mode": mode,
                    "intent_id": intent["intent_id"],
                },
            )
            self.assertNotIn("error", result, mode)

        rows = self.usage_rows()
        self.assertEqual(len(rows), before + 2)
        self.assertEqual([row["units"] for row in rows[-2:]], [0, 0])
        self.assertEqual([row["outcome"] for row in rows[-2:]], ["ok", "ok"])


class PlanRequiredHandlerTest(_HandlerTest):
    """Отказ по тарифу: предсказуемая ошибка и usage-событие с units=0."""

    def setUp(self):
        super().setUp()
        os.environ["MAIS_MCP_BILLING_ENABLED"] = "true"

    def test_free_prepare_refused_and_recorded_with_zero_units(self):
        self.add_direct_connection()
        self.call("get_action_knowledge", {"action_id": ACTION_WRITE})
        result = self.call(
            "execute_action",
            {
                "action_id": ACTION_WRITE,
                "connection_id": CONNECTION_ID,
                "mode": "prepare",
                "input": {"campaign_id": 1001, "daily_limit": 6000},
                "idempotency_key": str(uuid.uuid4()),
            },
        )
        self.assertEqual(result["error"]["code"], "plan_required")
        details = result["error"]["details"]
        self.assertEqual(details["plan"], "free")
        self.assertEqual(details["action_id"], ACTION_WRITE)
        self.assertEqual(details["feature"], "write")
        self.assertFalse(details["retryable"])

        rows = self.usage_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["outcome"], "plan_required")
        self.assertEqual(rows[0]["units"], 0)

    @patch(
        "mais_mcp.handlers.call_provider",
        return_value={"status": "running", "evidence": {"source": "test"}},
    )
    def test_free_wordstat_semantics_refused_before_provider(self, _call):
        result = self.execute_read(ACTION_HEAVY, {"request_id": str(uuid.uuid4())})
        self.assertEqual(result["error"]["code"], "plan_required")
        self.assertEqual(result["error"]["details"]["action_id"], ACTION_HEAVY)
        self.assertEqual(result["error"]["details"]["feature"], "wordstat_paid")
        _call.assert_not_called()

        rows = self.usage_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["outcome"], "plan_required")
        self.assertEqual(rows[0]["units"], 0)

    @patch(
        "mais_mcp.handlers.call_provider",
        return_value={"status": "running", "evidence": {"source": "test"}},
    )
    def test_free_reports_refused(self, _call):
        self.add_direct_connection()
        self.call("get_action_knowledge", {"action_id": "direct.reports.get"})
        result = self.call(
            "execute_action",
            {
                "action_id": "direct.reports.get",
                "connection_id": CONNECTION_ID,
                "mode": "read",
                "input": {"report_id": str(uuid.uuid4())},
            },
        )
        self.assertEqual(result["error"]["code"], "plan_required")
        self.assertEqual(result["error"]["details"]["action_id"], "direct.reports.get")
        self.assertEqual(result["error"]["details"]["feature"], "reports")
        _call.assert_not_called()

    def test_paid_pro_can_prepare(self):
        subscribe(OWNER, "pro")
        self.add_direct_connection()
        self.call("get_action_knowledge", {"action_id": ACTION_WRITE})
        result = self.call(
            "execute_action",
            {
                "action_id": ACTION_WRITE,
                "connection_id": CONNECTION_ID,
                "mode": "prepare",
                "input": {"campaign_id": 1001, "daily_limit": 6000},
                "idempotency_key": str(uuid.uuid4()),
            },
        )
        self.assertNotIn("error", result)
        rows = self.usage_rows()
        self.assertEqual(rows[-1]["units"], 5)
        self.assertEqual(rows[-1]["outcome"], "ok")


class BillingLegacyCapTest(_HandlerTest):
    """C1: при включённом биллинге тариф авторитетнее legacy-лимитов."""

    def test_paid_plan_allows_more_than_four_semantics_calls_per_day(self):
        os.environ["MAIS_MCP_BILLING_ENABLED"] = "true"
        # DEFAULT env: Wordstat-лимит 20 units/день и request-caps по умолчанию.
        os.environ["MAIS_MCP_DAILY_UNITS_WORDSTAT"] = "20"
        subscribe(OWNER, "start")

        with patch(
            "mais_mcp.handlers.call_provider",
            side_effect=lambda *args, **kwargs: {
                "status": "running",
                "evidence": {"source": "test"},
            },
        ):
            for index in range(5):
                result = self.execute_read(
                    ACTION_HEAVY, {"request_id": str(uuid.uuid4())}
                )
                self.assertNotIn("error", result, index)

        rows = self.usage_rows()
        self.assertEqual(len(rows), 5)
        self.assertEqual([row["units"] for row in rows], [5, 5, 5, 5, 5])

    def test_flag_off_keeps_legacy_wordstat_unit_cap(self):
        os.environ["MAIS_MCP_BILLING_ENABLED"] = "false"
        os.environ["MAIS_MCP_DAILY_UNITS_WORDSTAT"] = "20"
        subscribe(OWNER, "start")
        for _ in range(4):
            record_usage(OWNER, ACTION_HEAVY, "read", "ok", units=5)

        with self.assertRaises(ToolError) as ctx:
            check_quota(OWNER, "wordstat", units=5)
        self.assertEqual(ctx.exception.code, "quota_exceeded")
        self.assertEqual(ctx.exception.details["limit"], 20)
        self.assertEqual(ctx.exception.details["used"], 20)


class ExtraUsageHandlerTest(_HandlerTest):
    """Extra Usage=true не принимается, пока флаг выключен."""

    def test_top_level_extra_usage_true_is_invalid_input(self):
        result = self.call(
            "execute_action",
            {
                "action_id": ACTION_READ,
                "connection_id": None,
                "mode": "read",
                "input": {},
                "extra_usage": True,
            },
        )
        self.assertEqual(result["error"]["code"], "invalid_input")
        self.assertEqual(result["error"]["details"]["reason"], "extra_usage_disabled")

    def test_input_extra_usage_true_is_invalid_input(self):
        result = self.call(
            "execute_action",
            {
                "action_id": ACTION_READ,
                "connection_id": None,
                "mode": "read",
                "input": {"extra_usage": True},
            },
        )
        self.assertEqual(result["error"]["code"], "invalid_input")
        self.assertEqual(result["error"]["details"]["reason"], "extra_usage_disabled")

    def test_env_flag_true_does_not_enable_extra_usage(self):
        with patch.dict(os.environ, {"MAIS_MCP_EXTRA_USAGE_ENABLED": "true"}):
            result = self.call(
                "execute_action",
                {
                    "action_id": ACTION_READ,
                    "connection_id": None,
                    "mode": "read",
                    "input": {},
                    "extra_usage": True,
                },
            )
        self.assertEqual(result["error"]["code"], "invalid_input")
        self.assertEqual(result["error"]["details"]["reason"], "extra_usage_disabled")


class HandlerRateLimitTest(_HandlerTest):
    """Handler ограничивает owner 10 execute_action-запросами в секунду."""

    def test_eleventh_execute_in_one_second_is_rejected(self):
        request = {
            "action_id": ACTION_READ,
            "connection_id": None,
            "mode": "read",
            "input": {},
        }
        clock = [1000.0]
        limiter = OwnerRateLimiter(clock=lambda: clock[0])
        self.call("get_action_knowledge", {"action_id": ACTION_READ})
        with patch("mais_mcp.protocol.LIMITER", limiter):
            for _ in range(10):
                result = self.call("execute_action", dict(request))
                self.assertNotIn("error", result)
            result = self.call("execute_action", dict(request))

        self.assertEqual(result["error"]["code"], "quota_exceeded")
        self.assertEqual(result["error"]["details"]["retry_after"], 1)

    def test_discovery_tools_are_not_rate_limited(self):
        clock = [1000.0]
        limiter = OwnerRateLimiter(clock=lambda: clock[0])
        with patch("mais_mcp.protocol.LIMITER", limiter):
            for _ in range(25):
                result = self.call("list_integrations", {})
                self.assertNotIn("error", result)


if __name__ == "__main__":
    unittest.main()
