"""T-1.6(b) / D6: billing guard - paid-but-not-applied window is safely closed.

Negative tests: on parent they fail because reconciliation/state machine is
missing or activation failure rolls back the paid record.
"""

from __future__ import annotations

import threading
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from billing.payments import FakeProvider
from billing.service import (
    apply_payment,
    current_subscription,
    reconcile_payments,
)
from storage import db
from tests.db_isolation import TemporaryDatabaseTest

OWNER = "billing-guard-owner"
NOW = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)


def _payments(owner: str = OWNER) -> list[dict]:
    return [dict(row) for row in db.query(
        "SELECT * FROM payments WHERE owner=? ORDER BY rowid", (owner,)
    )]


class BillingGuardStateMachineTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_apply_payment_idempotent_by_payment_id(self):
        provider = FakeProvider()
        event = provider.make_event("pay-idem", OWNER, "start", 69000, "succeeded")
        # Simulate a callback that carries payment_id but a different external_id
        # shape is still resolved: second call uses same payment_id.
        first = apply_payment(event)
        second = apply_payment(dict(event, external_id="ext-other"))
        self.assertTrue(first["applied"])
        self.assertFalse(second["applied"])
        self.assertEqual(second["reason"], "duplicate")
        self.assertEqual(len(_payments()), 1)
        self.assertEqual(current_subscription(OWNER)["plan_code"], "start")

    def test_repeated_callback_no_double_credit(self):
        provider = FakeProvider()
        event = provider.make_event("pay-double", OWNER, "start", 69000, "succeeded")
        apply_payment(event)
        sub = current_subscription(OWNER)
        period_end = sub["period_end"]
        # Repeat same callback many times.
        for _ in range(5):
            r = apply_payment(event)
            self.assertFalse(r["applied"])
        sub2 = current_subscription(OWNER)
        self.assertEqual(sub2["period_end"], period_end)
        self.assertEqual(len(_payments()), 1)
        # No extra balance credit from repeated activation.
        acct = db.query_one("SELECT * FROM billing_accounts WHERE owner=?", (OWNER,))
        balance = int(acct["balance_rub"] or 0) if acct else 0
        self.assertEqual(balance, 0)


class BillingGuardPaidNotAppliedTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_activation_failure_keeps_paid_record_for_reconciliation(self):
        provider = FakeProvider()
        event = provider.make_event("pay-crash", OWNER, "start", 69000, "succeeded")
        with patch("billing.service.subscribe", side_effect=RuntimeError("boom")):
            result = apply_payment(event)
        self.assertFalse(result["applied"])
        self.assertEqual(result["reason"], "activation_failed")
        rows = _payments()
        self.assertEqual(len(rows), 1)
        # Money fact must remain (paid), not rolled back to pending/deleted.
        self.assertIn(rows[0]["status"], ("paid", "succeeded", "applied"))
        # But subscription must not be activated.
        self.assertEqual(current_subscription(OWNER)["plan_code"], "free")

    def test_reconciliation_applies_paid_but_not_applied_exactly_once(self):
        provider = FakeProvider()
        event = provider.make_event("pay-recon", OWNER, "start", 69000, "succeeded")

        real_subscribe = __import__("billing.service", fromlist=["subscribe"]).subscribe

        calls = {"n": 0}

        def flaky_subscribe(owner, plan_code, now=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("crash between paid and applied")
            return real_subscribe(owner, plan_code, now)

        with patch("billing.service.subscribe", side_effect=flaky_subscribe):
            result = apply_payment(event)
        self.assertEqual(result["reason"], "activation_failed")
        # paid record remains
        rows = _payments()
        self.assertEqual(len(rows), 1)
        self.assertIn(rows[0]["status"], ("paid", "succeeded"))
        self.assertEqual(current_subscription(OWNER)["plan_code"], "free")

        # Reconciliation closes the window.
        report = reconcile_payments(provider=provider, now=NOW)
        self.assertGreaterEqual(report.get("applied", 0) + report.get("repaired", 0), 1)
        self.assertEqual(current_subscription(OWNER)["plan_code"], "start")
        rows_after = _payments()
        self.assertEqual(len(rows_after), 1)
        self.assertIn(rows_after[0]["status"], ("applied", "succeeded"))

        # Second reconciliation is a no-op (exactly once).
        period_end = current_subscription(OWNER)["period_end"]
        report2 = reconcile_payments(provider=provider, now=NOW)
        self.assertEqual(report2.get("applied", 0), 0)
        self.assertEqual(current_subscription(OWNER)["period_end"], period_end)
        self.assertEqual(len(_payments()), 1)


class BillingGuardParallelApplyTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_two_parallel_apply_one_success_second_noop(self):
        provider = FakeProvider()
        event = provider.make_event("pay-par", OWNER, "pro", 129000, "succeeded")
        results = []
        errors = []
        barrier = threading.Barrier(2)

        def worker():
            try:
                barrier.wait(timeout=5)
                results.append(apply_payment(dict(event)))
            except Exception as e:  # pragma: no cover
                errors.append(e)

        t1 = threading.Thread(target=worker)
        t2 = threading.Thread(target=worker)
        t1.start(); t2.start()
        t1.join(timeout=10); t2.join(timeout=10)
        self.assertFalse(errors, errors)
        self.assertEqual(len(results), 2)
        applied = [r for r in results if r.get("applied")]
        not_applied = [r for r in results if not r.get("applied")]
        self.assertEqual(len(applied), 1)
        self.assertEqual(len(not_applied), 1)
        self.assertIn(not_applied[0].get("reason"), ("duplicate", "activation_failed"))
        # Single payment row, single activation effect.
        self.assertEqual(len(_payments()), 1)
        self.assertEqual(current_subscription(OWNER)["plan_code"], "pro")
