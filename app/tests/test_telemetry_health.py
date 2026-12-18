"""T2: наблюдаемый счётчик ошибок фоновой телеметрии.

`execute_action` отправляет usage и аудит одним `submit_many(wait=True)`;
исключения отдельных записей остаются в Future и раньше только логировались
типом. Здесь проверяются счётчики `mcp.telemetry_health` (успех не двигает
их, сбой usage/audit учитывается по виду), снимок-копия/reset и админ-блок
«Телеметрия» без секретов и пользовательских данных.
"""

from __future__ import annotations

import os
import re
import sqlite3
import unittest
from pathlib import Path
from unittest.mock import patch

from jinja2 import StrictUndefined

from auth.secrets import generate_key
from auth.store import STORE
from billing import service as billing_service
from mais_mcp import audit as audit_module
from mais_mcp import protocol
from mais_mcp import telemetry_health
from storage import cabinet as store
from storage import writer as telemetry_writer
from tests.db_isolation import TemporaryDatabaseTest
from webapp import create_app

OWNER = "telemetry.owner"
ACTION_READ = "wordstat.regions.tree.get"
EMPTY = {
    "total": 0,
    "usage": 0,
    "audit": 0,
    "last_error_type": "",
    "last_at": "",
}


class TelemetryHealthTest(TemporaryDatabaseTest, unittest.TestCase):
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
        telemetry_health.reset()
        self.old_env = {key: os.environ.get(key) for key in self.ENV_KEYS}
        os.environ["MAIS_MCP_OWNER"] = OWNER
        os.environ["MAIS_MCP_PROVIDER_BACKEND"] = "fixture"
        os.environ["MAIS_MCP_LIVE_SOURCES"] = ""
        os.environ["MAIS_MCP_WRITE_ENABLED"] = "false"
        os.environ["MAIS_MCP_BILLING_ENABLED"] = "false"
        os.environ["MAIS_MCP_DAILY_REQUESTS"] = "1000"
        os.environ["MAIS_MCP_WEEKLY_REQUESTS"] = "5000"
        os.environ["MAIS_MCP_MONTHLY_REQUESTS"] = "15000"
        os.environ["MAIS_MCP_DAILY_UNITS_WORDSTAT"] = "1000"
        os.environ["MAIS_MCP_DAILY_COST_RUB"] = "0"
        STORE._knowledge.clear()
        self.addCleanup(telemetry_writer.shutdown)
        self.addCleanup(telemetry_health.reset)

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

    def execute_read(self, action_id: str) -> dict:
        self.call("get_action_knowledge", {"action_id": action_id})
        return self.call(
            "execute_action",
            {
                "action_id": action_id,
                "connection_id": None,
                "mode": "read",
                "input": {},
            },
        )

    # 1. Успешный read-вызов не оставляет ошибок телеметрии.
    def test_successful_read_leaves_counters_zero(self):
        result = self.execute_read(ACTION_READ)

        self.assertNotIn("error", result)
        self.assertEqual(telemetry_health.snapshot(), EMPTY)

    # 2. Сбой usage-записи (исключение в её Future) учтён как usage.
    def test_usage_failure_increments_usage_counter(self):
        def broken(_con):
            raise sqlite3.OperationalError("usage write failed")

        with patch.object(billing_service, "build_usage_write", return_value=broken):
            with self.assertLogs("mais_mcp.handlers", level="ERROR") as logs:
                result = self.execute_read(ACTION_READ)

        self.assertNotIn("error", result)
        snapshot = telemetry_health.snapshot()
        self.assertEqual(snapshot["total"], 1)
        self.assertEqual(snapshot["usage"], 1)
        self.assertEqual(snapshot["audit"], 0)
        self.assertEqual(snapshot["last_error_type"], "OperationalError")
        self.assertTrue(snapshot["last_at"])
        # Логируется только тип, без текста ошибки.
        self.assertTrue(
            any("telemetry write failed" in line for line in logs.output),
            logs.output,
        )
        self.assertFalse(
            any("usage write failed" in line for line in logs.output),
            logs.output,
        )

    # 3. Сбой аудита учтён как audit, usage при этом сохраняется.
    def test_audit_failure_increments_audit_counter(self):
        def broken(_con):
            raise sqlite3.OperationalError("audit write failed")

        with patch.object(audit_module, "build_event_write", return_value=broken):
            with self.assertLogs("mais_mcp.handlers", level="ERROR"):
                result = self.execute_read(ACTION_READ)

        self.assertNotIn("error", result)
        snapshot = telemetry_health.snapshot()
        self.assertEqual(snapshot["total"], 1)
        self.assertEqual(snapshot["usage"], 0)
        self.assertEqual(snapshot["audit"], 1)
        self.assertEqual(snapshot["last_error_type"], "OperationalError")
        self.assertTrue(snapshot["last_at"])

    # 4a. snapshot — независимая копия; объекты исключений не утекают.
    def test_snapshot_is_a_copy_without_exception_objects(self):
        telemetry_health.record("usage", ValueError("secret-value"))

        snapshot = telemetry_health.snapshot()
        self.assertEqual(
            snapshot,
            {
                "total": 1,
                "usage": 1,
                "audit": 0,
                "last_error_type": "ValueError",
                "last_at": snapshot["last_at"],
            },
        )
        self.assertIsInstance(snapshot["total"], int)
        self.assertIsInstance(snapshot["last_error_type"], str)
        self.assertIsInstance(snapshot["last_at"], str)

        snapshot["total"] = 99
        self.assertEqual(telemetry_health.snapshot()["total"], 1)

    # 4b. reset обнуляет все поля, неизвестный kind идёт только в total.
    def test_reset_zeroes_counters_and_unknown_kind_counts_total_only(self):
        telemetry_health.record("usage", RuntimeError("boom"))
        telemetry_health.record("audit", RuntimeError("boom"))
        telemetry_health.record("other", RuntimeError("boom"))
        snapshot = telemetry_health.snapshot()
        self.assertEqual(snapshot["total"], 3)
        self.assertEqual(snapshot["usage"], 1)
        self.assertEqual(snapshot["audit"], 1)

        telemetry_health.reset()
        self.assertEqual(telemetry_health.snapshot(), EMPTY)


class TelemetryHealthAdminTest(TemporaryDatabaseTest, unittest.TestCase):
    ADMIN = "telemetry.admin"
    PLAIN = "telemetry.plain"
    _ISOLATED_ENV = (
        "MAIS_MCP_TOKEN_ENCRYPTION_KEY",
        "MAIS_MCP_ADMIN_OWNERS",
        "MAIS_MCP_OWNER",
    )

    def setUp(self):
        super().setUp()
        telemetry_health.reset()
        self._old_env = {key: os.environ.get(key) for key in self._ISOLATED_ENV}
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        os.environ["MAIS_MCP_ADMIN_OWNERS"] = self.ADMIN
        # Секреты подключений — только во временном каталоге, не в реальном .secrets/.
        root = Path(self._temp_db_dir.name)
        (root / ".secrets").mkdir(mode=0o700, exist_ok=True)
        self._old_root = store.ROOT
        store.ROOT = root
        self.app = create_app()
        self.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        self.app.jinja_env.undefined = StrictUndefined
        self.admin = self._client(self.ADMIN)
        self.plain = self._client(self.PLAIN)
        self.addCleanup(telemetry_health.reset)

    def tearDown(self):
        store.ROOT = self._old_root
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        super().tearDown()

    def _client(self, owner: str):
        client = self.app.test_client()
        with client.session_transaction() as sess:
            sess["owner"] = owner
            sess.permanent = True
        return client

    @staticmethod
    def _telemetry_block(page: str) -> str:
        match = re.search(
            r'<section[^>]*id="telemetry-health".*?</section>', page, re.S
        )
        if match is None:
            raise AssertionError("нет блока «Телеметрия»")
        return match.group(0)

    def test_system_page_admin_only_and_shows_values(self):
        telemetry_health.record(
            "usage", sqlite3.OperationalError("token=SUPERSECRET-VALUE")
        )
        telemetry_health.record("audit", RuntimeError("owner=leak-user"))

        response = self.admin.get("/admin/system")
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        block = self._telemetry_block(page)
        self.assertIn("Телеметрия", block)
        self.assertRegex(block, r'data-metric="total".*?<b>2</b>')
        self.assertRegex(block, r'data-metric="usage".*?<b>1</b>')
        self.assertRegex(block, r'data-metric="audit".*?<b>1</b>')
        self.assertIn("RuntimeError", block)
        self.assertRegex(block, r'data-metric="last_at".*?<b>[^<]+</b>')

        # Блок только для админа.
        self.assertEqual(self.plain.get("/admin/system").status_code, 403)

    def test_telemetry_block_has_no_secrets_or_user_data(self):
        telemetry_health.record(
            "usage", sqlite3.OperationalError("token=SUPERSECRET-VALUE")
        )
        telemetry_health.record("audit", RuntimeError("owner=leak-user"))

        page = self.admin.get("/admin/system").get_data(as_text=True)
        block = self._telemetry_block(page)

        self.assertNotIn("SUPERSECRET-VALUE", block)
        self.assertNotIn("leak-user", block)
        self.assertNotIn("OperationalError", block)
        self.assertNotIn("owner=", block)
        self.assertNotIn(self.ADMIN, block)


if __name__ == "__main__":
    unittest.main()
