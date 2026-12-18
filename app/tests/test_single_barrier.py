"""Один барьер на вызов: usage и аудит в одной телеметрической транзакции.

`execute_action` в `finally` больше не делает два последовательных
`submit(wait=True)`: при асинхронной телеметрии построенные write-функции
(`build_usage_write` + `build_event_write`) уходят одним `submit_many`, то
есть одним queue-item и одним коммитом. `MAIS_MCP_TELEMETRY_ASYNC=0`
сохраняет прежний синхронный путь с двумя независимыми записями.

Проверяется: число коммитов на read-вызов, наличие обеих строк, видимость
сразу после вызова (read-after-write), синхронный режим и потеря только
сбойной записи (аудит сохраняется, ошибка логируется).
"""

from __future__ import annotations

import os
import sqlite3
import unittest
from unittest.mock import patch

from auth.store import STORE
from billing import service as billing_service
from mais_mcp import protocol
from storage import db
from storage import writer as telemetry_writer
from storage.writer import Writer
from tests.db_isolation import TemporaryDatabaseTest

OWNER = "single.barrier.owner"
ACTION_READ = "wordstat.regions.tree.get"


class SingleBarrierTest(TemporaryDatabaseTest, unittest.TestCase):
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
        # Legacy-лимиты заведомо выше: вызов не должен отклоняться квотой.
        os.environ["MAIS_MCP_DAILY_REQUESTS"] = "1000"
        os.environ["MAIS_MCP_WEEKLY_REQUESTS"] = "5000"
        os.environ["MAIS_MCP_MONTHLY_REQUESTS"] = "15000"
        os.environ["MAIS_MCP_DAILY_UNITS_WORDSTAT"] = "1000"
        os.environ["MAIS_MCP_DAILY_COST_RUB"] = "0"
        STORE._knowledge.clear()
        self.addCleanup(telemetry_writer.shutdown)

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

    @staticmethod
    def usage_rows() -> list:
        return db.query("SELECT * FROM usage_events WHERE owner=?", (OWNER,))

    @staticmethod
    def audit_rows() -> list:
        return db.query(
            "SELECT * FROM audit_events WHERE owner=? AND event='execute_action'",
            (OWNER,),
        )

    def _count_commits(self):
        """Spy на единственную точку коммита writer'а."""
        commits = []
        original = Writer._commit

        def spy(writer, con):
            commits.append(1)
            return original(writer, con)

        return commits, patch.object(Writer, "_commit", spy)

    # 1. Один read-вызов execute_action = один коммит телеметрии.
    def test_read_action_commits_telemetry_once(self):
        telemetry_writer.shutdown()
        commits, spy = self._count_commits()
        groups = []
        original_many = Writer.submit_many

        def spy_many(writer, fns, *, wait=False):
            groups.append(len(fns))
            return original_many(writer, fns, wait=wait)

        with patch.object(Writer, "submit_many", spy_many), spy:
            result = self.execute_read(ACTION_READ)
        self.assertNotIn("error", result)
        # Один queue-item с обеими записями — а не два submit'а, которые
        # могли случайно склеиться в одну пачку.
        self.assertEqual(groups, [2])
        self.assertEqual(len(commits), 1)
        self.assertEqual(len(self.usage_rows()), 1)
        self.assertEqual(len(self.audit_rows()), 1)

    # 2. После flush обе строки на месте.
    def test_usage_and_audit_rows_are_written(self):
        self.execute_read(ACTION_READ)
        self.assertTrue(telemetry_writer.flush(timeout=10))

        usage = self.usage_rows()
        audit = self.audit_rows()
        self.assertEqual(len(usage), 1)
        self.assertEqual(len(audit), 1)
        self.assertEqual(usage[0]["action_id"], ACTION_READ)
        self.assertEqual(audit[0]["tool"], "execute_action")
        self.assertEqual(audit[0]["action_id"], ACTION_READ)

    # 3. Read-after-write: строки видны сразу после возврата вызова.
    def test_rows_are_visible_without_flush(self):
        self.execute_read(ACTION_READ)

        self.assertEqual(len(self.usage_rows()), 1)
        self.assertEqual(len(self.audit_rows()), 1)

    # 4. MAIS_MCP_TELEMETRY_ASYNC=0 — обе строки пишутся синхронно.
    def test_sync_mode_writes_both_rows(self):
        with patch.dict(os.environ, {"MAIS_MCP_TELEMETRY_ASYNC": "0"}):
            result = self.execute_read(ACTION_READ)
            self.assertNotIn("error", result)
            self.assertEqual(len(self.usage_rows()), 1)
            self.assertEqual(len(self.audit_rows()), 1)

    # 5. Сбой usage не теряет аудит; ошибка не глушится молча.
    def test_usage_failure_keeps_audit_and_is_logged(self):
        def broken(_con):
            raise sqlite3.OperationalError("usage write failed")

        with patch.object(billing_service, "build_usage_write", return_value=broken):
            with self.assertLogs("mais_mcp.handlers", level="ERROR") as logs:
                result = self.execute_read(ACTION_READ)

        self.assertNotIn("error", result)
        self.assertEqual(self.usage_rows(), [])
        self.assertEqual(len(self.audit_rows()), 1)
        self.assertTrue(
            any("telemetry write failed" in line for line in logs.output),
            logs.output,
        )


if __name__ == "__main__":
    unittest.main()
