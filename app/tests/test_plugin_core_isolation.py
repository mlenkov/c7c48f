"""Guard: source-specific pricing names must not leak into core handlers."""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class PluginCoreIsolationTest(unittest.TestCase):
    def test_handlers_has_no_wordstat_expected_cost_constant(self):
        text = (ROOT / "mais_mcp" / "handlers.py").read_text(encoding="utf-8")
        self.assertNotIn("WORDSTAT_EXPECTED_COST_RUB", text)

    def test_expected_cost_rub_contains_wordstat_keys(self):
        from billing.units import EXPECTED_COST_RUB

        self.assertEqual(
            EXPECTED_COST_RUB,
            {
                "wordstat.dynamics.get": 0.02,
                "wordstat.top_requests.get": 0.02,
                "wordstat.regions.distribution.get": 0.05,
            },
        )


if __name__ == "__main__":
    unittest.main()
