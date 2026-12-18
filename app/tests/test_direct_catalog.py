"""Каталог Direct: 39 read-действий со схемами из живого Atlas."""

from __future__ import annotations

import os
import unittest

from auth.store import STORE
from catalog import loader
from mais_mcp import protocol
from tests.db_isolation import TemporaryDatabaseTest


class DirectCatalogTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        os.environ["MAIS_MCP_OWNER"] = "demo-owner"
        STORE._knowledge.clear()

    @staticmethod
    def call(name: str, arguments: dict) -> dict:
        r = protocol.dispatch(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
        )
        return r["result"]["structuredContent"]

    def test_direct_read_catalog_size(self):
        ids = [a for a, d in loader.load_actions().items() if a.startswith("direct.") and d.get("modes") == ["read"]]
        self.assertEqual(len(ids), 39)

    def test_generic_action_is_honest_about_missing_fixtures(self):
        self.call("get_action_knowledge", {"action_id": "direct.capabilities.list"})
        result = self.call(
            "execute_action",
            {
                "action_id": "direct.capabilities.list",
                "connection_id": "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071",
                "mode": "read",
                "input": {},
            },
        )
        self.assertNotIn("error", result)
        data = result["result"]
        self.assertEqual(data["items"], [])
        self.assertFalse(data["partial"])
        self.assertTrue(any("нет тестовых данных" in x for x in result["evidence"]["limitations"]))

    def test_capabilities_schema_rejects_extra_field(self):
        self.call("get_action_knowledge", {"action_id": "direct.capabilities.list"})
        result = self.call(
            "execute_action",
            {
                "action_id": "direct.capabilities.list",
                "connection_id": "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071",
                "mode": "read",
                "input": {"unexpected": 1},
            },
        )
        self.assertEqual(result["error"]["code"], "invalid_input")


if __name__ == "__main__":
    unittest.main()
