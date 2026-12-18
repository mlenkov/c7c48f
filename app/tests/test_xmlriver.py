"""XMLRiver: дешёвые Wordstat-действия в каталоге."""

from __future__ import annotations

import os
import unittest

from auth.store import STORE
from mais_mcp import protocol
from tests.db_isolation import TemporaryDatabaseTest


class XmlRiverTest(TemporaryDatabaseTest, unittest.TestCase):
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

    def read(self, action_id: str, arguments: dict) -> dict:
        self.call("get_action_knowledge", {"action_id": action_id})
        out = self.call(
            "execute_action",
            {"action_id": action_id, "connection_id": None, "mode": "read", "input": arguments},
        )
        self.assertNotIn("error", out)
        self.assertIn("XmlRiver", str(out["evidence"]))
        return out["result"]

    def test_top_requests(self):
        data = self.read("wordstat.xmlriver.top_requests.get", {"phrase": "контекстная реклама", "limit": 50})
        self.assertEqual(len(data["rows"]), 4)
        self.assertEqual(data["content_trust"], "untrusted")

    def test_dynamics(self):
        data = self.read(
            "wordstat.xmlriver.dynamics.get",
            {"phrase": "контекстная реклама", "period": "month", "start": "01.08.2026", "end": "30.11.2026"},
        )
        self.assertEqual(data["total"], 2150)

    def test_bad_date_format_rejected(self):
        self.call("get_action_knowledge", {"action_id": "wordstat.xmlriver.dynamics.get"})
        out = self.call(
            "execute_action",
            {
                "action_id": "wordstat.xmlriver.dynamics.get", "connection_id": None, "mode": "read",
                "input": {"phrase": "x", "period": "month", "start": "2026-08-01", "end": "30.11.2026"},
            },
        )
        self.assertEqual(out["error"]["code"], "invalid_input")


if __name__ == "__main__":
    unittest.main()
