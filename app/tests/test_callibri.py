"""Callibri: новые read-действия, лиды и звонки."""

from __future__ import annotations

import os
import unittest

from auth.store import STORE
from mais_mcp import protocol
from tests.db_isolation import TemporaryDatabaseTest

CID = "d4e5f6a7-b8c9-4d0e-9f1a-2b3c4d5e6f70"
PERIOD = {"date_from": "2026-11-23", "date_to": "2026-11-29"}


class CallibriTest(TemporaryDatabaseTest, unittest.TestCase):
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
            {"action_id": action_id, "connection_id": CID, "mode": "read", "input": arguments},
        )
        self.assertNotIn("error", out)
        self.assertEqual(out["evidence"]["authority"], "local-fixture")
        return out

    def test_integration_exposes_callibri_connection(self):
        data = self.call("list_integrations", {})["integrations"]
        callibri = next(i for i in data if i["integration_id"] == "callibri")
        self.assertEqual(callibri["connections"][0]["connection_id"], CID)

    def test_calls_and_leads(self):
        calls = self.read("callibri.calls.list", PERIOD)
        self.assertEqual(calls["result"]["total"], 5)
        self.assertEqual(calls["result"]["content_trust"], "untrusted")

        leads = self.read("callibri.leads.list", PERIOD)
        self.assertEqual(leads["result"]["total"], 3)
        self.assertTrue(all(r["is_lid"] for r in leads["result"]["items"]))

    def test_pagination(self):
        page = self.read("callibri.calls.list", {**PERIOD, "limit": 2, "offset": 0})
        self.assertEqual(len(page["result"]["items"]), 2)
        self.assertEqual(page["result"]["next_offset"], 2)
        self.assertTrue(page["result"]["partial"])

    def test_foreign_connection_rejected(self):
        self.call("get_action_knowledge", {"action_id": "callibri.calls.list"})
        out = self.call(
            "execute_action",
            {
                "action_id": "callibri.calls.list",
                "connection_id": "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071",
                "mode": "read",
                "input": PERIOD,
            },
        )
        self.assertEqual(out["error"]["code"], "source_mismatch")


if __name__ == "__main__":
    unittest.main()
