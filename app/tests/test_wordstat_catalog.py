"""Каталог Wordstat: все 11 действий из живого контракта Atlas."""

from __future__ import annotations

import os
import unittest

from auth.store import STORE
from catalog import loader
from mais_mcp import protocol
from tests.db_isolation import TemporaryDatabaseTest

ACTION_ARGS = {
    "wordstat.regions.tree.get": {},
    "wordstat.regions.resolve": {"name": "Москва"},
    "wordstat.regions.distribution.get": {"phrase": "доставка цветов", "region": "regions"},
    "wordstat.dynamics.get": {
        "phrase": "контекстная реклама", "period": "monthly",
        "from_date": "2026-01-01", "to_date": "2026-03-31",
    },
    "wordstat.top_requests.get": {"phrase": "доставка цветов", "num_phrases": 5},
    "wordstat.glossary.get": {"kind": "operation", "limit": 10, "offset": 0},
    "wordstat.capabilities.list": {},
    "wordstat.session.context": {"connectionOffset": 0},
}


class WordstatCatalogTest(TemporaryDatabaseTest, unittest.TestCase):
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
        result = self.call(
            "execute_action",
            {"action_id": action_id, "connection_id": None, "mode": "read", "input": arguments},
        )
        self.assertNotIn("error", result)
        self.assertTrue(result["evidence"]["source"])
        return result["result"]

    def test_top_queries_are_findable_by_russian_query(self):
        found = self.call("search_actions", {"query": "топ запросов"})
        ids = [a["action_id"] for a in found["actions"]]
        self.assertIn("wordstat.top_requests.get", ids)

    def test_catalog_has_all_wordstat_actions(self):
        ids = [a for a in loader.load_actions() if a.startswith("wordstat.")]
        self.assertEqual(len(ids), 14)
        for aid in ACTION_ARGS:
            self.assertIn(aid, ids)

    def test_all_static_actions_execute(self):
        for action_id, arguments in ACTION_ARGS.items():
            with self.subTest(action_id=action_id):
                self.read(action_id, arguments)

    def test_semantics_long_operation(self):
        submitted = self.read("wordstat.semantics.submit", {"phrases": ["контекстная реклама"]})
        request_id = submitted["request_id"]
        self.assertEqual(submitted["status"], "running")
        self.assertTrue(submitted["partial"])

        status = self.read("wordstat.semantics.get", {"request_id": request_id})
        self.assertIsNone(status["artifact"])
        self.assertIn("недоступен", status["message"])

        rows = self.read("wordstat.semantics.rows.get", {"request_id": request_id, "limit": 10})
        self.assertEqual(len(rows["rows"]), 1)
        self.assertEqual(rows["rows"][0]["kind"], "top_request")

        url = self.read("wordstat.semantics.download_url", {"request_id": request_id, "format": "sqlite.zip"})
        self.assertIn("sqlite.zip", url["url"])

    def test_input_schema_rejects_extra_field(self):
        self.call("get_action_knowledge", {"action_id": "wordstat.regions.tree.get"})
        result = self.call(
            "execute_action",
            {"action_id": "wordstat.regions.tree.get", "connection_id": None, "mode": "read", "input": {"unexpected": 1}},
        )
        self.assertEqual(result["error"]["code"], "invalid_input")

    def test_input_schema_rejects_too_many_regions(self):
        self.call("get_action_knowledge", {"action_id": "wordstat.regions.distribution.get"})
        result = self.call(
            "execute_action",
            {
                "action_id": "wordstat.regions.distribution.get", "connection_id": None, "mode": "read",
                "input": {"phrase": "x", "devices": ["all", "phone", "tablet", "desktop"]},
            },
        )
        self.assertEqual(result["error"]["code"], "invalid_input")
        self.assertIn("maxItems", str(result["error"]["details"]["violations"]))


if __name__ == "__main__":
    unittest.main()
