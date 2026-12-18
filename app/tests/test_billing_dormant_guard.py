"""T-1.6b dormant guard: billing routes blocked when billing flag is off.

Negative tests: on parent the callback is not gated by MAIS_MCP_BILLING_ENABLED
and silent exceptions in billing.service swallow tracebacks.
"""

from __future__ import annotations

import io
import os
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from billing.alfabank import AlfaBankProvider
from billing.payments import FakeProvider
from billing.service import apply_payment
from tests.db_isolation import TemporaryDatabaseTest
from tests.test_billing_payments import ALFA_ENV, CALLBACK, FakeResponse, register
from webapp import create_app

OWNER = "dormant-guard-owner"
NOW = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)


def _payments() -> list[dict]:
    from storage import db

    return [dict(row) for row in db.query("SELECT * FROM payments ORDER BY rowid")]


class BillingDormantCallbackGuardTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.app = create_app()
        self.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        self.client = self.app.test_client()

    def test_post_payment_callback_returns_503_without_db_write_when_billing_disabled(self):
        # Provider is configured and a pending payment exists, but the billing
        # feature flag is off: the dormant guard must block the route before any
        # payment status change / DB side effect.
        provider = AlfaBankProvider.from_env_with(ALFA_ENV)
        register(provider)
        before = _payments()
        self.assertEqual(len(before), 1)
        self.assertEqual(before[0]["status"], "pending")

        env = dict(ALFA_ENV, MAIS_MCP_BILLING_ENABLED="false")
        with patch.dict(os.environ, env, clear=False):
            with patch("urllib.request.urlopen", side_effect=AssertionError("network call")):
                response = self.client.post(CALLBACK, json={"orderId": "order-1"})

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.get_json().get("status"), "disabled")

        after = _payments()
        self.assertEqual(after, before)
        self.assertEqual(after[0]["status"], "pending")
        # No subscription side effect.
        from billing.service import current_subscription

        self.assertEqual(current_subscription(OWNER)["plan_code"], "free")


class BillingServiceExceptionLoggingTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_activation_failure_is_logged_not_swallowed(self):
        provider = FakeProvider()
        event = provider.make_event("pay-log-1", OWNER, "start", 69000, "succeeded")

        with self.assertLogs("billing.service", level="ERROR") as logs:
            with patch("billing.service.subscribe", side_effect=RuntimeError("boom")):
                result = apply_payment(event)

        self.assertFalse(result["applied"])
        self.assertEqual(result["reason"], "activation_failed")
        joined = "\n".join(logs.output)
        self.assertIn("subscription activation failed", joined)
        self.assertIn("boom", joined)

    def test_repair_activation_failure_is_logged_not_swallowed(self):
        from storage import db

        provider = FakeProvider()
        event = provider.make_event("pay-log-2", OWNER, "start", 69000, "succeeded")
        # Seed a succeeded payment row directly so apply_payment takes the
        # repair/idempotent branch (existing succeeded).
        db.execute(
            """
            INSERT INTO payments
                (payment_id, owner, plan_code, amount_rub, status, provider, external_id, kind, created_at, paid_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("pay-log-2", OWNER, "start", 69000, "succeeded", "fake", "ext-pay-log-2", "subscription",
             "2026-12-05T10:00:00Z", "2026-12-05T10:00:00Z"),
        )

        with self.assertLogs("billing.service", level="ERROR") as logs:
            with patch("billing.service._repair_activation", side_effect=RuntimeError("repair-boom")):
                result = apply_payment(event)

        self.assertFalse(result["applied"])
        self.assertEqual(result["reason"], "activation_failed")
        joined = "\n".join(logs.output)
        self.assertIn("repair activation failed", joined)
        self.assertIn("repair-boom", joined)


if __name__ == "__main__":
    unittest.main()
