"""Task 1 gate: каталог тарифов и стоимость действий в units."""

from __future__ import annotations

import unittest

from billing.plans import PLANS, get_plan, PLAN_FREE
from billing.units import units_for


class PlansTest(unittest.TestCase):
    def test_free_exists_and_is_free(self):
        free = get_plan(PLAN_FREE)
        self.assertEqual(free["price_rub"], 0)
        self.assertGreater(free["daily_units"], 0)

    def test_limits_ascend(self):
        paid = [p for p in PLANS.values() if p["price_rub"] > 0]
        self.assertEqual(len(paid), 3)
        self.assertLess(paid[0]["daily_units"], paid[1]["daily_units"])

    def test_units_by_action(self):
        self.assertEqual(units_for("direct.campaigns.list"), 1)
        self.assertEqual(units_for("direct.reports.get"), 5)
        self.assertEqual(units_for("execute_action", "status"), 0)


class PlansCatalogTest(unittest.TestCase):
    """Точные цены и лимиты утверждённой тарифной сетки."""

    def test_catalog_shape(self):
        self.assertEqual(len(PLANS), 4)
        self.assertEqual(
            set(PLANS),
            {"free", "start", "pro", "agency"},
        )
        for code, plan in PLANS.items():
            self.assertEqual(plan["code"], code)
            self.assertEqual(
                set(plan),
                {
                    "code",
                    "name",
                    "price_rub",
                    "period_days",
                    "daily_units",
                    "weekly_units",
                    "monthly_units",
                    "features",
                    "active",
                },
            )
            self.assertIsInstance(plan["name"], str)
            self.assertTrue(plan["name"])
            self.assertIsInstance(plan["price_rub"], int)
            self.assertTrue(plan["active"])
            self.assertTrue(plan["features"])

    def test_exact_prices_and_limits(self):
        expected = {
            "free": ("Free", 0, (20, None, None)),
            "start": ("Старт", 690, (100, 400, 1200)),
            "pro": ("Про", 1290, (300, 1200, 4000)),
            "agency": ("Агентство", 2990, (1000, 4000, 15000)),
        }
        for code, (name, price, units) in expected.items():
            plan = get_plan(code)
            self.assertEqual(plan["name"], name)
            self.assertEqual(plan["price_rub"], price)
            self.assertEqual(
                (plan["daily_units"], plan["weekly_units"], plan["monthly_units"]),
                units,
            )

    def test_paid_plans_are_monthly(self):
        self.assertIsNone(get_plan("free")["period_days"])
        for code in ("start", "pro", "agency"):
            self.assertEqual(get_plan(code)["period_days"], 30)

    def test_unlimited_integrations_marker_on_every_plan(self):
        for plan in PLANS.values():
            self.assertIn("unlimited_integrations", plan["features"])

    def test_unknown_plan_raises(self):
        with self.assertRaises(KeyError):
            get_plan("enterprise")

    def test_get_plan_returns_catalog_copy(self):
        plan = get_plan("start")
        plan["daily_units"] = 99999
        self.assertEqual(get_plan("start")["daily_units"], 100)


class UnitsTest(unittest.TestCase):
    def test_heavy_actions(self):
        for action_id in ("direct.reports.get", "direct.reports.submit", "metrica.reports.get"):
            self.assertEqual(units_for(action_id), 5)
        for action_id in (
            "callibri.calls.list",
            "callibri.leads.list",
            "wordstat.dynamics.get",
            "wordstat.regions.distribution.get",
        ):
            self.assertEqual(units_for(action_id), 2)
        for action_id in (
            "wordstat.semantics.get",
            "wordstat.semantics.rows.get",
            "wordstat.semantics.submit",
            "wordstat.semantics.download_url",
        ):
            self.assertEqual(units_for(action_id), 5)

    def test_simple_read_costs_one_unit(self):
        for action_id in (
            "direct.campaigns.list",
            "metrica.counters.list",
            "wordstat.regions.tree.get",
        ):
            self.assertEqual(units_for(action_id), 1)

    def test_modes_without_cost(self):
        for mode in ("status", "reconcile"):
            self.assertEqual(units_for("execute_action", mode), 0)
            self.assertEqual(units_for("direct.reports.get", mode), 0)

    def test_write_modes_cost_five(self):
        for mode in ("prepare", "execute"):
            self.assertEqual(units_for("execute_action", mode), 5)
            self.assertEqual(units_for("direct.reports.get", mode), 5)

    def test_explicit_action_entry_wins_over_mode(self):
        self.assertEqual(units_for("direct.reports.get", "read"), 5)

    def test_unknown_mode_defaults_to_one(self):
        self.assertEqual(units_for("execute_action", "preview"), 1)
        self.assertEqual(units_for("execute_action"), 1)


if __name__ == "__main__":
    unittest.main()
