"""Task 3 gate: подписки, Free по умолчанию и lifecycle.

Каждый тест работает на временной SQLite-базе (`TemporaryDatabaseTest`),
поэтому строки не попадают в `runs/` и не протекают между тестами.
"""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from billing.payments import FakeProvider
from billing.plans import CATALOG_META_KEY, PLANS, catalog_checksum, seed
from billing.service import (
    apply_payment,
    cancel,
    change_plan,
    check_limits,
    current_subscription,
    expire_subscriptions,
    grace_until,
    mark_past_due,
    subscribe,
)
from storage import db
from tests.db_isolation import TemporaryDatabaseTest

NOW = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
DAY = timedelta(days=1)
OWNER = "billing-test-owner"


def subscription_count(owner: str) -> int:
    """Сколько строк подписок у владельца."""
    return db.query_one(
        "SELECT COUNT(*) AS n FROM subscriptions WHERE owner=?", (owner,)
    )["n"]


def active_subscription_count(owner: str) -> int:
    """Сколько активных подписок у владельца (должна быть ровно одна)."""
    return db.query_one(
        "SELECT COUNT(*) AS n FROM subscriptions WHERE owner=? AND status='active'",
        (owner,),
    )["n"]


class SubscriptionTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_new_owner_gets_free(self):
        sub = current_subscription(OWNER)
        self.assertEqual(sub["plan_code"], "free")
        self.assertEqual(sub["status"], "active")

    def test_subscribe_moves_to_paid(self):
        sub = subscribe(OWNER, "start")
        self.assertEqual(sub["plan_code"], "start")
        self.assertGreater(sub["period_end"], sub["period_start"])

    def test_cancel_stays_active_until_period_end(self):
        subscribe(OWNER, "start")
        sub = cancel(OWNER)
        self.assertTrue(sub["cancel_at_period_end"])
        self.assertEqual(sub["status"], "active")


class DefaultFreeTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_free_shape(self):
        sub = current_subscription(OWNER, now=NOW)
        self.assertEqual(sub["plan_code"], "free")
        self.assertEqual(sub["status"], "active")
        self.assertEqual(sub["period_start"], "2026-12-05T10:00:00Z")
        self.assertIsNone(sub["period_end"])
        self.assertEqual(sub["cancel_at_period_end"], 0)
        self.assertTrue(sub["started_at"].endswith("Z"))
        self.assertTrue(sub["updated_at"].endswith("Z"))

    def test_second_call_is_idempotent(self):
        first = current_subscription(OWNER, now=NOW)
        second = current_subscription(OWNER, now=NOW + DAY)
        self.assertEqual(first["subscription_id"], second["subscription_id"])
        self.assertEqual(first["period_start"], second["period_start"])
        self.assertEqual(subscription_count(OWNER), 1)

    def test_owner_is_required(self):
        for owner in ("", "   ", None, 42):
            with self.assertRaises(ValueError):
                current_subscription(owner, now=NOW)

    def test_naive_now_is_rejected(self):
        with self.assertRaises(ValueError):
            current_subscription(OWNER, now=datetime(2026, 12, 5, 10, 0))


class SubscribeTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_paid_plan_period_is_30_days(self):
        sub = subscribe(OWNER, "pro", now=NOW)
        self.assertEqual(sub["plan_code"], "pro")
        self.assertEqual(sub["status"], "active")
        self.assertEqual(sub["period_start"], "2026-12-05T10:00:00Z")
        self.assertEqual(sub["period_end"], "2027-01-04T10:00:00Z")
        self.assertGreater(sub["period_end"], sub["period_start"])
        self.assertEqual(sub["cancel_at_period_end"], 0)

    def test_subscribe_creates_billing_account(self):
        subscribe(OWNER, "start", now=NOW)
        account = db.query_one(
            "SELECT * FROM billing_accounts WHERE owner=?", (OWNER,)
        )
        self.assertIsNotNone(account)
        self.assertEqual(account["balance_rub"], 0)
        self.assertEqual(account["extra_usage"], 0)
        self.assertEqual(account["updated_at"], "2026-12-05T10:00:00Z")

    def test_subscribe_twice_same_period_is_idempotent(self):
        first = subscribe(OWNER, "start", now=NOW)
        second = subscribe(OWNER, "start", now=NOW)
        self.assertEqual(first["subscription_id"], second["subscription_id"])
        self.assertEqual(first["period_start"], second["period_start"])
        self.assertEqual(first["updated_at"], second["updated_at"])
        self.assertEqual(subscription_count(OWNER), 1)

    def test_subscribe_updates_existing_free_row(self):
        free = current_subscription(OWNER, now=NOW)
        paid = subscribe(OWNER, "start", now=NOW + DAY)
        self.assertEqual(paid["subscription_id"], free["subscription_id"])
        self.assertEqual(paid["started_at"], free["started_at"])
        self.assertEqual(paid["period_start"], "2026-12-06T10:00:00Z")
        self.assertEqual(subscription_count(OWNER), 1)

    def test_early_same_plan_renewal_extends_from_period_end(self):
        subscribed = subscribe(OWNER, "start", now=NOW)
        renewed = subscribe(OWNER, "start", now=NOW + 20 * DAY)
        self.assertEqual(renewed["subscription_id"], subscribed["subscription_id"])
        # Старый конец 2027-01-04 + 30 дней, а не now + 30.
        self.assertEqual(renewed["period_end"], "2027-02-03T10:00:00Z")
        self.assertEqual(renewed["period_start"], subscribed["period_start"])
        self.assertEqual(subscription_count(OWNER), 1)

    def test_repeated_early_renewal_does_not_add_two_periods(self):
        subscribe(OWNER, "start", now=NOW)
        first = subscribe(OWNER, "start", now=NOW + 20 * DAY)
        second = subscribe(OWNER, "start", now=NOW + 20 * DAY)
        self.assertEqual(second["period_end"], first["period_end"])

    def test_subscribe_free_raises_without_side_effects(self):
        with self.assertRaises(ValueError):
            subscribe(OWNER, "free", now=NOW)
        self.assertEqual(subscription_count(OWNER), 0)
        self.assertIsNone(
            db.query_one("SELECT * FROM billing_accounts WHERE owner=?", (OWNER,))
        )

    def test_subscribe_unknown_plan_raises(self):
        with self.assertRaises(ValueError):
            subscribe(OWNER, "enterprise", now=NOW)
        self.assertEqual(subscription_count(OWNER), 0)

    def test_subscribe_requires_aware_now(self):
        with self.assertRaises(ValueError):
            subscribe(OWNER, "start", now=datetime(2026, 12, 5, 10, 0))


class CancelTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_cancel_keeps_active_and_period_end(self):
        subscribed = subscribe(OWNER, "start", now=NOW)
        canceled = cancel(OWNER, now=NOW + DAY)
        self.assertEqual(canceled["status"], "active")
        self.assertEqual(canceled["cancel_at_period_end"], 1)
        self.assertEqual(canceled["subscription_id"], subscribed["subscription_id"])
        self.assertEqual(canceled["period_end"], subscribed["period_end"])
        self.assertEqual(canceled["updated_at"], "2026-12-06T10:00:00Z")

    def test_cancel_is_idempotent(self):
        subscribe(OWNER, "start", now=NOW)
        first = cancel(OWNER, now=NOW + DAY)
        second = cancel(OWNER, now=NOW + 2 * DAY)
        self.assertEqual(first["subscription_id"], second["subscription_id"])
        self.assertEqual(second["cancel_at_period_end"], 1)
        self.assertEqual(second["status"], "active")
        self.assertEqual(subscription_count(OWNER), 1)


class ChangePlanTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_change_plan_is_immediate(self):
        subscribed = subscribe(OWNER, "start", now=NOW)
        changed = change_plan(OWNER, "pro", now=NOW + DAY)
        self.assertEqual(changed["plan_code"], "pro")
        self.assertEqual(changed["subscription_id"], subscribed["subscription_id"])
        self.assertEqual(changed["period_start"], "2026-12-06T10:00:00Z")
        self.assertEqual(changed["period_end"], "2027-01-05T10:00:00Z")

    def test_change_to_same_plan_is_noop(self):
        subscribed = subscribe(OWNER, "start", now=NOW)
        changed = change_plan(OWNER, "start", now=NOW + DAY)
        self.assertEqual(changed["subscription_id"], subscribed["subscription_id"])
        self.assertEqual(changed["period_start"], subscribed["period_start"])
        self.assertEqual(changed["updated_at"], subscribed["updated_at"])

    def test_change_to_free_raises(self):
        subscribe(OWNER, "start", now=NOW)
        with self.assertRaises(ValueError):
            change_plan(OWNER, "free", now=NOW + DAY)
        self.assertEqual(
            current_subscription(OWNER, now=NOW + DAY)["plan_code"], "start"
        )


def account(owner: str):
    """Строка billing-аккаунта владельца."""
    return db.query_one("SELECT * FROM billing_accounts WHERE owner=?", (owner,))


def add_payment(owner: str, payment_id: str, plan_code: str, when: datetime,
                status: str = "succeeded") -> None:
    """Успешный/возвращённый платёж с контролируемым временем."""
    stamp = when.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )
    db.execute(
        "INSERT INTO payments(payment_id,owner,provider,amount_rub,status,kind,"
        "plan_code,external_id,created_at,paid_at,raw_sha256)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (payment_id, owner, "fake", 69000, status, "subscription", plan_code,
         "ext-" + payment_id, stamp, stamp, "raw-" + payment_id),
    )


class UpgradeTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_upgrade_is_immediate_and_credits_unused_days(self):
        subscribe(OWNER, "start", now=NOW)
        changed = change_plan(OWNER, "pro", now=NOW + DAY)
        self.assertEqual(changed["plan_code"], "pro")
        self.assertEqual(changed["status"], "active")
        self.assertEqual(changed["period_start"], "2026-12-06T10:00:00Z")
        self.assertEqual(changed["period_end"], "2027-01-05T10:00:00Z")
        self.assertEqual(changed["cancel_at_period_end"], 0)
        self.assertTrue(changed["applied"])
        # 690 ₽ * 29/30 = 667 ₽ (floor).
        self.assertEqual(account(OWNER)["balance_rub"], 667)

    def test_repeated_upgrade_credits_only_once(self):
        subscribe(OWNER, "start", now=NOW)
        first = change_plan(OWNER, "pro", now=NOW + DAY)
        second = change_plan(OWNER, "pro", now=NOW + 2 * DAY)
        self.assertTrue(first["applied"])
        self.assertFalse(second["applied"])
        self.assertEqual(second["plan_code"], "pro")
        self.assertEqual(account(OWNER)["balance_rub"], 667)
        self.assertEqual(subscription_count(OWNER), 1)

    def test_upgrade_credit_floors_partial_days(self):
        subscribe(OWNER, "start", now=NOW)
        change_plan(OWNER, "pro", now=NOW + timedelta(hours=12))
        # 690 ₽ * 29.5/30 = 678.5 → 678 ₽.
        self.assertEqual(account(OWNER)["balance_rub"], 678)

    def test_upgrade_from_free_credits_nothing(self):
        current_subscription(OWNER, now=NOW)
        changed = change_plan(OWNER, "start", now=NOW + DAY)
        self.assertEqual(changed["plan_code"], "start")
        self.assertEqual(account(OWNER)["balance_rub"], 0)

    def test_payment_upgrade_credits_unused_remainder(self):
        subscribe(OWNER, "start", now=NOW)
        event = FakeProvider().make_event(
            "pay-upgrade", OWNER, "pro", 129000, "succeeded"
        )

        def fake_now(value=None):
            return value if value is not None else NOW + DAY

        with patch("billing.service._now", side_effect=fake_now):
            result = apply_payment(event)
        self.assertTrue(result["applied"])
        self.assertTrue(result["plan_changed"])
        # 690 ₽ * 29/30 = 667 ₽ — тот же расчёт, что у `change_plan`.
        self.assertEqual(account(OWNER)["balance_rub"], 667)
        sub = current_subscription(OWNER, now=NOW + DAY)
        self.assertEqual(sub["plan_code"], "pro")
        self.assertEqual(sub["period_start"], "2026-12-06T10:00:00Z")

    def test_upgrade_clears_pending_downgrade(self):
        subscribe(OWNER, "pro", now=NOW)
        change_plan(OWNER, "start", now=NOW + DAY)
        upgraded = change_plan(OWNER, "agency", now=NOW + 2 * DAY)
        self.assertEqual(upgraded["plan_code"], "agency")
        self.assertEqual(upgraded["pending_plan_code"], "")
        self.assertEqual(upgraded["cancel_at_period_end"], 0)
        # 1290 ₽ * 28/30 = 1204 ₽.
        self.assertEqual(account(OWNER)["balance_rub"], 1204)

    def test_upgrade_keeps_single_row_and_id(self):
        subscribed = subscribe(OWNER, "start", now=NOW)
        upgraded = change_plan(OWNER, "pro", now=NOW + DAY)
        self.assertEqual(upgraded["subscription_id"], subscribed["subscription_id"])
        self.assertEqual(upgraded["started_at"], subscribed["started_at"])
        self.assertEqual(subscription_count(OWNER), 1)


class DowngradeTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_downgrade_waits_for_period_end(self):
        subscribe(OWNER, "pro", now=NOW)
        sub = change_plan(OWNER, "start", now=NOW + DAY)
        self.assertEqual(sub["plan_code"], "pro")
        self.assertEqual(sub["pending_plan_code"], "start")
        self.assertTrue(sub["cancel_at_period_end"])

    def test_downgrade_keeps_current_period_and_credits_nothing(self):
        subscribed = subscribe(OWNER, "pro", now=NOW)
        downgraded = change_plan(OWNER, "start", now=NOW + DAY)
        self.assertEqual(downgraded["period_start"], subscribed["period_start"])
        self.assertEqual(downgraded["period_end"], subscribed["period_end"])
        self.assertEqual(downgraded["updated_at"], "2026-12-06T10:00:00Z")
        self.assertEqual(account(OWNER)["balance_rub"], 0)
        self.assertEqual(subscription_count(OWNER), 1)

    def test_downgrade_is_idempotent(self):
        subscribe(OWNER, "pro", now=NOW)
        first = change_plan(OWNER, "start", now=NOW + DAY)
        second = change_plan(OWNER, "start", now=NOW + 2 * DAY)
        self.assertTrue(first["applied"])
        self.assertEqual(first["subscription_id"], second["subscription_id"])
        self.assertEqual(second["pending_plan_code"], "start")
        self.assertEqual(second["period_end"], first["period_end"])

    def test_cancel_wins_over_pending_downgrade(self):
        subscribe(OWNER, "pro", now=NOW)
        change_plan(OWNER, "start", now=NOW + DAY)
        canceled = cancel(OWNER, now=NOW + 2 * DAY)
        self.assertEqual(canceled["pending_plan_code"], "")
        self.assertTrue(canceled["cancel_at_period_end"])
        self.assertEqual(expire_subscriptions(now=NOW + 30 * DAY), 1)
        self.assertEqual(
            current_subscription(OWNER, now=NOW + 30 * DAY)["plan_code"], "free"
        )

    def test_stale_downgrade_cannot_land_after_upgrade(self):
        subscribe(OWNER, "start", now=NOW)
        change_plan(OWNER, "pro", now=NOW + DAY)
        stale = dict(current_subscription(OWNER, now=NOW + DAY))
        change_plan(OWNER, "agency", now=NOW + 2 * DAY)
        # Эмулируем гонку: classification увидел pro, в БД уже agency.
        with patch("billing.service._active_row", return_value=stale):
            result = change_plan(OWNER, "start", now=NOW + 3 * DAY)
        self.assertFalse(result["applied"])
        self.assertEqual(result["plan_code"], "agency")
        sub = current_subscription(OWNER, now=NOW + 3 * DAY)
        self.assertEqual(sub["plan_code"], "agency")
        self.assertEqual(sub["pending_plan_code"], "")


class ExpireTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_noop_before_period_end(self):
        subscribed = subscribe(OWNER, "start", now=NOW)
        self.assertEqual(expire_subscriptions(now=NOW + 29 * DAY), 0)
        self.assertEqual(
            current_subscription(OWNER, now=NOW + 29 * DAY)["plan_code"], "start"
        )
        self.assertIsNotNone(subscribed["period_end"])

    def test_canceled_subscription_becomes_free_at_period_end(self):
        subscribe(OWNER, "start", now=NOW)
        cancel(OWNER, now=NOW + DAY)
        self.assertEqual(expire_subscriptions(now=NOW + 30 * DAY), 1)
        sub = current_subscription(OWNER, now=NOW + 30 * DAY)
        self.assertEqual(sub["plan_code"], "free")
        self.assertEqual(sub["status"], "active")
        self.assertIsNone(sub["period_end"])
        self.assertEqual(sub["cancel_at_period_end"], 0)
        self.assertEqual(subscription_count(OWNER), 1)

    def test_cancel_after_expiry_does_not_flag_free(self):
        subscribe(OWNER, "start", now=NOW)
        canceled = cancel(OWNER, now=NOW + 31 * DAY)
        self.assertEqual(canceled["plan_code"], "free")
        self.assertEqual(canceled["cancel_at_period_end"], 0)

    def test_downgrade_without_payment_goes_free_and_keeps_intent(self):
        subscribe(OWNER, "pro", now=NOW)
        change_plan(OWNER, "start", now=NOW + DAY)
        old_end = current_subscription(OWNER, now=NOW + DAY)["period_end"]
        self.assertEqual(old_end, "2027-01-04T10:00:00Z")
        self.assertEqual(expire_subscriptions(now=NOW + 29 * DAY), 0)
        self.assertEqual(expire_subscriptions(now=NOW + 30 * DAY), 1)
        sub = current_subscription(OWNER, now=NOW + 30 * DAY)
        self.assertEqual(sub["plan_code"], "free")
        self.assertEqual(sub["status"], "active")
        self.assertIsNone(sub["period_end"])
        # Намерение сохраняется, пока за него не заплатили.
        self.assertEqual(sub["pending_plan_code"], "start")
        self.assertEqual(sub["cancel_at_period_end"], 0)
        self.assertEqual(subscription_count(OWNER), 1)

    def test_paid_pending_downgrade_switches_at_old_period_end(self):
        subscribed = subscribe(OWNER, "pro", now=NOW)
        change_plan(OWNER, "start", now=NOW + DAY)
        add_payment(OWNER, "pay-pending-start", "start", NOW + 2 * DAY)
        self.assertEqual(expire_subscriptions(now=NOW + 30 * DAY), 1)
        sub = current_subscription(OWNER, now=NOW + 30 * DAY)
        self.assertEqual(sub["plan_code"], "start")
        self.assertEqual(sub["status"], "active")
        self.assertEqual(sub["period_start"], subscribed["period_end"])
        self.assertEqual(sub["period_end"], "2027-02-03T10:00:00Z")
        self.assertEqual(sub["pending_plan_code"], "")
        self.assertEqual(sub["cancel_at_period_end"], 0)
        self.assertEqual(subscription_count(OWNER), 1)

    def test_later_payment_activates_pending_intent_from_free(self):
        subscribe(OWNER, "pro", now=NOW)
        change_plan(OWNER, "start", now=NOW + DAY)
        expire_subscriptions(now=NOW + 30 * DAY)
        self.assertEqual(
            current_subscription(OWNER, now=NOW + 30 * DAY)["plan_code"], "free"
        )
        event = FakeProvider().make_event("pay-later-start", OWNER, "start", 69000)
        with patch("billing.service._now", return_value=NOW + 31 * DAY):
            self.assertTrue(apply_payment(event)["applied"])
        sub = current_subscription(OWNER, now=NOW + 31 * DAY)
        self.assertEqual(sub["plan_code"], "start")
        self.assertEqual(sub["status"], "active")

    def test_unpaid_pending_downgrade_goes_free_even_when_late(self):
        subscribe(OWNER, "pro", now=NOW)
        change_plan(OWNER, "start", now=NOW + DAY)
        expire_subscriptions(now=NOW + 35 * DAY)
        sub = current_subscription(OWNER, now=NOW + 35 * DAY)
        self.assertEqual(sub["plan_code"], "free")
        self.assertEqual(sub["pending_plan_code"], "start")
        self.assertEqual(sub["period_start"], "2027-01-09T10:00:00Z")
        self.assertIsNone(sub["period_end"])

    def test_far_lazy_expiry_settles_unpaid_pending_to_free(self):
        subscribe(OWNER, "pro", now=NOW)
        change_plan(OWNER, "start", now=NOW + DAY)
        # Поздний вызов: оплаты отложенного тарифа не было — Free.
        self.assertEqual(expire_subscriptions(now=NOW + 100 * DAY), 1)
        sub = current_subscription(OWNER, now=NOW + 100 * DAY)
        self.assertEqual(sub["plan_code"], "free")
        self.assertEqual(sub["pending_plan_code"], "start")

    def test_expired_uncanceled_paid_falls_back_to_free(self):
        subscribe(OWNER, "start", now=NOW)
        self.assertEqual(expire_subscriptions(now=NOW + 30 * DAY), 1)
        self.assertEqual(
            current_subscription(OWNER, now=NOW + 30 * DAY)["plan_code"], "free"
        )

    def test_expire_is_idempotent(self):
        subscribe(OWNER, "start", now=NOW)
        cancel(OWNER, now=NOW + DAY)
        self.assertEqual(expire_subscriptions(now=NOW + 30 * DAY), 1)
        self.assertEqual(expire_subscriptions(now=NOW + 31 * DAY), 0)

    def test_free_subscription_never_expires(self):
        current_subscription(OWNER, now=NOW)
        self.assertEqual(expire_subscriptions(now=NOW + 365 * DAY), 0)
        self.assertEqual(
            current_subscription(OWNER, now=NOW + 365 * DAY)["plan_code"], "free"
        )

    def test_expire_counts_changed_owners(self):
        owners = ["expire-a", "expire-b"]
        for owner in owners:
            subscribe(owner, "start", now=NOW)
            cancel(owner, now=NOW)
        self.assertEqual(expire_subscriptions(now=NOW + 30 * DAY), 2)

    def test_unknown_pending_plan_falls_back_to_free(self):
        subscribe(OWNER, "pro", now=NOW)
        db.execute(
            "UPDATE subscriptions SET pending_plan_code='gone', cancel_at_period_end=1"
            " WHERE owner=?",
            (OWNER,),
        )
        self.assertEqual(expire_subscriptions(now=NOW + 30 * DAY), 1)
        self.assertEqual(
            current_subscription(OWNER, now=NOW + 30 * DAY)["plan_code"], "free"
        )

    def test_expire_rejects_naive_now(self):
        with self.assertRaises(ValueError):
            expire_subscriptions(now=datetime(2026, 12, 5, 10, 0))

    def test_current_subscription_applies_lazy_expiry(self):
        subscribe(OWNER, "start", now=NOW)
        sub = current_subscription(OWNER, now=NOW + 31 * DAY)
        self.assertEqual(sub["plan_code"], "free")
        self.assertEqual(subscription_count(OWNER), 1)

    def test_expired_paid_does_not_block_new_subscribe(self):
        subscribe(OWNER, "pro", now=NOW)
        renewed = subscribe(OWNER, "start", now=NOW + 31 * DAY)
        self.assertEqual(renewed["plan_code"], "start")
        self.assertEqual(renewed["period_start"], "2027-01-05T10:00:00Z")

    def test_check_limits_reads_plan_after_expiry(self):
        subscribe(OWNER, "pro", now=NOW)
        result = check_limits(OWNER, "direct.campaigns.list", now=NOW + 31 * DAY)
        self.assertEqual(result["plan"], "free")
        self.assertEqual(result["limit"], 20)


class GraceTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_failed_payment_mid_period_does_not_mark_past_due(self):
        subscribe(OWNER, "start", now=NOW)
        event = FakeProvider().make_event("pay-early-fail", OWNER, "start", 69000, "failed")
        with patch("billing.service._now", return_value=NOW + DAY):
            apply_payment(event)
        sub = current_subscription(OWNER, now=NOW + DAY)
        self.assertEqual(sub["status"], "active")
        self.assertIsNone(grace_until(sub))

    def test_failed_payment_leaves_free_owner_untouched(self):
        before = current_subscription(OWNER, now=NOW)
        self.assertIsNone(mark_past_due(OWNER, now=NOW + DAY))
        after = current_subscription(OWNER, now=NOW)
        self.assertEqual(after["status"], "active")
        self.assertIsNone(grace_until(after))

    def test_grace_is_not_extended_by_repeated_failures(self):
        subscribe(OWNER, "start", now=NOW)
        mark_past_due(OWNER, now=NOW + DAY)
        again = mark_past_due(OWNER, now=NOW + 2 * DAY)
        self.assertEqual(grace_until(again), "2026-12-09T10:00:00Z")

    def test_past_due_keeps_single_row(self):
        subscribed = subscribe(OWNER, "start", now=NOW)
        mark_past_due(OWNER, now=NOW + DAY)
        self.assertEqual(subscription_count(OWNER), 1)
        sub = current_subscription(OWNER, now=NOW + DAY)
        self.assertEqual(sub["subscription_id"], subscribed["subscription_id"])
        self.assertEqual(sub["status"], "past_due")

    def test_paid_limits_apply_during_grace(self):
        subscribe(OWNER, "start", now=NOW)
        mark_past_due(OWNER, now=NOW + DAY)
        during = check_limits(OWNER, "direct.campaigns.list", now=NOW + 2 * DAY)
        self.assertEqual(during["plan"], "start")
        self.assertEqual(during["limit"], 100)
        after = check_limits(OWNER, "direct.campaigns.list", now=NOW + 5 * DAY)
        self.assertEqual(after["plan"], "free")
        self.assertEqual(after["limit"], 20)

    def test_grace_expiry_is_counted(self):
        subscribe(OWNER, "start", now=NOW)
        mark_past_due(OWNER, now=NOW + DAY)
        self.assertEqual(expire_subscriptions(now=NOW + 4 * DAY - timedelta(seconds=1)), 0)
        self.assertEqual(expire_subscriptions(now=NOW + 4 * DAY), 1)
        self.assertEqual(
            current_subscription(OWNER, now=NOW + 4 * DAY)["plan_code"], "free"
        )

    def test_resubscribe_clears_grace(self):
        subscribe(OWNER, "start", now=NOW)
        mark_past_due(OWNER, now=NOW + DAY)
        renewed = subscribe(OWNER, "start", now=NOW + 2 * DAY)
        self.assertEqual(renewed["status"], "active")
        self.assertIsNone(grace_until(renewed))

    def test_grace_until_accepts_plain_mapping(self):
        self.assertEqual(grace_until({"grace_until": "2026-12-09T10:00:00Z"}),
                         "2026-12-09T10:00:00Z")
        self.assertIsNone(grace_until({"grace_until": ""}))
        self.assertIsNone(grace_until({}))

    def test_failed_callback_in_renewal_window_marks_past_due(self):
        subscribe(OWNER, "start", now=NOW)
        event = FakeProvider().make_event("pay-grace", OWNER, "start", 69000, "failed")
        with patch("billing.service._now", return_value=NOW + 29 * DAY):
            self.assertEqual(
                apply_payment(event),
                {"applied": False, "reason": "not_succeeded", "plan_changed": False},
            )
        sub = current_subscription(OWNER, now=NOW + 29 * DAY)
        self.assertEqual(sub["status"], "past_due")
        self.assertIsNotNone(grace_until(sub))

    def test_stale_failed_renewal_for_other_plan_does_not_revoke(self):
        subscribe(OWNER, "start")
        event = FakeProvider().make_event("pay-fail-other", OWNER, "pro", 129000, "failed")
        self.assertEqual(
            apply_payment(event),
            {"applied": False, "reason": "not_succeeded", "plan_changed": False},
        )
        sub = current_subscription(OWNER)
        self.assertEqual(sub["plan_code"], "start")
        self.assertEqual(sub["status"], "active")
        self.assertIsNone(grace_until(sub))

    def test_failed_renewal_near_period_end_opens_grace(self):
        subscribe(OWNER, "start", now=NOW)
        db.execute(
            "UPDATE subscriptions SET period_end=? WHERE owner=?",
            ("2026-12-07T10:00:00Z", OWNER),
        )
        event = FakeProvider().make_event("pay-near", OWNER, "pro", 129000, "failed")

        def fake_now(value=None):
            return value if value is not None else NOW + 2 * DAY

        with patch("billing.service._now", side_effect=fake_now):
            apply_payment(event)
        self.assertEqual(
            current_subscription(OWNER, now=NOW + 2 * DAY)["status"], "past_due"
        )

    def test_past_due_uses_grace_only_not_period_end(self):
        subscribe(OWNER, "start", now=NOW)
        mark_past_due(OWNER, now=NOW + 30 * DAY)
        db.execute(
            "UPDATE subscriptions SET period_end=? WHERE owner=?",
            ("2026-12-01T10:00:00Z", OWNER),
        )
        self.assertEqual(expire_subscriptions(now=NOW + 31 * DAY), 0)
        sub = current_subscription(OWNER, now=NOW + 31 * DAY)
        self.assertEqual(sub["plan_code"], "start")
        self.assertEqual(sub["status"], "past_due")

    def test_payment_after_failed_renewal_restores_service(self):
        subscribe(OWNER, "start", now=NOW)
        failed = FakeProvider().make_event("pay-fail", OWNER, "start", 69000, "failed")
        with patch("billing.service._now", return_value=NOW + 29 * DAY):
            apply_payment(failed)
        self.assertEqual(
            current_subscription(OWNER, now=NOW + 29 * DAY)["status"], "past_due"
        )
        paid = FakeProvider().make_event("pay-restore", OWNER, "start", 69000, "succeeded")
        with patch("billing.service._now", return_value=NOW + 29 * DAY):
            result = apply_payment(paid)
        self.assertTrue(result["applied"])
        sub = current_subscription(OWNER, now=NOW + 29 * DAY)
        self.assertEqual(sub["plan_code"], "start")
        self.assertEqual(sub["status"], "active")
        self.assertIsNone(grace_until(sub))

    def test_past_due_activates_lower_purchased_plan(self):
        subscribe(OWNER, "pro")
        mark_past_due(OWNER)
        event = FakeProvider().make_event("pay-lower", OWNER, "start", 69000, "succeeded")
        result = apply_payment(event)
        self.assertTrue(result["applied"])
        self.assertTrue(result["plan_changed"])
        sub = current_subscription(OWNER)
        self.assertEqual(sub["plan_code"], "start")
        self.assertEqual(sub["status"], "active")
        self.assertIsNone(grace_until(sub))


class StaleCallbackTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_subscribe_lower_plan_keeps_higher_plan(self):
        subscribed = subscribe(OWNER, "pro", now=NOW)
        stale = subscribe(OWNER, "start", now=NOW + DAY)
        self.assertEqual(stale["plan_code"], "pro")
        self.assertEqual(stale["period_start"], subscribed["period_start"])
        self.assertEqual(stale["period_end"], subscribed["period_end"])
        self.assertEqual(account(OWNER)["balance_rub"], 0)

    def test_stale_payment_callback_keeps_higher_plan(self):
        subscribe(OWNER, "pro", now=NOW)
        event = FakeProvider().make_event("pay-stale", OWNER, "start", 69000, "succeeded")
        result = apply_payment(event)
        self.assertTrue(result["applied"])
        self.assertFalse(result["plan_changed"])
        self.assertEqual(result["reason"], "plan_kept")
        sub = current_subscription(OWNER)
        self.assertEqual(sub["plan_code"], "pro")
        self.assertEqual(sub["period_start"], "2026-12-05T10:00:00Z")

    def test_higher_payment_callback_still_upgrades(self):
        subscribe(OWNER, "start", now=NOW)
        event = FakeProvider().make_event("pay-up", OWNER, "pro", 129000, "succeeded")
        result = apply_payment(event)
        self.assertTrue(result["applied"])
        self.assertTrue(result["plan_changed"])
        self.assertEqual(current_subscription(OWNER)["plan_code"], "pro")


class PlanSeedTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_init_seeds_every_plan(self):
        con = db.connect()
        try:
            rows = con.execute("SELECT * FROM plans").fetchall()
        finally:
            con.close()
        self.assertEqual({row["code"] for row in rows}, set(PLANS))
        self.assertEqual(len(rows), len(PLANS))

    def test_seed_is_idempotent(self):
        con = db.connect()
        try:
            seed(con)
            seed(con)
            count = con.execute("SELECT COUNT(*) FROM plans").fetchone()[0]
        finally:
            con.close()
        self.assertEqual(count, len(PLANS))

    def test_seed_skips_when_checksum_matches(self):
        con = db.connect()
        try:
            seed(con)
            before = con.total_changes
            seed(con)
            after = con.total_changes
        finally:
            con.close()
        self.assertEqual(after, before)

    def test_meta_stores_catalog_checksum(self):
        con = db.connect()
        try:
            row = con.execute(
                "SELECT value FROM billing_meta WHERE key=?", (CATALOG_META_KEY,)
            ).fetchone()
        finally:
            con.close()
        self.assertIsNotNone(row)
        self.assertEqual(row[0], catalog_checksum())

    def test_features_are_json_lists(self):
        con = db.connect()
        try:
            row = con.execute(
                "SELECT features FROM plans WHERE code='start'"
            ).fetchone()
        finally:
            con.close()
        features = json.loads(row["features"])
        self.assertIsInstance(features, list)
        self.assertEqual(features, PLANS["start"]["features"])

    def test_seed_restores_catalog_values(self):
        con = db.connect()
        try:
            con.execute("UPDATE plans SET price_rub=1 WHERE code='start'")
            con.execute(
                "UPDATE billing_meta SET value='stale' WHERE key=?",
                (CATALOG_META_KEY,),
            )
            con.commit()
            seed(con)
            row = con.execute(
                "SELECT price_rub, active FROM plans WHERE code='start'"
            ).fetchone()
        finally:
            con.close()
        self.assertEqual(row["price_rub"], 690)
        self.assertEqual(row["active"], 1)

    def test_reseed_updates_in_place_without_deleting_rows(self):
        con = db.connect()
        try:
            before = con.execute(
                "SELECT rowid FROM plans WHERE code='start'"
            ).fetchone()[0]
            con.execute(
                "UPDATE billing_meta SET value='stale' WHERE key=?",
                (CATALOG_META_KEY,),
            )
            con.commit()
            seed(con)
            after = con.execute(
                "SELECT rowid FROM plans WHERE code='start'"
            ).fetchone()[0]
        finally:
            con.close()
        self.assertEqual(after, before)


class ConcurrencyTest(TemporaryDatabaseTest, unittest.TestCase):
    """Параллельные вызовы не должны создавать две активные подписки."""

    def run_workers(self, owners: list[str], workers: int, operation) -> None:
        errors: list[BaseException] = []
        barrier = threading.Barrier(len(owners) * workers)

        def worker(owner: str) -> None:
            barrier.wait(timeout=30)
            try:
                operation(owner)
            except BaseException as exc:  # noqa: BLE001 — собрать и показать в тесте
                errors.append(exc)

        threads = [
            threading.Thread(target=worker, args=(owner,))
            for owner in owners
            for _ in range(workers)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        self.assertFalse(any(thread.is_alive() for thread in threads), "worker hung")
        self.assertEqual(errors, [])
        for owner in owners:
            self.assertEqual(active_subscription_count(owner), 1, owner)

    def test_concurrent_current_subscription_creates_one_row(self):
        owners = [f"race-current-{i}" for i in range(6)]
        self.run_workers(owners, 3, lambda owner: current_subscription(owner))

    def test_concurrent_subscribe_creates_one_row(self):
        owners = [f"race-subscribe-{i}" for i in range(6)]
        self.run_workers(
            owners, 2, lambda owner: subscribe(owner, "start", now=NOW)
        )


class DatabaseIsolationTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_uses_temporary_database(self):
        self.assertNotEqual(db.db_path(), db.DEFAULT_DB)
        self.assertTrue(str(db.db_path()).startswith(tempfile.gettempdir()))

    def test_database_starts_empty(self):
        self.assertEqual(subscription_count(OWNER), 0)
        self.assertIsNone(
            db.query_one("SELECT * FROM billing_accounts WHERE owner=?", (OWNER,))
        )


if __name__ == "__main__":
    unittest.main()
