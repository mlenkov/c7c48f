"""T-2.5/T-2.6: jsonschema validator + search_actions discovery (negative on parent)."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from mais_mcp import protocol
from mais_mcp.validators import validate_schema


class ValidatorJsonSchemaTest(unittest.TestCase):
    def test_bool_true_rejected_for_enum_one(self):
        # Gate: True against enum [1] must be refused (bool is not integer in JSON Schema).
        errors = validate_schema({"enum": [1]}, True)
        self.assertTrue(errors, "True must not be accepted for enum [1]")

    def test_depth_limit_rejects_deep_nesting(self):
        schema = {"type": "object", "properties": {}}
        value = current = {}
        for i in range(60):
            nxt = {}
            current[f"k{i}"] = nxt
            current = nxt
        errors = validate_schema(schema, value)
        self.assertTrue(errors)
        self.assertTrue(any("depth" in e.lower() for e in errors))


class SearchActionsDiscoveryTest(unittest.TestCase):
    def setUp(self):
        self.old_env = {k: os.environ.get(k) for k in (
            "MAIS_MCP_DB_PATH", "MAIS_MCP_SKIP_LEGACY", "MAIS_MCP_OWNER",
            "MAIS_MCP_WORDSTAT_BACKEND")}
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["MAIS_MCP_DB_PATH"] = str(Path(self.tmp.name) / "t25.sqlite3")
        os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
        os.environ["MAIS_MCP_OWNER"] = "t25.owner"
        os.environ.pop("MAIS_MCP_WORDSTAT_BACKEND", None)
        from auth.store import STORE

        STORE._knowledge.clear()

    def tearDown(self):
        for key, value in self.old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    @staticmethod
    def call(name: str, arguments: dict) -> dict:
        response = protocol.dispatch(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": name, "arguments": arguments}}
        )
        return response["result"]["structuredContent"]

    def test_alias_query_finds_action(self):
        # Gate: query by alias finds action (alias not present in action_id/summary).
        data = self.call("search_actions", {"query": "рекламные кампании"})
        ids = [a["action_id"] for a in data["actions"]]
        self.assertIn("direct.campaigns.list", ids)

    def test_xmlriver_hidden_when_off_flag(self):
        data = self.call("search_actions", {"query": "xmlriver"})
        ids = [a["action_id"] for a in data["actions"]]
        self.assertFalse(any(i.startswith("wordstat.xmlriver.") for i in ids))
