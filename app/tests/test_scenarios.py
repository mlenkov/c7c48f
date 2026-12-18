"""P2 gate: три сквозных сценария через полную цепочку 4 инструментов."""

from __future__ import annotations

import os
import unittest

from mais_mcp import protocol
from reports import scenarios
from tests.db_isolation import TemporaryDatabaseTest

PERIOD = {"from": "2026-11-23", "to": "2026-11-29"}


class ScenarioTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        os.environ["MAIS_MCP_OWNER"] = "demo-owner"

    @staticmethod
    def call(name: str, arguments: dict) -> dict:
        r = protocol.dispatch(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
        )
        return r["result"]["structuredContent"]

    def chain(self, action_id: str, arguments: dict, connection_id: str | None) -> dict:
        if action_id == "direct.reports.get" and "report_id" not in arguments:
            submitted = self.chain(
                "direct.reports.submit",
                {
                    "SelectionCriteria": {"DateFrom": arguments["date_from"], "DateTo": arguments["date_to"]},
                    "FieldNames": ["Date", "Clicks", "Cost"],
                    "ReportName": "mais-mcp-weekly",
                    "ReportType": "CAMPAIGN_PERFORMANCE_REPORT",
                    "DateRangeType": "CUSTOM_DATE",
                    "Format": "TSV",
                    "IncludeVAT": "YES",
                },
                connection_id,
            )
            arguments = {"report_id": submitted["report_id"], "limit": 1000}
        # 1. search_actions → action_id
        found = self.call("search_actions", {"query": action_id.split(".")[1].replace("_", " ")})
        self.assertIn(action_id, [a["action_id"] for a in found["actions"]])
        # 2. get_action_knowledge → карточка
        knowledge = self.call("get_action_knowledge", {"action_id": action_id})
        self.assertEqual(knowledge["action_id"], action_id)
        self.assertTrue(knowledge["input_schema"])
        # 3. execute_action(mode=read)
        executed = self.call(
            "execute_action",
            {
                "action_id": action_id,
                "connection_id": connection_id,
                "mode": "read",
                "input": arguments,
            },
        )
        self.assertTrue(executed["evidence"]["source"])
        self.assertIsNotNone(executed["result"])
        return executed["result"]

    def test_weekly_report(self):
        direct = self.chain(
            "direct.reports.get", {"date_from": PERIOD["from"], "date_to": PERIOD["to"]}, "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071"
        )
        metrica = self.chain(
            "metrica.reports.get",
            {"counter_id": 12345678, "date_from": PERIOD["from"], "date_to": PERIOD["to"], "goal_name": "lead"},
            "a1b2c3d4-e5f6-4789-8abc-1234567890de",
        )
        report = scenarios.weekly_report(direct["rows"], metrica["rows"], PERIOD)
        self.assertEqual(report["cost"], 35000.0)
        self.assertEqual(report["clicks"], 266.0)
        self.assertEqual(report["visits"], 3500.0)
        self.assertEqual(report["leads"], 35.0)
        self.assertTrue(report["limitations"])

    def test_lead_price(self):
        direct = self.chain(
            "direct.reports.get", {"date_from": PERIOD["from"], "date_to": PERIOD["to"]}, "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071"
        )
        metrica = self.chain(
            "metrica.reports.get",
            {"counter_id": 12345678, "date_from": PERIOD["from"], "date_to": PERIOD["to"], "goal_name": "lead"},
            "a1b2c3d4-e5f6-4789-8abc-1234567890de",
        )
        report = scenarios.lead_price(direct["rows"], metrica["rows"], PERIOD)
        self.assertEqual(report["cost"], 35000.0)
        self.assertEqual(report["leads"], 35.0)
        self.assertEqual(report["lead_price"], 1000.0)
        self.assertIn("UQ-05", str(report["limitations"]))

    def test_budget_remainders(self):
        budgets = self.chain("direct.budgets.get", {}, "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071")
        report = scenarios.budget_remainders(budgets["items"])
        self.assertEqual(report["total_remaining"], 259000.0)
        self.assertEqual(len(report["items"]), 3)

    def test_wordstat_accountless(self):
        tree = self.chain("wordstat.regions.tree.get", {}, None)
        self.assertIn("213", tree["regions"])
        resolved = self.chain("wordstat.regions.resolve", {"name": "Москва"}, None)
        self.assertEqual(resolved["regions"][0]["region_id"], "213")

    def test_foreign_connection_rejected_on_known_action(self):
        r = protocol.dispatch(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "execute_action",
                    "arguments": {
                        "action_id": "direct.campaigns.list",
                        "connection_id": "b2c3d4e5-f6a7-4b89-9cde-2345678901ef",
                        "mode": "read",
                        "input": {},
                    },
                },
            }
        )
        self.assertEqual(r["result"]["structuredContent"]["error"]["code"], "forbidden")


if __name__ == "__main__":
    unittest.main()
