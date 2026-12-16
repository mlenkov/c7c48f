"""Task 11: уведомления о лимитах, чеки об оплате и HTML-квитанция.

Уведомления живут только в SQLite (`notifications`) и показываются баннером
на `/billing`; email/Telegram в этой волне нет. Баннер не помечает записи
прочитанными при GET — для этого есть отдельный POST.
"""

from __future__ import annotations

import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from billing.notifications import (
    limit_warning,
    mark_read,
    notifications,
    payment_receipt,
    renewal_due,
    unread,
)
from billing.payments import FakeProvider
from billing.service import apply_payment, check_limits, subscribe
from storage import db
from tests.db_isolation import TemporaryDatabaseTest
from webapp import create_app


def add_usage(owner: str, action_id: str, units: int, when: datetime | None = None):
    """Вставить usage-событие с контролируемым временем (UTC)."""
    moment = when or datetime.now(timezone.utc)
    stamp = moment.replace(microsecond=0).isoformat().replace("+00:00", "Z")
    db.execute(
        "INSERT INTO usage_events(owner,at,action_id,source,units,cost_rub,outcome)"
        " VALUES(?,?,?,?,?,?,?)",
        (owner, stamp, action_id, action_id.split(".")[0], units, 0.0, "ok"),
    )


def add_payment(owner: str, payment_id: str, plan_code: str = "start",
                amount_kopecks: int = 69000, status: str = "succeeded",
                when: datetime | None = None):
    moment = when or datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
    stamp = moment.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )
    db.execute(
        "INSERT INTO payments(payment_id,owner,provider,amount_rub,status,kind,"
        "plan_code,external_id,created_at,paid_at,raw_sha256)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (payment_id, owner, "fake", amount_kopecks, status, "subscription",
         plan_code, "ext-" + payment_id, stamp, stamp, "raw-" + payment_id),
    )


def titles(owner: str) -> list[str]:
    return [row["title"] for row in notifications(owner)]


class LimitWarningTest(TemporaryDatabaseTest, unittest.TestCase):
    OWNER = "notify-owner"

    def test_warning_at_80_percent(self):
        created = limit_warning(self.OWNER, "daily", 16, 20)
        self.assertIsNotNone(created)
        self.assertIn("80", created["title"])
        rows = notifications(self.OWNER)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["kind"].startswith("limit_warning"))
        self.assertIsNone(rows[0]["read_at"])

    def test_warning_at_100_percent(self):
        limit_warning(self.OWNER, "daily", 16, 20)
        created = limit_warning(self.OWNER, "daily", 20, 20)
        self.assertIsNotNone(created)
        self.assertIn("100", created["title"])
        found = titles(self.OWNER)
        self.assertTrue(any("80" in title for title in found))
        self.assertTrue(any("100" in title for title in found))

    def test_100_percent_without_prior_80_writes_both_milestones(self):
        limit_warning(self.OWNER, "daily", 25, 20)
        found = titles(self.OWNER)
        self.assertEqual(len(found), 2)
        self.assertTrue(any("80" in title for title in found))
        self.assertTrue(any("100" in title for title in found))

    def test_same_day_is_deduplicated(self):
        for _ in range(3):
            limit_warning(self.OWNER, "daily", 16, 20)
        self.assertEqual(len(notifications(self.OWNER)), 1)

    def test_windows_and_thresholds_are_separate(self):
        limit_warning(self.OWNER, "daily", 16, 20)
        limit_warning(self.OWNER, "weekly", 16, 20)
        limit_warning(self.OWNER, "daily", 20, 20)
        self.assertEqual(len(notifications(self.OWNER)), 3)

    def test_new_day_writes_again(self):
        day = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
        limit_warning(self.OWNER, "daily", 16, 20, now=day)
        limit_warning(self.OWNER, "daily", 16, 20, now=day + timedelta(days=1))
        self.assertEqual(len(notifications(self.OWNER)), 2)

    def test_msk_midnight_boundary_writes_again(self):
        # 23:00 MSK и 01:00 MSK следующих суток — разные дни MSK.
        late = datetime(2026, 12, 5, 20, 0, tzinfo=timezone.utc)   # 23:00 MSK
        early = datetime(2026, 12, 5, 22, 0, tzinfo=timezone.utc)  # 01:00 MSK 6 дек
        limit_warning(self.OWNER, "daily", 16, 20, now=late)
        limit_warning(self.OWNER, "daily", 16, 20, now=early)
        self.assertEqual(len(notifications(self.OWNER)), 2)

    def test_msk_day_dedup_across_utc_midnight(self):
        # Обе точки — 5 декабря по MSK, хотя UTC-даты разные (4 и 5 дек).
        before_utc_midnight = datetime(2026, 12, 4, 21, 30, tzinfo=timezone.utc)
        after_utc_midnight = datetime(2026, 12, 5, 20, 30, tzinfo=timezone.utc)
        limit_warning(self.OWNER, "daily", 16, 20, now=before_utc_midnight)
        limit_warning(self.OWNER, "daily", 16, 20, now=after_utc_midnight)
        self.assertEqual(len(notifications(self.OWNER)), 1)

    def test_repeated_call_at_80_percent_skips_insert(self):
        limit_warning(self.OWNER, "daily", 16, 20)
        real_execute = db.execute
        calls = []

        def spy(sql, params=()):
            calls.append(sql)
            return real_execute(sql, params)

        with patch("billing.notifications.db.execute", side_effect=spy):
            self.assertIsNone(limit_warning(self.OWNER, "daily", 16, 20))
        # Предварительный SELECT нашёл запись — INSERT не выполнялся.
        self.assertEqual(calls, [])

    def test_no_warning_below_80_percent(self):
        self.assertIsNone(limit_warning(self.OWNER, "daily", 15, 20))
        self.assertEqual(notifications(self.OWNER), [])

    def test_invalid_limit_is_ignored(self):
        self.assertIsNone(limit_warning(self.OWNER, "daily", 5, 0))
        self.assertIsNone(limit_warning(self.OWNER, "daily", 5, None))

    def test_unknown_window_is_rejected(self):
        with self.assertRaises(ValueError):
            limit_warning(self.OWNER, "yearly", 10, 10)

    def test_owner_is_required(self):
        with self.assertRaises(ValueError):
            limit_warning("", "daily", 16, 20)


class LimitWarningFromCheckLimitsTest(TemporaryDatabaseTest, unittest.TestCase):
    """check_limits пишет предупреждение только при включённом биллинге."""

    OWNER = "limits-notify-owner"

    def setUp(self):
        super().setUp()
        self._env = patch.dict(os.environ, {"MAIS_MCP_BILLING_ENABLED": "true"})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        super().tearDown()

    def test_allowed_at_80_percent_writes_one_warning(self):
        add_usage(self.OWNER, "direct.campaigns.list", 16)
        for _ in range(2):
            result = check_limits(self.OWNER, "direct.campaigns.list")
            self.assertTrue(result["allowed"])
        self.assertEqual(len(notifications(self.OWNER)), 1)
        self.assertIn("80", titles(self.OWNER)[0])

    def test_allowed_below_80_percent_writes_nothing(self):
        add_usage(self.OWNER, "direct.campaigns.list", 15)
        result = check_limits(self.OWNER, "direct.campaigns.list")
        self.assertTrue(result["allowed"])
        self.assertEqual(notifications(self.OWNER), [])

    def test_blocked_limit_writes_100_percent_warning(self):
        add_usage(self.OWNER, "direct.campaigns.list", 20)
        result = check_limits(self.OWNER, "direct.campaigns.list")
        self.assertFalse(result["allowed"])
        found = titles(self.OWNER)
        self.assertTrue(any("100" in title for title in found))
        self.assertTrue(any("80" in title for title in found))

    def test_blocked_call_notifies_would_be_usage(self):
        # used=17, вызов на 5 units не проходит в лимит 20. Уведомление
        # должно отражать расход «было бы 22 → 100%», а не текущие 85%.
        add_usage(self.OWNER, "direct.campaigns.list", 17)
        with patch("billing.service.units_for", return_value=5):
            result = check_limits(self.OWNER, "direct.campaigns.list")
        self.assertFalse(result["allowed"])
        self.assertEqual(result["used"], 17)
        found = titles(self.OWNER)
        self.assertTrue(any("100" in title for title in found), found)

    def test_flag_off_writes_nothing(self):
        add_usage(self.OWNER, "direct.campaigns.list", 20)
        with patch.dict(os.environ, {"MAIS_MCP_BILLING_ENABLED": "false"}):
            result = check_limits(self.OWNER, "direct.campaigns.list")
        self.assertFalse(result["allowed"])
        self.assertEqual(notifications(self.OWNER), [])

    def test_plan_required_writes_nothing(self):
        # Free не включает записи: отказ по тарифу не связан с окном units.
        result = check_limits(self.OWNER, "direct.changes.prepare", "prepare")
        self.assertEqual(result.get("reason"), "plan_required")
        self.assertEqual(notifications(self.OWNER), [])


class RenewalDueTest(TemporaryDatabaseTest, unittest.TestCase):
    OWNER = "renewal-owner"
    NOW = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)

    def subscription(self, **overrides) -> dict:
        data = {
            "subscription_id": "sub-renewal",
            "plan_code": "start",
            "status": "active",
            "period_end": "2026-12-07T10:00:00Z",
        }
        data.update(overrides)
        return data

    def test_notices_when_period_ends_within_three_days(self):
        created = renewal_due(self.OWNER, self.subscription(), now=self.NOW)
        self.assertIsNotNone(created)
        self.assertTrue(created["kind"].startswith("renewal_due:sub-renewal:"))
        self.assertIn("новой оплаты", created["body"])
        self.assertIn("автоматического списания нет", created["body"])

    def test_no_notice_beyond_three_days(self):
        self.assertIsNone(
            renewal_due(
                self.OWNER,
                self.subscription(period_end="2026-12-09T10:00:01Z"),
                now=self.NOW,
            )
        )
        self.assertEqual(notifications(self.OWNER), [])

    def test_free_subscription_has_no_notice(self):
        self.assertIsNone(
            renewal_due(self.OWNER, self.subscription(plan_code="free"), now=self.NOW)
        )

    def test_same_subscription_day_is_deduplicated(self):
        for _ in range(3):
            renewal_due(self.OWNER, self.subscription(), now=self.NOW)
        self.assertEqual(len(notifications(self.OWNER)), 1)

    def test_next_day_writes_again(self):
        renewal_due(self.OWNER, self.subscription(), now=self.NOW)
        renewal_due(
            self.OWNER, self.subscription(), now=self.NOW + timedelta(days=1)
        )
        self.assertEqual(len(notifications(self.OWNER)), 2)

    def test_check_limits_writes_notice_when_billing_on(self):
        subscribe(self.OWNER, "start", now=self.NOW - timedelta(days=29))
        with patch.dict(os.environ, {"MAIS_MCP_BILLING_ENABLED": "true"}):
            check_limits(self.OWNER, "direct.campaigns.list", now=self.NOW)
        kinds = [row["kind"] for row in notifications(self.OWNER)]
        self.assertTrue(any(kind.startswith("renewal_due:") for kind in kinds), kinds)

    def test_check_limits_writes_nothing_when_billing_off(self):
        subscribe(self.OWNER, "start", now=self.NOW - timedelta(days=29))
        with patch.dict(os.environ, {"MAIS_MCP_BILLING_ENABLED": "false"}):
            check_limits(self.OWNER, "direct.campaigns.list", now=self.NOW)
        self.assertEqual(notifications(self.OWNER), [])


class PaymentReceiptTest(TemporaryDatabaseTest, unittest.TestCase):
    OWNER = "receipt-owner"

    def test_successful_payment_creates_receipt(self):
        event = FakeProvider().make_event("pay-receipt-1", self.OWNER, "start", 69000)
        result = apply_payment(event)
        self.assertTrue(result["applied"])
        rows = notifications(self.OWNER)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["kind"].startswith("payment_receipt"))
        self.assertIn("690", rows[0]["title"] + rows[0]["body"])
        text = rows[0]["title"] + rows[0]["body"]
        self.assertNotIn("ext-pay-receipt-1", text)
        self.assertNotIn("raw-", text)

    def test_repeated_callback_does_not_duplicate_receipt(self):
        provider = FakeProvider()
        event = provider.make_event("pay-receipt-2", self.OWNER, "start", 69000)
        apply_payment(event)
        apply_payment(event)
        self.assertEqual(len(notifications(self.OWNER)), 1)

    def test_payment_receipt_is_idempotent_by_payment(self):
        add_payment(self.OWNER, "pay-receipt-3")
        first = payment_receipt(self.OWNER, "pay-receipt-3")
        second = payment_receipt(self.OWNER, "pay-receipt-3")
        self.assertIsNotNone(first)
        self.assertIsNone(second)
        self.assertEqual(len(notifications(self.OWNER)), 1)

    def test_pending_payment_has_no_receipt(self):
        add_payment(self.OWNER, "pay-pending", status="pending")
        self.assertIsNone(payment_receipt(self.OWNER, "pay-pending"))
        self.assertEqual(notifications(self.OWNER), [])

    def test_foreign_or_unknown_payment_has_no_receipt(self):
        add_payment("other-owner", "pay-foreign")
        self.assertIsNone(payment_receipt(self.OWNER, "pay-foreign"))
        self.assertIsNone(payment_receipt(self.OWNER, "pay-missing"))
        self.assertEqual(notifications(self.OWNER), [])


class InvoicePageTest(TemporaryDatabaseTest, unittest.TestCase):
    """GET /billing/invoices/<payment_id>: владелец или админ, не PDF."""

    OWNER = "invoice-owner"
    ADMIN = "invoice-admin"
    OTHER = "invoice-other"
    PAYMENT = "pay-invoice-1"

    def setUp(self):
        super().setUp()
        add_payment(self.OWNER, self.PAYMENT)
        self._env = patch.dict(
            os.environ, {"MAIS_MCP_ADMIN_OWNERS": self.ADMIN}
        )
        self._env.start()
        self.app = create_app()
        self.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        self.guest = self.app.test_client()
        self.owner = self._login(self.OWNER)
        self.admin = self._login(self.ADMIN)
        self.other = self._login(self.OTHER)

    def tearDown(self):
        self._env.stop()
        super().tearDown()

    def _login(self, owner: str):
        client = self.app.test_client()
        with client.session_transaction() as sess:
            sess["owner"] = owner
            sess.permanent = True
        return client

    def _url(self) -> str:
        return f"/billing/invoices/{self.PAYMENT}"

    def _body(self, client) -> str:
        response = client.get(self._url())
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def test_owner_sees_amount_date_plan_and_status(self):
        body = self._body(self.owner)
        self.assertIn("Чек", body)
        self.assertIn("690 ₽", body)
        self.assertIn("5 дек 2026", body)
        self.assertIn("Старт", body)
        self.assertIn("Оплачен", body)
        self.assertEqual(
            self.owner.get(self._url()).headers.get("Cache-Control"), "no-store"
        )

    def test_admin_can_view_any_invoice(self):
        self.assertEqual(self.admin.get(self._url()).status_code, 200)

    def test_other_owner_gets_404_like_unknown_payment(self):
        # Не подтверждаем существование чужого платежа: 404, не 403.
        self.assertEqual(self.other.get(self._url()).status_code, 404)

    def test_foreign_payment_not_found_on_invoice(self):
        response = self.other.get(f"/billing/invoices/{self.PAYMENT}")
        self.assertEqual(response.status_code, 404)
        self.assertNotIn("690", response.get_data(as_text=True))

    def test_invoice_links_are_url_encoded(self):
        add_payment(self.OWNER, "pay id/with?chars")
        body = self.owner.get("/billing").get_data(as_text=True)
        self.assertIn(
            'href="/billing/invoices/pay%20id%2Fwith%3Fchars"', body
        )

    def test_guest_redirects_to_login(self):
        response = self.guest.get(self._url())
        self.assertEqual(response.status_code, 302)
        location = urlparse(response.headers["Location"])
        self.assertEqual(location.path, "/login")
        self.assertEqual(parse_qs(location.query)["next"], [self._url()])

    def test_unknown_payment_is_404(self):
        self.assertEqual(
            self.owner.get("/billing/invoices/pay-does-not-exist").status_code, 404
        )

    def test_no_card_data_and_no_external_ids(self):
        body = self._body(self.owner)
        for secret in ("ext-pay-invoice-1", "raw-pay-invoice-1", "4111",
                       "provider", "fake", "cvv", "CVC"):
            self.assertNotIn(secret, body, secret)


class BillingNotificationBannerTest(TemporaryDatabaseTest, unittest.TestCase):
    OWNER = "banner-owner"

    def setUp(self):
        super().setUp()
        self.app = create_app()
        self.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess["owner"] = self.OWNER
            sess.permanent = True

    def _body(self) -> str:
        response = self.client.get("/billing")
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def test_unread_notification_is_shown_as_banner(self):
        limit_warning(self.OWNER, "daily", 16, 20)
        body = self._body()
        self.assertIn("billing-notifications", body)
        self.assertIn("80", body)
        # GET не помечает прочитанным: это делает отдельный POST.
        self.assertEqual(len(unread(self.OWNER)), 1)

    def test_renewal_due_notice_is_shown_in_banner(self):
        now = datetime.now(timezone.utc)
        period_end = (now + timedelta(days=2)).replace(microsecond=0).isoformat().replace(
            "+00:00", "Z"
        )
        renewal_due(
            self.OWNER,
            {
                "subscription_id": "sub-banner-renewal",
                "plan_code": "start",
                "period_end": period_end,
            },
            now=now,
        )
        body = self._body()
        self.assertIn("billing-notifications", body)
        self.assertIn("Оплаченный период заканчивается", body)
        self.assertIn("автоматического списания нет", body)

    def test_banner_is_owner_scoped(self):
        limit_warning("other-banner-owner", "daily", 16, 20)
        body = self._body()
        self.assertNotIn("billing-notifications", body)

    def test_post_marks_notifications_read_and_hides_banner(self):
        limit_warning(self.OWNER, "daily", 20, 20)
        response = self.client.post("/billing/notifications/read")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(urlparse(response.headers["Location"]).path, "/billing")
        self.assertEqual(unread(self.OWNER), [])
        self.assertNotIn("billing-notifications", self._body())

    def test_mark_read_is_owner_scoped(self):
        limit_warning("other-banner-owner", "daily", 16, 20)
        limit_warning(self.OWNER, "daily", 16, 20)
        self.assertEqual(mark_read(self.OWNER), 1)
        self.assertEqual(len(unread("other-banner-owner")), 1)

    def test_banner_title_is_escaped(self):
        db.execute(
            "INSERT INTO notifications(owner,kind,title,body,created_at,read_at)"
            " VALUES(?,?,?,?,?,NULL)",
            (
                self.OWNER,
                "test_xss",
                "<script>alert(1)</script>",
                "<img src=x onerror=alert(2)>",
                "2026-12-05T10:00:00Z",
            ),
        )
        body = self._body()
        self.assertNotIn("<script>alert(1)</script>", body)
        self.assertNotIn("<img src=x onerror=alert(2)>", body)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", body)
        self.assertIn("&lt;img src=x onerror=alert(2)&gt;", body)



class ReadMarkingTest(TemporaryDatabaseTest, unittest.TestCase):
    OWNER = "read-owner"

    def test_mark_read_sets_read_at_and_is_idempotent(self):
        limit_warning(self.OWNER, "daily", 16, 20)
        self.assertEqual(mark_read(self.OWNER), 1)
        row = notifications(self.OWNER)[0]
        self.assertTrue(row["read_at"])
        self.assertEqual(mark_read(self.OWNER), 0)

    def test_mark_read_without_notifications_is_zero(self):
        self.assertEqual(mark_read(self.OWNER), 0)


if __name__ == "__main__":
    unittest.main()
