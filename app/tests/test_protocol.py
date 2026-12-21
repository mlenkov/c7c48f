"""P1 gate: 4 инструмента, валидаторы, ошибки, владелец connection_id."""

from __future__ import annotations

import os
import unittest
import uuid
from unittest.mock import patch

from auth.store import STORE
from mais_mcp import protocol
from mais_mcp.tools import TOOL_DEFINITIONS
from tests.db_isolation import TemporaryDatabaseTest


FAKE_ACTION = {
    "action_id": "direct.campaigns.list",
    "integration_id": "direct",
    "summary": "Список кампаний",
    "modes": ["read", "execute"],
    "provider": {"adapter": "fixture", "method": "campaigns_list"},
    "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
}


class ProtocolTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        os.environ["MAIS_MCP_OWNER"] = "demo-owner"
        STORE._knowledge.clear()

    @staticmethod
    def call(name: str, arguments: dict) -> dict:
        return protocol.dispatch(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
        )

    @staticmethod
    def structured(response: dict) -> dict:
        return response["result"]["structuredContent"]

    def test_initialize(self):
        r = protocol.dispatch(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
            }
        )
        self.assertEqual(r["result"]["serverInfo"]["name"], "mais-mcp")
        self.assertIn("tools", r["result"]["capabilities"])

    def test_tools_list_exactly_four(self):
        r = protocol.dispatch({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = r["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], [t["name"] for t in TOOL_DEFINITIONS])
        self.assertEqual(len(tools), 4)
        self.assertEqual(
            {t["name"] for t in tools},
            {"list_integrations", "search_actions", "get_action_knowledge", "execute_action"},
        )
        for t in tools:
            self.assertFalse(t["inputSchema"]["additionalProperties"])
            self.assertIn("annotations", t)
            self.assertIn("readOnlyHint", t["annotations"])
            self.assertIn("outputSchema", t)

    def test_dispatch_uses_explicit_owner_over_env(self):
        from unittest.mock import patch

        from mais_mcp import protocol

        seen = {}

        def fake(arguments, ctx):
            seen.update(ctx)
            return {"ok": True}

        payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": "list_integrations", "arguments": {}}}
        with patch.dict(protocol.HANDLERS, {"list_integrations": fake}), \
                patch.object(protocol, "current_owner", return_value="env-owner"):
            protocol.dispatch(payload, owner="token-owner")
        self.assertEqual(seen["owner"], "token-owner")

    def test_list_integrations(self):
        data = self.structured(self.call("list_integrations", {}))
        codes = [s["integration_id"] for s in data["integrations"]]
        self.assertEqual(codes, ["direct", "direct2", "metrica", "wordstat", "callibri", "disk", "audience", "max", "vk_ads", "appmetrica", "mediametrica", "webmaster", "tovary", "market", "spravochnik"])
        by_id = {s["integration_id"]: s for s in data["integrations"]}
        wordstat = by_id["wordstat"]
        self.assertIsNone(wordstat["connection_id"])
        self.assertFalse(wordstat["requires_connection"])
        direct = by_id["direct"]
        self.assertEqual(direct["connections"][0]["connection_id"], "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071")
        self.assertTrue(data["evidence"]["source"])

    def test_search_actions_returns_action_ids(self):
        data = self.structured(self.call("search_actions", {"query": "campaigns"}))
        ids = [a["action_id"] for a in data["actions"]]
        self.assertIn("direct.campaigns.list", ids)
        self.assertIn("evidence", data)

    def test_search_actions_extra_field_rejected(self):
        r = self.call("search_actions", {"query": "x", "unexpected": 1})
        self.assertTrue(r["result"]["isError"])
        err = r["result"]["structuredContent"]["error"]
        self.assertEqual(err["code"], "invalid_input")
        self.assertIn("unexpected field", str(err["details"]["violations"]))

    def test_unknown_tool(self):
        r = protocol.dispatch(
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "execute_sql", "arguments": {}}}
        )
        self.assertTrue(r["result"]["isError"])
        self.assertEqual(r["result"]["structuredContent"]["error"]["code"], "tool_not_found")

    def test_unknown_mode(self):
        r = self.call(
            "execute_action",
            {"action_id": "direct.campaigns.list", "connection_id": None, "mode": "delete"},
        )
        err = r["result"]["structuredContent"]["error"]
        self.assertEqual(err["code"], "invalid_input")
        self.assertIn("Unknown execute_action mode", err["message"])

    def test_read_mode_rejects_confirmation(self):
        r = self.call(
            "execute_action",
            {
                "action_id": "direct.campaigns.list",
                "connection_id": None,
                "mode": "read",
                "confirmation": {"mode": "agent_chat_confirmed", "confirmed": True, "summary_hash": "0"*64},
            },
        )
        err = r["result"]["structuredContent"]["error"]
        self.assertEqual(err["code"], "invalid_input")
        self.assertEqual(err["details"]["unexpected_fields"], ["confirmation"])

    def test_foreign_connection_rejected_before_action_lookup(self):
        r = self.call(
            "execute_action",
            {"action_id": "direct.campaigns.list", "connection_id": "b2c3d4e5-f6a7-4b89-9cde-2345678901ef", "mode": "read"},
        )
        err = r["result"]["structuredContent"]["error"]
        self.assertEqual(err["code"], "forbidden")

    def test_knowledge_card_has_atlas_fields(self):
        data = self.structured(self.call("get_action_knowledge", {"action_id": "direct.campaigns.list"}))
        for key in ("usage_rules", "confirmation_rules", "permissions", "input_schema", "output_schema"):
            self.assertIn(key, data)
        self.assertFalse(data["permissions"]["knowledge_grants_access"])

    def test_list_integrations_context_and_partial(self):
        data = self.structured(self.call("list_integrations", {"include_context": True}))
        self.assertIn("context", data)
        for integration in data["integrations"]:
            self.assertIn("partial", integration)

    def test_unknown_action_predictable(self):
        r = self.call("get_action_knowledge", {"action_id": "no.such.action"})
        err = r["result"]["structuredContent"]["error"]
        self.assertEqual(err["code"], "unknown_action")

    @patch("mais_mcp.handlers.loader.load_actions", return_value={"direct.campaigns.list": FAKE_ACTION})
    def test_knowledge_gate_and_write_disabled(self, _mock):
        r = self.call(
            "execute_action",
            {"action_id": "direct.campaigns.list", "connection_id": "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071", "mode": "read"},
        )
        self.assertEqual(r["result"]["structuredContent"]["error"]["code"], "knowledge_required")

        self.call("get_action_knowledge", {"action_id": "direct.campaigns.list"})
        r = self.call(
            "execute_action",
            {"action_id": "direct.campaigns.list", "connection_id": "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071", "mode": "read"},
        )
        self.assertEqual(r["result"]["structuredContent"]["mode"], "read")
        self.assertTrue(r["result"]["structuredContent"]["result"]["items"])
        r = self.call(
            "execute_action",
            {
                "action_id": "direct.campaigns.list",
                "connection_id": "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071",
                "mode": "execute",
                "intent_id": str(uuid.uuid4()),
                "confirmation": {"mode": "agent_chat_confirmed", "confirmed": True, "summary_hash": "0"*64},
            },
        )
        self.assertEqual(r["result"]["structuredContent"]["error"]["code"], "write_disabled")


if __name__ == "__main__":
    unittest.main()
