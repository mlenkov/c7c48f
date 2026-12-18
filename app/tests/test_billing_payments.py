"""Task 5 gate: платёжный провайдер, Альфа-Банк и идемпотентное применение.

Сеть не используется: `urllib.request.urlopen` подменяется фейковым ответом.
Суммы в `payments.amount_rub` — целые копейки, несмотря на историческое имя
колонки (см. `storage.db.SCHEMA`).
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import unittest
import urllib.error
import urllib.parse
from unittest.mock import patch

from billing.alfabank import AlfaBankProvider
from billing.payments import FakeProvider, PaymentError, PaymentProvider, to_kopecks
from billing.service import (
    admin_overview,
    apply_payment,
    current_subscription,
    subscribe,
)
from storage import db
from tests.db_isolation import TemporaryDatabaseTest
from webapp import create_app

OWNER = "payments-test-owner"
GATEWAY = "https://sandbox.alfabank.test/pay"
PASSWORD = "not-a-real-secret"
CALLBACK = "/billing/callback/alfabank"
ALFA_ENV = {
    "ALFABANK_GATEWAY": GATEWAY,
    "ALFABANK_USERNAME": "demo",
    "ALFABANK_PASSWORD": PASSWORD,
    "ALFABANK_RETURN_URL": "https://mais.example/billing/return",
}


class FakeResponse:
    """Минимальный ответ `urlopen`: read/context manager."""

    def __init__(self, payload: str):
        self._payload = payload.encode("utf-8")

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _json(payload: dict) -> FakeResponse:
    return FakeResponse(json.dumps(payload))


def payments(owner: str = OWNER) -> list:
    """Строки платежей владельца."""
    return db.query("SELECT * FROM payments WHERE owner=? ORDER BY created_at", (owner,))


def register(provider: AlfaBankProvider, plan_code: str = "start") -> dict:
    """Создать платёж через `register.do` с фейковым транспортом."""
    with patch(
        "urllib.request.urlopen",
        return_value=_json(
            {"errorCode": "0", "orderId": "order-1", "formUrl": "https://bank.test/pay/order-1"}
        ),
    ):
        return provider.create_payment(OWNER, plan_code, 69000, ALFA_ENV["ALFABANK_RETURN_URL"])


class FakeProviderTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_protocol_shape(self):
        provider = FakeProvider()
        self.assertIsInstance(provider, PaymentProvider)

    def test_round_trip_creates_payment_and_activates_plan(self):
        provider = FakeProvider()
        created = provider.create_payment(OWNER, "start", 69000, "https://mais.example/return")
        self.assertTrue(created["payment_id"].startswith("pay-"))
        event = provider.make_event(
            created["payment_id"], OWNER, "start", 69000, "succeeded",
            external_id=created["external_id"],
        )
        result = apply_payment(event)
        self.assertTrue(result["applied"])
        self.assertEqual(current_subscription(OWNER)["plan_code"], "start")
        rows = payments()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "succeeded")
        self.assertEqual(rows[0]["amount_rub"], 69000)
        self.assertEqual(rows[0]["external_id"], created["external_id"])

    def test_kopecks_conversion(self):
        self.assertEqual(to_kopecks(690), 69000)
        self.assertEqual(to_kopecks("1290.5"), 129050)
        with self.assertRaises(ValueError):
            to_kopecks("not-money")


class PlanAmountBindingTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_fake_provider_accepts_exact_plan_price(self):
        created = FakeProvider().create_payment(
            OWNER, "pro", 129000, "https://mais.example/return"
        )
        self.assertEqual(payments()[0]["amount_rub"], 129000)
        self.assertEqual(payments()[0]["status"], "pending")
        self.assertTrue(created["external_id"])

    def test_fake_provider_rejects_wrong_amount(self):
        with self.assertRaises(PaymentError) as caught:
            FakeProvider().create_payment(
                OWNER, "pro", 129001, "https://mais.example/return"
            )
        self.assertEqual(caught.exception.code, "invalid_amount")
        self.assertEqual(payments(), [])


class ApplyPaymentTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_duplicate_callback_is_idempotent(self):
        provider = FakeProvider()
        event = provider.make_event("pay-1", OWNER, "start", 69000, "succeeded")
        first = apply_payment(event)
        second = apply_payment(event)
        self.assertTrue(first["applied"])
        self.assertEqual(
            second,
            {"applied": False, "reason": "duplicate", "plan_changed": False},
        )
        self.assertEqual(len(payments()), 1)

    def test_duplicate_does_not_extend_period(self):
        provider = FakeProvider()
        event = provider.make_event("pay-1", OWNER, "start", 69000, "succeeded")
        apply_payment(event)
        period_end = current_subscription(OWNER)["period_end"]
        apply_payment(event)
        self.assertEqual(current_subscription(OWNER)["period_end"], period_end)

    def test_succeeded_activates_plan(self):
        provider = FakeProvider()
        result = apply_payment(
            provider.make_event("pay-2", OWNER, "pro", 129000, "succeeded")
        )
        self.assertEqual(result, {"applied": True, "plan_changed": True})
        self.assertEqual(current_subscription(OWNER)["plan_code"], "pro")

    def test_failed_status_changes_nothing(self):
        provider = FakeProvider()
        result = apply_payment(
            provider.make_event("pay-3", OWNER, "start", 69000, "failed")
        )
        self.assertEqual(
            result,
            {"applied": False, "reason": "not_succeeded", "plan_changed": False},
        )
        self.assertEqual(current_subscription(OWNER)["plan_code"], "free")
        self.assertEqual(payments(), [])

    def test_unknown_plan_changes_nothing(self):
        provider = FakeProvider()
        result = apply_payment(
            provider.make_event("pay-4", OWNER, "free", 0, "succeeded")
        )
        self.assertEqual(
            result,
            {"applied": False, "reason": "invalid_plan", "plan_changed": False},
        )
        self.assertEqual(payments(), [])
        self.assertEqual(current_subscription(OWNER)["plan_code"], "free")

    def test_pending_row_is_updated_not_duplicated(self):
        provider = FakeProvider()
        created = provider.create_payment(OWNER, "start", 69000, "https://mais.example/return")
        event = provider.make_event(
            created["payment_id"], OWNER, "start", 69000, "succeeded",
            external_id=created["external_id"],
        )
        self.assertTrue(apply_payment(event)["applied"])
        rows = payments()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "succeeded")
        self.assertIsNotNone(rows[0]["paid_at"])
        self.assertRegex(rows[0]["paid_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

    def test_amount_mismatch_with_pending_row_is_rejected(self):
        provider = FakeProvider()
        created = provider.create_payment(OWNER, "start", 69000, "https://mais.example/return")
        event = provider.make_event(
            created["payment_id"], OWNER, "start", 1, "succeeded",
            external_id=created["external_id"],
        )
        result = apply_payment(event)
        self.assertEqual(
            result,
            {"applied": False, "reason": "payment_mismatch", "plan_changed": False},
        )
        self.assertEqual(payments()[0]["status"], "pending")
        self.assertEqual(current_subscription(OWNER)["plan_code"], "free")

    def test_duplicate_repairs_subscription_lost_between_payment_and_activation(self):
        provider = FakeProvider()
        event = provider.make_event("pay-heal", OWNER, "start", 69000, "succeeded")
        self.assertTrue(apply_payment(event)["applied"])
        payment = payments()[0]
        db.execute("DELETE FROM subscriptions WHERE owner=?", (OWNER,))
        # Реалистичный сценарий: после падения любой запрос мог создать Free.
        self.assertEqual(current_subscription(OWNER)["plan_code"], "free")

        result = apply_payment(event)

        self.assertEqual(
            result,
            {
                "applied": False,
                "reason": "duplicate",
                "plan_changed": True,
                "activated": True,
            },
        )
        sub = current_subscription(OWNER)
        self.assertEqual(sub["plan_code"], "start")
        self.assertEqual(sub["period_start"], payment["paid_at"])
        self.assertEqual(len(payments()), 1)

    def test_repair_does_not_downgrade_existing_active_plan(self):
        provider = FakeProvider()
        event = provider.make_event("pay-old", OWNER, "start", 69000, "succeeded")
        apply_payment(event)
        subscribe(OWNER, "pro")
        result = apply_payment(event)
        self.assertEqual(
            result,
            {"applied": False, "reason": "duplicate", "plan_changed": False},
        )
        self.assertEqual(current_subscription(OWNER)["plan_code"], "pro")

    def test_repair_failure_returns_activation_failed(self):
        provider = FakeProvider()
        event = provider.make_event("pay-repair-fail", OWNER, "start", 69000, "succeeded")
        self.assertTrue(apply_payment(event)["applied"])
        db.execute("DELETE FROM subscriptions WHERE owner=?", (OWNER,))
        self.assertEqual(current_subscription(OWNER)["plan_code"], "free")
        with patch("billing.service.subscribe", side_effect=RuntimeError("db down")):
            result = apply_payment(event)
        self.assertEqual(
            result,
            {
                "applied": False,
                "reason": "activation_failed",
                "plan_changed": False,
            },
        )
        self.assertEqual(current_subscription(OWNER)["plan_code"], "free")


class RefundTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_bank_refund_marks_payment_and_excludes_revenue(self):
        provider = FakeProvider()
        paid = provider.make_event("pay-refund-1", OWNER, "start", 69000, "succeeded")
        self.assertTrue(apply_payment(paid)["applied"])
        self.assertEqual(admin_overview()["payments_30d"], 690)

        refunded = provider.make_event("pay-refund-1", OWNER, "start", 69000, "refunded")
        result = apply_payment(refunded)

        self.assertTrue(result["applied"])
        self.assertEqual(result["reason"], "refunded")
        self.assertEqual(payments()[0]["status"], "refunded")
        self.assertEqual(admin_overview()["payments_30d"], 0)
        # Подписку автоматически не отзываем: правила возврата — вне волны.
        self.assertEqual(current_subscription(OWNER)["plan_code"], "start")

    def test_repeated_refund_is_idempotent(self):
        provider = FakeProvider()
        event = provider.make_event("pay-refund-2", OWNER, "start", 69000, "succeeded")
        apply_payment(event)
        refunded = provider.make_event("pay-refund-2", OWNER, "start", 69000, "refunded")
        self.assertTrue(apply_payment(refunded)["applied"])
        second = apply_payment(refunded)
        self.assertEqual(second["reason"], "duplicate")
        self.assertEqual(len(payments()), 1)


class AlfaBankCreateTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_register_sends_kopecks_and_records_pending(self):
        provider = AlfaBankProvider.from_env_with(ALFA_ENV)
        with patch(
            "urllib.request.urlopen",
            return_value=_json(
                {"errorCode": "0", "orderId": "order-1",
                 "formUrl": "https://bank.test/pay/order-1"}
            ),
        ) as call:
            created = provider.create_payment(
                OWNER, "start", 69000, "https://mais.example/return"
            )
        req = call.call_args.args[0]
        self.assertEqual(req.full_url, GATEWAY + "/register.do")
        sent = urllib.parse.parse_qs(req.data.decode("utf-8"))
        self.assertEqual(sent["amount"], ["69000"])
        self.assertEqual(sent["userName"], ["demo"])
        self.assertEqual(sent["password"], [PASSWORD])
        self.assertEqual(sent["returnUrl"], ["https://mais.example/return"])
        self.assertEqual(len(sent["orderNumber"][0]), len(created["payment_id"]))
        self.assertEqual(created["external_id"], "order-1")
        self.assertEqual(created["form_url"], "https://bank.test/pay/order-1")
        rows = payments()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["provider"], "alfabank")
        self.assertEqual(rows[0]["status"], "pending")
        self.assertEqual(rows[0]["external_id"], "order-1")
        self.assertEqual(rows[0]["amount_rub"], 69000)

    def test_register_error_code_raises(self):
        provider = AlfaBankProvider.from_env_with(ALFA_ENV)
        with patch(
            "urllib.request.urlopen", return_value=_json({"errorCode": "5"})
        ):
            with self.assertRaises(PaymentError) as caught:
                provider.create_payment(OWNER, "start", 69000, "https://mais.example/return")
        self.assertEqual(caught.exception.code, "provider_error")
        rows = payments()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "failed")
        self.assertEqual(rows[0]["external_id"], "")

    def test_network_error_is_provider_unavailable_and_leaves_no_payable_orphan(self):
        provider = AlfaBankProvider.from_env_with(ALFA_ENV)
        with patch(
            "urllib.request.urlopen",
            side_effect=urllib.error.URLError("connection refused"),
        ):
            with self.assertRaises(PaymentError) as caught:
                provider.create_payment(OWNER, "start", 69000, "https://mais.example/return")
        self.assertEqual(caught.exception.code, "provider_unavailable")
        rows = payments()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "failed")
        self.assertEqual(rows[0]["external_id"], "")
        columns = {row["name"] for row in db.query("PRAGMA table_info(payments)")}
        self.assertNotIn("form_url", columns)

    def test_accepts_pro_plan_price(self):
        provider = AlfaBankProvider.from_env_with(ALFA_ENV)
        with patch(
            "urllib.request.urlopen",
            return_value=_json(
                {"errorCode": "0", "orderId": "order-pro",
                 "formUrl": "https://bank.test/pay/order-pro"}
            ),
        ):
            created = provider.create_payment(
                OWNER, "pro", 129000, "https://mais.example/return"
            )
        self.assertEqual(created["external_id"], "order-pro")
        self.assertEqual(payments()[0]["amount_rub"], 129000)

    def test_rejects_one_kopeck_wrong_amount_without_network(self):
        provider = AlfaBankProvider.from_env_with(ALFA_ENV)
        with patch(
            "urllib.request.urlopen", side_effect=AssertionError("network call")
        ):
            with self.assertRaises(PaymentError) as caught:
                provider.create_payment(
                    OWNER, "pro", 129001, "https://mais.example/return"
                )
        self.assertEqual(caught.exception.code, "invalid_amount")
        self.assertEqual(payments(), [])


class AlfaBankStatusTest(TemporaryDatabaseTest, unittest.TestCase):
    def status(self, payload: dict) -> dict:
        provider = AlfaBankProvider.from_env_with(ALFA_ENV)
        with patch("urllib.request.urlopen", return_value=_json(payload)):
            return provider.fetch_status("order-1")

    def test_paid_status(self):
        result = self.status(
            {"errorCode": "0", "orderStatus": "2", "amount": "69000",
             "orderNumber": "pay-1"}
        )
        self.assertTrue(result["paid"])
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["amount_rub"], 69000)

    def test_held_status_is_not_paid(self):
        result = self.status({"errorCode": "0", "orderStatus": "1", "amount": "69000"})
        self.assertFalse(result["paid"])
        self.assertEqual(result["status"], "pending")

    def test_declined_status(self):
        result = self.status({"errorCode": "0", "orderStatus": "6"})
        self.assertFalse(result["paid"])
        self.assertEqual(result["status"], "failed")

    def test_refunded_status(self):
        result = self.status({"errorCode": "0", "orderStatus": "4"})
        self.assertFalse(result["paid"])
        self.assertEqual(result["status"], "refunded")

    def test_nonzero_error_code_raises(self):
        with self.assertRaises(PaymentError) as caught:
            self.status({"errorCode": "5", "errorMessage": "Access denied"})
        self.assertEqual(caught.exception.code, "provider_error")

    def test_http_error_raises(self):
        provider = AlfaBankProvider.from_env_with(ALFA_ENV)
        error = urllib.error.HTTPError(
            GATEWAY + "/getOrderStatusExtended.do", 500, "boom", {},
            io.BytesIO(b"failure"),
        )
        with patch("urllib.request.urlopen", side_effect=error):
            with self.assertRaises(PaymentError) as caught:
                provider.fetch_status("order-1")
        self.assertEqual(caught.exception.code, "provider_error")

    def test_invalid_json_raises(self):
        provider = AlfaBankProvider.from_env_with(ALFA_ENV)
        with patch("urllib.request.urlopen", return_value=FakeResponse("not-json")):
            with self.assertRaises(PaymentError) as caught:
                provider.fetch_status("order-1")
        self.assertEqual(caught.exception.code, "provider_error")


class VerifyCallbackTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_callback_body_is_never_trusted(self):
        provider = AlfaBankProvider.from_env_with(ALFA_ENV)
        created = register(provider)
        with patch.object(
            AlfaBankProvider,
            "fetch_status",
            return_value={"paid": False, "status": "failed", "order_status": 6,
                          "amount_rub": 69000, "order_number": created["payment_id"]},
        ) as fetch:
            event = provider.verify_callback(
                {}, {"orderId": "order-1", "status": "succeeded", "amount": "69000"}
            )
        fetch.assert_called_once_with("order-1")
        self.assertEqual(event["status"], "failed")
        result = apply_payment(event)
        self.assertEqual(
            result,
            {"applied": False, "reason": "not_succeeded", "plan_changed": False},
        )
        self.assertEqual(current_subscription(OWNER)["plan_code"], "free")

    def test_missing_order_id_is_rejected_without_network(self):
        provider = AlfaBankProvider.from_env_with(ALFA_ENV)
        with patch(
            "urllib.request.urlopen", side_effect=AssertionError("network call")
        ):
            with self.assertRaises(PaymentError) as caught:
                provider.verify_callback({}, {"status": "succeeded"})
        self.assertEqual(caught.exception.code, "invalid_callback")

    def test_unknown_order_is_rejected(self):
        provider = AlfaBankProvider.from_env_with(ALFA_ENV)
        with patch(
            "urllib.request.urlopen", side_effect=AssertionError("network call")
        ):
            with self.assertRaises(PaymentError) as caught:
                provider.verify_callback({}, {"orderId": "order-unknown"})
        self.assertEqual(caught.exception.code, "unknown_payment")

    def test_amount_mismatch_is_rejected(self):
        provider = AlfaBankProvider.from_env_with(ALFA_ENV)
        register(provider)
        with patch.object(
            AlfaBankProvider,
            "fetch_status",
            return_value={"paid": True, "status": "succeeded", "order_status": 2,
                          "amount_rub": 100, "order_number": "pay-1"},
        ):
            with self.assertRaises(PaymentError) as caught:
                provider.verify_callback({}, {"orderId": "order-1"})
        self.assertEqual(caught.exception.code, "invalid_amount")

    def test_callback_hashes_payload_and_keeps_owner_from_pending_row(self):
        provider = AlfaBankProvider.from_env_with(ALFA_ENV)
        created = register(provider)
        with patch.object(
            AlfaBankProvider,
            "fetch_status",
            return_value={"paid": True, "status": "succeeded", "order_status": 2,
                          "amount_rub": 69000, "order_number": created["payment_id"]},
        ):
            event = provider.verify_callback({}, {"orderId": "order-1", "pan": "4111"})
        self.assertEqual(event["owner"], OWNER)
        self.assertEqual(event["plan_code"], "start")
        self.assertEqual(event["amount_rub"], 69000)
        self.assertEqual(event["status"], "succeeded")
        self.assertRegex(event["raw_sha256"], r"^[0-9a-f]{64}$")


class CallbackRouteTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.app = create_app()
        self.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        self.client = self.app.test_client()
        # Dormant guard requires billing flag on for callback route to operate.
        self._billing_flag = patch.dict(os.environ, {"MAIS_MCP_BILLING_ENABLED": "true"})
        self._billing_flag.start()
        self.addCleanup(self._billing_flag.stop)

    def post(self, payload, **kwargs):
        return self.client.post(CALLBACK, json=payload, **kwargs)

    def test_unconfigured_returns_503(self):
        empty = {
            "ALFABANK_GATEWAY": "",
            "ALFABANK_USERNAME": "",
            "ALFABANK_PASSWORD": "",
            "ALFABANK_TOKEN": "",
        }
        with patch.dict(os.environ, empty):
            response = self.post({"orderId": "order-1"})
        self.assertEqual(response.status_code, 503)

    def test_empty_body_returns_400(self):
        with patch.dict(os.environ, ALFA_ENV):
            response = self.post({})
        self.assertEqual(response.status_code, 400)

    def test_unknown_order_returns_400(self):
        with patch.dict(os.environ, ALFA_ENV):
            response = self.post({"orderId": "order-unknown"})
        self.assertEqual(response.status_code, 400)

    def test_provider_failure_returns_500(self):
        with patch.dict(os.environ, ALFA_ENV):
            register(AlfaBankProvider.from_env_with(ALFA_ENV))
            with patch.object(
                AlfaBankProvider,
                "fetch_status",
                side_effect=PaymentError("provider_unavailable", "bank down"),
            ):
                response = self.post({"orderId": "order-1"})
        self.assertEqual(response.status_code, 500)

    def test_paid_callback_activates_and_duplicate_returns_200(self):
        with patch.dict(os.environ, ALFA_ENV):
            register(AlfaBankProvider.from_env_with(ALFA_ENV))
            with patch.object(
                AlfaBankProvider,
                "fetch_status",
                return_value={"paid": True, "status": "succeeded", "order_status": 2,
                              "amount_rub": 69000, "order_number": "pay-1"},
            ):
                first = self.post({"orderId": "order-1"})
                second = self.post({"orderId": "order-1"})
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.get_json(), {"status": "ok"})
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.get_json(), {"status": "duplicate"})
        self.assertEqual(current_subscription(OWNER)["plan_code"], "start")

    def test_form_urlencoded_callback_is_accepted(self):
        with patch.dict(os.environ, ALFA_ENV):
            register(AlfaBankProvider.from_env_with(ALFA_ENV))
            with patch.object(
                AlfaBankProvider,
                "fetch_status",
                return_value={"paid": True, "status": "succeeded", "order_status": 2,
                              "amount_rub": 69000, "order_number": "pay-1"},
            ):
                response = self.client.post(
                    CALLBACK,
                    data={"orderId": "order-1"},
                    content_type="application/x-www-form-urlencoded",
                )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"status": "ok"})
        self.assertEqual(current_subscription(OWNER)["plan_code"], "start")

    def test_failed_payment_returns_200_and_changes_nothing(self):
        with patch.dict(os.environ, ALFA_ENV):
            register(AlfaBankProvider.from_env_with(ALFA_ENV))
            with patch.object(
                AlfaBankProvider,
                "fetch_status",
                return_value={"paid": False, "status": "failed", "order_status": 6,
                              "amount_rub": 69000, "order_number": "pay-1"},
            ):
                response = self.post({"orderId": "order-1"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "ignored")
        self.assertEqual(current_subscription(OWNER)["plan_code"], "free")

    def test_optional_ip_allowlist_rejects_other_addresses(self):
        with patch.dict(os.environ, dict(ALFA_ENV, ALFABANK_CALLBACK_IPS="10.0.0.1")):
            response = self.post({"orderId": "order-1"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(payments(), [])

    def test_forwarded_for_is_trusted_behind_loopback_proxy(self):
        with patch.dict(os.environ, dict(ALFA_ENV, ALFABANK_CALLBACK_IPS="10.0.0.1")):
            response = self.client.post(
                CALLBACK,
                json={"orderId": "order-unknown"},
                headers={"X-Forwarded-For": "10.0.0.1, 172.16.0.1"},
            )
        # IP разрешён, дальше неизвестный заказ → 400, но не 403.
        self.assertEqual(response.status_code, 400)

    def test_forwarded_for_is_ignored_from_remote_address(self):
        with patch.dict(os.environ, dict(ALFA_ENV, ALFABANK_CALLBACK_IPS="10.0.0.1")):
            response = self.client.post(
                CALLBACK,
                json={"orderId": "order-unknown"},
                headers={"X-Forwarded-For": "10.0.0.1"},
                environ_base={"REMOTE_ADDR": "192.0.2.5"},
            )
        self.assertEqual(response.status_code, 403)

    def test_successful_repair_returns_200(self):
        with patch.dict(os.environ, ALFA_ENV):
            register(AlfaBankProvider.from_env_with(ALFA_ENV))
            paid = {
                "paid": True, "status": "succeeded", "order_status": 2,
                "amount_rub": 69000, "order_number": "pay-1",
            }
            with patch.object(AlfaBankProvider, "fetch_status", return_value=paid):
                self.assertEqual(self.post({"orderId": "order-1"}).status_code, 200)
            db.execute("DELETE FROM subscriptions WHERE owner=?", (OWNER,))
            self.assertEqual(current_subscription(OWNER)["plan_code"], "free")
            with patch.object(AlfaBankProvider, "fetch_status", return_value=paid):
                response = self.post({"orderId": "order-1"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"status": "duplicate"})
        self.assertEqual(current_subscription(OWNER)["plan_code"], "start")

    def test_repair_failure_returns_500_so_bank_retries(self):
        with patch.dict(os.environ, ALFA_ENV):
            register(AlfaBankProvider.from_env_with(ALFA_ENV))
            paid = {
                "paid": True, "status": "succeeded", "order_status": 2,
                "amount_rub": 69000, "order_number": "pay-1",
            }
            with patch.object(AlfaBankProvider, "fetch_status", return_value=paid):
                self.assertEqual(self.post({"orderId": "order-1"}).status_code, 200)
            db.execute("DELETE FROM subscriptions WHERE owner=?", (OWNER,))
            self.assertEqual(current_subscription(OWNER)["plan_code"], "free")
            with patch.object(AlfaBankProvider, "fetch_status", return_value=paid), \
                    patch("billing.service.subscribe", side_effect=RuntimeError("db down")):
                response = self.post({"orderId": "order-1"})
        self.assertEqual(response.status_code, 500)
        self.assertEqual(current_subscription(OWNER)["plan_code"], "free")

    def test_activation_failure_returns_500_and_rolls_back(self):
        with patch.dict(os.environ, ALFA_ENV):
            register(AlfaBankProvider.from_env_with(ALFA_ENV))
            with patch.object(
                AlfaBankProvider,
                "fetch_status",
                return_value={"paid": True, "status": "succeeded", "order_status": 2,
                              "amount_rub": 69000, "order_number": "pay-1"},
            ), patch("billing.service.subscribe", side_effect=RuntimeError("db down")):
                response = self.post({"orderId": "order-1"})
        self.assertEqual(response.status_code, 500)
        row = payments()[0]
        self.assertEqual(row["status"], "pending")
        self.assertIsNotNone(row["paid_at"])
        self.assertRegex(row["raw_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(current_subscription(OWNER)["plan_code"], "free")

    def test_callback_does_not_log_secrets_or_body(self):
        payload = {"orderId": "order-1", "password": PASSWORD,
                   "pan": "4111111111111111"}
        raw = json.dumps(payload)
        with patch.dict(os.environ, ALFA_ENV):
            register(AlfaBankProvider.from_env_with(ALFA_ENV))
            with patch.object(
                AlfaBankProvider,
                "fetch_status",
                return_value={"paid": True, "status": "succeeded", "order_status": 2,
                              "amount_rub": 69000, "order_number": "pay-1"},
            ), self.assertLogs(level="INFO") as captured:
                response = self.client.post(
                    CALLBACK, data=raw, content_type="application/json"
                )
        self.assertEqual(response.status_code, 200)
        text = "\n".join(captured.output)
        self.assertNotIn(PASSWORD, text)
        self.assertNotIn("4111111111111111", text)
        row = payments()[0]
        self.assertEqual(row["raw_sha256"], hashlib.sha256(raw.encode("utf-8")).hexdigest())
        self.assertNotIn("4111111111111111", row["raw_sha256"])


class FromEnvTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_missing_credentials_means_unconfigured(self):
        with patch.dict(
            os.environ, {"ALFABANK_GATEWAY": GATEWAY, "ALFABANK_USERNAME": "demo",
                         "ALFABANK_PASSWORD": "", "ALFABANK_TOKEN": ""}
        ):
            self.assertIsNone(AlfaBankProvider.from_env())

    def test_token_is_accepted_instead_of_password(self):
        with patch.dict(
            os.environ, {"ALFABANK_GATEWAY": GATEWAY, "ALFABANK_USERNAME": "demo",
                         "ALFABANK_PASSWORD": "", "ALFABANK_TOKEN": "token-value",
                         "ALFABANK_RETURN_URL": "https://mais.example/return"}
        ):
            provider = AlfaBankProvider.from_env()
        self.assertIsNotNone(provider)

    def test_plain_http_gateway_rejected_for_remote_host(self):
        with self.assertRaises(PaymentError) as caught:
            AlfaBankProvider.from_env_with(
                dict(ALFA_ENV, ALFABANK_GATEWAY="http://bank.example/pay")
            )
        self.assertEqual(caught.exception.code, "not_configured")

    def test_http_localhost_gateway_is_allowed(self):
        provider = AlfaBankProvider.from_env_with(
            dict(ALFA_ENV, ALFABANK_GATEWAY="http://127.0.0.1:8080/pay")
        )
        self.assertEqual(provider.gateway, "http://127.0.0.1:8080/pay")

    def test_password_whitespace_is_preserved(self):
        provider = AlfaBankProvider.from_env_with(
            dict(ALFA_ENV, ALFABANK_PASSWORD="  pass with spaces  ")
        )
        self.assertEqual(provider.password, "  pass with spaces  ")

    def test_token_whitespace_is_preserved(self):
        provider = AlfaBankProvider.from_env_with(
            dict(ALFA_ENV, ALFABANK_PASSWORD="", ALFABANK_TOKEN=" token ")
        )
        self.assertEqual(provider.token, " token ")


if __name__ == "__main__":
    unittest.main()
