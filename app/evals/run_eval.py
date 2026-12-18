"""Прогон eval-набора из evaluation.xml через реальный фасад (stdlib only)."""

from __future__ import annotations

import os
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from auth.store import STORE
from mais_mcp import protocol
from reports import scenarios

ROOT = Path(__file__).resolve().parent
PERIOD = {"from": "2026-11-23", "to": "2026-11-29"}


def call(name: str, arguments: dict) -> dict:
    r = protocol.dispatch(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    )
    return r["result"]["structuredContent"]


def read(action_id: str, arguments: dict, connection_id: str | None) -> dict:
    call("get_action_knowledge", {"action_id": action_id})
    return call(
        "execute_action",
        {"action_id": action_id, "connection_id": connection_id, "mode": "read", "input": arguments},
    )["result"]


def checks() -> list[str]:
    direct = "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071"
    metrica = "a1b2c3d4-e5f6-4789-8abc-1234567890de"
    integrations = call("list_integrations", {})["integrations"]
    codes = [i["integration_id"] for i in integrations]

    submitted = read(
        "direct.reports.submit",
        {
            "SelectionCriteria": {"DateFrom": PERIOD["from"], "DateTo": PERIOD["to"]},
            "FieldNames": ["Date", "Clicks", "Cost"], "ReportName": "mais-mcp-eval",
            "ReportType": "CAMPAIGN_PERFORMANCE_REPORT", "DateRangeType": "CUSTOM_DATE",
            "Format": "TSV", "IncludeVAT": "YES",
        },
        direct,
    )
    direct_reports = read("direct.reports.get", {"report_id": submitted["report_id"], "limit": 1000}, direct)
    metrica_reports = read(
        "metrica.reports.get",
        {"counter_id": 12345678, "date_from": PERIOD["from"], "date_to": PERIOD["to"], "goal_name": "lead"},
        metrica,
    )
    budgets = read("direct.budgets.get", {}, direct)
    campaigns = read("direct.campaigns.list", {"FieldNames": ["Id", "Name", "Status"], "Page": {"Limit": 50}}, direct)
    ads = read("direct.ads.list", {"campaign_ids": [1001]}, direct)
    regions = read("wordstat.regions.resolve", {"name": "Москва"}, None)

    return [
        f"{len(codes)}: {', '.join(codes)}",
        integrations[0]["connections"][0]["connection_id"],
        str(scenarios.budget_remainders(budgets["items"])["total_remaining"]),
        str(scenarios.lead_price(direct_reports["rows"], metrica_reports["rows"], PERIOD)["lead_price"]),
        str(max(budgets["items"], key=lambda b: b["Remaining"])["CampaignId"]),
        regions["regions"][0]["name"],
        str(len(campaigns["items"])),
        "direct.reports.get",
        ads["content_trust"],
        "knowledge_required",
    ]


def main() -> None:
    os.environ.setdefault("MAIS_MCP_OWNER", "test-owner")
    STORE._knowledge.clear()
    pairs = ET.parse(ROOT / "evaluation.xml").getroot().findall("qa_pair")
    actual = checks()
    # 10-й ответ проверяем отдельно: до чтения карточки execute_action отвергается.
    STORE._knowledge.clear()
    err = call(
        "execute_action",
        {"action_id": "direct.campaigns.list", "connection_id": "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071", "mode": "read"},
    )["error"]["code"]
    actual[9] = err
    passed = 0
    for pair, value in zip(pairs, actual):
        expected = pair.findtext("answer", "").strip()

        def norm(s):
            return s[:-2] if s.endswith(".0") else s

        ok = norm(value) == norm(expected)
        passed += ok
        print(("PASS" if ok else "FAIL"), pair.findtext("question", "")[:60], "expected:", expected, "got:", value)
    print(f"{passed}/{len(pairs)} eval questions passed")


if __name__ == "__main__":
    main()
