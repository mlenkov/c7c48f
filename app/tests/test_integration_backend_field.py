"""list_integrations отдаёт backend (live/fixture) для каждого источника.

Формула выбора должна совпадать с ``call_provider``: иначе потребитель не
отличит реальное чтение от фикстуры, пока не прочитает evidence.
"""

from __future__ import annotations

import os
import unittest

from mais_mcp import protocol
from tests.db_isolation import TemporaryDatabaseTest

BACKEND_ENVS = (
    "MAIS_MCP_PROVIDER_BACKEND",
    "MAIS_MCP_LIVE_SOURCES",
    "MAIS_MCP_OWNER",
)


class ListIntegrationsBackendFieldTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self._old_backend_env = {key: os.environ.get(key) for key in BACKEND_ENVS}
        os.environ["MAIS_MCP_PROVIDER_BACKEND"] = "fixture"
        os.environ["MAIS_MCP_LIVE_SOURCES"] = ""
        os.environ["MAIS_MCP_OWNER"] = "backend.field.owner"

    def tearDown(self):
        try:
            for key, value in self._old_backend_env.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        finally:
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

    def integrations(self) -> dict:
        data = self.call("list_integrations", {})
        return {i["integration_id"]: i for i in data["integrations"]}

    def test_default_env_is_fixture_for_every_integration(self):
        for code, item in self.integrations().items():
            self.assertEqual(item["backend"], "fixture", code)
        # Проверяем обе ветки: wordstat без подключения и direct с подключением.
        self.assertFalse(self.integrations()["wordstat"]["requires_connection"])
        self.assertTrue(self.integrations()["direct"]["requires_connection"])

    def test_live_sources_marks_only_listed_sources(self):
        os.environ["MAIS_MCP_LIVE_SOURCES"] = "direct"
        items = self.integrations()
        self.assertEqual(items["direct"]["backend"], "live")
        for code, item in items.items():
            if code != "direct":
                self.assertEqual(item["backend"], "fixture", code)

    def test_global_live_backend_marks_all_integrations(self):
        os.environ["MAIS_MCP_PROVIDER_BACKEND"] = "live"
        for code, item in self.integrations().items():
            self.assertEqual(item["backend"], "live", code)
