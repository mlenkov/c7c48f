"""Task 7–8 gate: тарифы, `/billing` и owner-scoped billing JSON."""

from __future__ import annotations

import json
import os
import re
import unittest
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse
from unittest.mock import patch

from auth import users
from auth.api_tokens import create as create_api_token
from billing.plans import PLANS
from billing.service import (
    admin_overview,
    change_plan,
    current_subscription,
    mark_past_due,
    payments_for,
    subscribe,
    usage_summary,
)
from jinja2 import StrictUndefined
from storage import db
from tests.db_isolation import TemporaryDatabaseTest
from webapp import create_app
from webapp.security import login_redirect
import webapp.views.public as public_view


# Одна-две закреплённые строки: ловят регрессию форматирования, даже если
# каталог останется прежним.
GOLDEN_PRICE = "1 290 ₽"
GOLDEN_LIMIT = "15 000 units в месяц"

CARD_RE = re.compile(r'<article class="card[^"]*"[^>]*>(.*?)</article>', re.S)
TITLE_RE = re.compile(r'<h3 class="card-title">(.*?)</h3>')


def grouped(value: int) -> str:
    """Тот же ru-style разделитель разрядов, что и в `pricing_plans()`."""
    return f"{value:,}".replace(",", " ")


def expected_plan(plan: dict) -> dict:
    limits = []
    for label, key in (("в день", "daily_units"),
                       ("в неделю", "weekly_units"),
                       ("в месяц", "monthly_units")):
        value = plan[key]
        if value is not None:
            limits.append(f"{grouped(value)} units {label}")
    return {
        "price": f"{grouped(plan['price_rub'])} ₽",
        "period": ("навсегда" if plan["price_rub"] == 0
                   else f"за {plan['period_days']} дней"),
        "limits": limits,
        "features": sum(1 for code in plan["features"]
                        if code != "unlimited_integrations"),
    }


class PricingPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)

    def _body(self, client=None) -> str:
        response = (client or self.app.test_client()).get("/pricing")
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    @staticmethod
    def _cards(body: str) -> dict[str, str]:
        cards = {}
        for chunk in CARD_RE.findall(body):
            title = TITLE_RE.search(chunk)
            if title:
                cards[title.group(1)] = chunk
        return cards

    def test_pricing_page_is_public(self):
        self.assertEqual(self.app.test_client().get("/pricing").status_code, 200)

    def test_all_plans_render_from_catalog(self):
        cards = self._cards(self._body())
        expected_names = {plan["name"] for plan in PLANS.values()}
        self.assertEqual(set(cards), expected_names)
        self.assertEqual(len(cards), len(PLANS))
        for plan in PLANS.values():
            expected = expected_plan(plan)
            card = cards[plan["name"]]
            self.assertIn(f'<h3 class="card-title">{plan["name"]}</h3>', card)
            self.assertIn(expected["price"], card)
            self.assertIn(expected["period"], card)
            self.assertEqual(card.count('class="pricing-feature"'), expected["features"])
            for limit in expected["limits"]:
                self.assertIn(limit, card)
            self.assertIn("Без ограничения интеграций", card)

    def test_pinned_price_and_limit_formatting(self):
        body = self._body()
        self.assertIn(GOLDEN_PRICE, body)
        self.assertIn(GOLDEN_LIMIT, body)

    def test_free_card_has_daily_cap_and_unlimited_integrations(self):
        free = PLANS["free"]
        expected = expected_plan(free)
        card = self._cards(self._body())[free["name"]]
        self.assertEqual(len(expected["limits"]), 1)
        self.assertIn(expected["limits"][0], card)
        self.assertIn("Без ограничения интеграций", card)
        self.assertIn("навсегда", card)

    def test_feature_copy_comes_from_catalog_markers(self):
        cards = self._cards(self._body())
        self.assertIn("Отчёты и аналитика", cards["Старт"])
        self.assertIn("Изменения после подтверждения", cards["Про"])

    def test_price_renders_from_patched_catalog_not_literals(self):
        sentinel = {
            "code": "sentinel",
            "name": "Сентинел-тариф",
            "price_rub": 4321,
            "period_days": 30,
            "daily_units": 7,
            "weekly_units": None,
            "monthly_units": None,
            "features": ["read", "sentinel_feature", "unlimited_integrations"],
            "active": True,
        }
        with patch.dict(public_view.PLANS, {"sentinel": sentinel}, clear=True):
            body = self._body()
        self.assertIn("Сентинел-тариф", body)
        self.assertIn("4 321 ₽", body)
        self.assertIn("7 units в день", body)
        self.assertIn("sentinel feature", body)
        self.assertNotIn("Агентство", body)

    def test_heading_hierarchy_has_h2_before_cards(self):
        body = self._body()
        self.assertIn("Тарифы</h1>", body)
        self.assertIn('<h2 class="pricing-section-label">Выберите тариф</h2>', body)
        self.assertLess(body.index("<h1"), body.index("<h2"))
        self.assertLess(body.index("<h2"), body.index("<h3"))

    def test_guest_cta_leads_to_login_then_billing(self):
        body = self._body()
        self.assertIn('href="/login?next=/billing"', body)
        self.assertNotIn('href="/billing"', body)

    def test_authenticated_cta_leads_to_billing(self):
        client = self.app.test_client()
        with client.session_transaction() as sess:
            sess["owner"] = "pricing-test-owner"
        body = self._body(client)
        self.assertIn('href="/billing"', body)
        self.assertNotIn('href="/login?next=/billing"', body)

    def test_tariff_notice_is_shown_when_billing_off(self):
        with patch.dict(os.environ, {"MAIS_MCP_BILLING_ENABLED": "false"}):
            body = self._body()
        self.assertIn("Тарифы пока не активны", body)
        self.assertIn("оплата не подключена", body)

    def test_tariff_notice_is_hidden_when_billing_on(self):
        with patch.dict(os.environ, {"MAIS_MCP_BILLING_ENABLED": "true"}):
            body = self._body()
        self.assertNotIn("Тарифы пока не активны", body)

    def test_pricing_page_has_no_empty_cells(self):
        body = self._body()
        self.assertNotIn("None", body)
        self.assertNotIn("— units", body)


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


def seed_admin_billing(now: datetime) -> None:
    """Две платные подписки, past_due, Free, usage и платежи для /admin/billing."""
    subscribe("paid-start", "start", now=now)
    subscribe("paid-pro", "pro", now=now)
    subscribe("pastdue", "start", now=now)
    mark_past_due("pastdue", now=now)
    current_subscription("free-owner", now=now)

    add_usage("paid-start", "direct.report", 7, when=now)
    add_usage("paid-pro", "direct.report", 3, when=now)
    add_usage("free-owner", "metrica.stats", 5, when=now)
    add_usage("pastdue", "wordstat.tree", 2, when=now)
    # Вне 30-дневного окна: не должно попасть ни в usage_30d, ни в платежи.
    add_usage("paid-start", "direct.report", 100, when=now - timedelta(days=40))

    add_payment("paid-start", "pay-admin-1", "start", 69000, when=now)
    add_payment("paid-pro", "pay-admin-2", "pro", 129000, when=now)
    add_payment("pastdue", "pay-admin-failed", "start", 69000, "failed", when=now)
    add_payment("paid-start", "pay-admin-old", "start", 69000,
                when=now - timedelta(days=40))


class UsageSummaryTest(TemporaryDatabaseTest, unittest.TestCase):
    OWNER = "summary-owner"

    def test_summary_shape_and_owner_scope(self):
        add_usage(self.OWNER, "direct.report", 7)
        add_usage(self.OWNER, "metrica.stats", 3)
        add_usage("other-owner", "direct.report", 100)
        summary = usage_summary(self.OWNER)
        self.assertEqual(set(summary), {
            "days", "totals", "by_source", "by_action", "limits", "plan",
            "subscription",
        })
        self.assertEqual(summary["totals"]["units"], 10)
        self.assertEqual(summary["totals"]["calls"], 2)
        self.assertEqual(sum(d["total"] for d in summary["days"]), 10)
        self.assertEqual(len(summary["days"]), 30)
        self.assertEqual(
            {row["code"] for row in summary["by_source"]}, {"direct", "metrica"}
        )
        self.assertEqual(summary["plan"]["code"], "free")
        self.assertEqual(summary["subscription"]["plan_code"], "free")

    def test_free_has_single_daily_limit(self):
        add_usage(self.OWNER, "direct.report", 5)
        summary = usage_summary(self.OWNER)
        self.assertEqual([row["window"] for row in summary["limits"]], ["daily"])
        daily = summary["limits"][0]
        self.assertEqual(daily["limit"], 20)
        self.assertEqual(daily["used"], 5)
        self.assertEqual(daily["remaining"], 15)
        self.assertTrue(daily["reset_at"].endswith("Z"))

    def test_paid_plan_has_three_limits_with_monthly_window(self):
        subscribe(self.OWNER, "start")
        add_usage(self.OWNER, "direct.report", 5)
        summary = usage_summary(self.OWNER)
        self.assertEqual(
            [row["window"] for row in summary["limits"]],
            ["daily", "weekly", "monthly"],
        )
        self.assertEqual(summary["limits"][2]["limit"], 1200)

    def test_events_older_than_window_are_excluded(self):
        old = datetime.now(timezone.utc) - timedelta(days=40)
        add_usage(self.OWNER, "direct.report", 99, when=old)
        add_usage(self.OWNER, "direct.report", 4)
        summary = usage_summary(self.OWNER)
        self.assertEqual(summary["totals"]["units"], 4)

    def test_payments_for_is_owner_scoped_and_scrubbed(self):
        add_payment(self.OWNER, "pay-ownsecret")
        add_payment("other-owner", "pay-othersecret", plan_code="agency")
        rows = payments_for(self.OWNER)
        self.assertEqual([row["payment_id"] for row in rows], ["pay-ownsecret"])
        self.assertNotIn("external_id", rows[0])
        self.assertNotIn("raw_sha256", rows[0])
        self.assertNotIn("owner", rows[0])
        self.assertNotIn("subscription_id", usage_summary(self.OWNER)["subscription"])
        self.assertEqual(rows[0]["amount_unit"], "kopecks")


class BillingPageTest(TemporaryDatabaseTest, unittest.TestCase):
    OWNER = "billing-page-owner"

    def setUp(self):
        super().setUp()
        self.app = create_app()
        self.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        self.guest = self.app.test_client()
        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess["owner"] = self.OWNER
            sess.permanent = True
        self.api_token = create_api_token(self.OWNER, "billing-test")

    def _body(self, path: str = "/billing", client=None) -> str:
        response = (client or self.client).get(path)
        self.assertEqual(response.status_code, 200, path)
        return response.get_data(as_text=True)

    def test_guest_redirects_to_login_with_next(self):
        response = self.guest.get("/billing")
        self.assertEqual(response.status_code, 302)
        location = urlparse(response.headers["Location"])
        self.assertEqual(location.path, "/login")
        self.assertEqual(parse_qs(location.query)["next"], ["/billing"])

    def test_guest_json_requires_login(self):
        response = self.guest.get("/billing.json")
        self.assertEqual(response.status_code, 302)
        location = urlparse(response.headers["Location"])
        self.assertEqual(location.path, "/login")
        self.assertEqual(parse_qs(location.query)["next"], ["/billing.json"])

    def test_login_redirect_next_never_becomes_external(self):
        bad_next = ("//evil.com", "/\\evil.com", "%2F%2Fevil.com")
        for value in bad_next:
            with self.app.test_request_context(
                "/billing", query_string={"next": value}
            ):
                response = login_redirect()
            location = urlparse(response.headers["Location"])
            next_value = parse_qs(location.query)["next"][0]
            self.assertTrue(next_value.startswith("/"), value)
            self.assertFalse(next_value.startswith("//"), value)
            self.assertNotIn("\\", next_value, value)

            # После входа значение из login_redirect остаётся локальным.
            login = self.guest.post(
                "/login", data={"token": self.api_token, "next": next_value}
            )
            self.assertEqual(login.status_code, 303, value)
            target = login.headers["Location"]
            parsed = urlparse(target)
            self.assertFalse(parsed.scheme or parsed.netloc, (value, target))
            self.assertTrue(target.startswith("/"), (value, target))
            self.assertFalse(target.startswith("//"), (value, target))

    def test_login_rejects_external_next_values(self):
        for value in ("//evil.com", "/\\evil.com", "%2F%2Fevil.com"):
            login = self.guest.post(
                "/login", data={"token": self.api_token, "next": value}
            )
            self.assertEqual(login.status_code, 303, value)
            self.assertEqual(login.headers["Location"], "/integrations", value)

    def test_csrf_exempt_only_callback_view(self):
        from webapp.extensions import csrf
        from webapp.views.billing import bp as billing_bp

        def location(view):
            return f"{view.__module__}.{view.__name__}"

        callback = self.app.view_functions["billing.alfabank_callback"]
        page = self.app.view_functions["billing.billing_page"]
        self.assertIn(location(callback), csrf._exempt_views)
        self.assertNotIn(location(page), csrf._exempt_views)
        self.assertNotIn(billing_bp, csrf._exempt_blueprints)

    def test_owner_page_renders_free_plan(self):
        body = self._body()
        self.assertIn("Тариф и лимиты", body)
        self.assertIn("Free", body)
        self.assertEqual(body.count('class="billing-meter"'), 1)
        self.assertIn("Обзор", body)
        self.assertIn("Использование", body)
        self.assertIn("Платежи", body)

    def test_paid_plan_shows_three_meters(self):
        subscribe(self.OWNER, "start")
        body = self._body()
        self.assertEqual(body.count('class="billing-meter"'), 3)
        for label in ("День", "Неделя", "Месяц"):
            self.assertIn(label, body)

    def test_empty_usage_renders_without_chart_errors(self):
        body = self._body()
        self.assertIn("Пока нет вызовов", body)
        self.assertNotIn("NaN", body)
        self.assertNotIn("None", body)

    def test_zero_unit_calls_do_not_claim_empty_usage(self):
        add_usage(self.OWNER, "direct.status", 0)
        body = self._body()
        self.assertNotIn("Пока нет вызовов", body)
        self.assertIn("1 вызовов", body)
        self.assertIn("data-chart-scope", body)
        self.assertNotIn("NaN", body)

    def test_past_due_renders_badge_and_grace_date(self):
        subscribe(self.OWNER, "start")
        mark_past_due(self.OWNER)
        body = self._body()
        self.assertIn("Ожидает оплаты", body)
        self.assertIn("ожидает оплаты до", body)
        self.assertEqual(body.count('class="billing-meter"'), 3)

    def test_paid_plan_does_not_claim_auto_renewal(self):
        subscribe(self.OWNER, "start")
        body = self._body()
        self.assertIn("автоматического списания нет", body)
        self.assertNotIn("автопродление включено", body)

    def test_available_credit_is_shown(self):
        subscribe(self.OWNER, "start")
        change_plan(self.OWNER, "pro")
        body = self._body()
        self.assertIn("Доступный кредит", body)
        self.assertIn("к следующей оплате", body)

    def test_pending_downgrade_shows_transition_and_no_auto_renew(self):
        subscribe(self.OWNER, "pro")
        change_plan(self.OWNER, "start")
        body = self._body()
        self.assertIn("Не продлится", body)
        self.assertIn("переход на «Старт» — только после оплаты", body)
        self.assertNotIn("автопродление включено", body)
        self.assertEqual(body.count('class="billing-meter"'), 3)

    def test_expired_pending_downgrade_keeps_intent_on_free(self):
        subscribe(self.OWNER, "pro")
        change_plan(self.OWNER, "start")
        db.execute(
            "UPDATE subscriptions SET period_end=? WHERE owner=?",
            ("2020-01-01T00:00:00Z", self.OWNER),
        )
        body = self._body()
        self.assertIn("выбран тариф «Старт»: активируется после оплаты", body)

    def test_page_shows_top_actions_and_usage(self):
        add_usage(self.OWNER, "direct.report", 7)
        add_usage(self.OWNER, "direct.report", 2)
        add_usage(self.OWNER, "metrica.stats", 3)
        body = self._body()
        self.assertIn("direct.report", body)
        self.assertIn("metrica.stats", body)
        self.assertIn("Яндекс Директ", body)
        self.assertIn("12", body)

    def test_page_does_not_leak_other_owner_activity_or_payments(self):
        add_usage(self.OWNER, "direct.report", 1)
        add_usage("other-owner", "other.secret", 500)
        add_payment(self.OWNER, "pay-ownsecret")
        add_payment("other-owner", "pay-othersecret", plan_code="agency")
        body = self._body()
        self.assertNotIn("other.secret", body)
        self.assertNotIn("pay-othersecret", body)
        self.assertNotIn("raw-pay-ownsecret", body)
        self.assertNotIn("ext-pay-ownsecret", body)

    def test_json_is_owner_scoped_and_scrubbed(self):
        add_usage(self.OWNER, "direct.report", 4)
        add_usage("other-owner", "other.secret", 500)
        add_payment(self.OWNER, "pay-ownsecret")
        add_payment("other-owner", "pay-othersecret")
        response = self.client.get("/billing.json")
        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.get_data(as_text=True))
        self.assertEqual(payload["totals"]["units"], 4)
        self.assertEqual(
            [row["action_id"] for row in payload["by_action"]], ["direct.report"]
        )
        self.assertEqual(
            [row["payment_id"] for row in payload["payments"]], ["pay-ownsecret"]
        )
        self.assertEqual(payload["payments"][0]["amount_unit"], "kopecks")
        self.assertNotIn("owner", payload["subscription"])
        self.assertNotIn("subscription_id", payload["subscription"])
        text = response.get_data(as_text=True)
        self.assertNotIn("other.secret", text)
        self.assertNotIn("pay-othersecret", text)
        self.assertNotIn("ext-pay-ownsecret", text)
        self.assertNotIn("raw-pay-ownsecret", text)

    def test_navigation_places_billing_between_agent_and_tools(self):
        body = self._body()
        marker = 'class="mais-sidebar admin-sidebar"' if 'class="mais-sidebar admin-sidebar"' in body else 'class="admin-sidebar"'
        nav = body[body.index(marker):]
        self.assertIn("Тариф и лимиты", nav)
        self.assertLess(nav.index("Подключения"), nav.index("Тариф и лимиты"))
        self.assertLess(nav.index("Тариф и лимиты"), nav.index("Инструменты"))

    def test_payments_render_amount_and_plan(self):
        add_payment(self.OWNER, "pay-ownsecret", plan_code="start",
                    amount_kopecks=69000)
        body = self._body()
        self.assertIn("690 ₽", body)
        self.assertIn("Старт", body)
        self.assertIn("Оплачен", body)


class AdminOverviewTest(TemporaryDatabaseTest, unittest.TestCase):
    """Task 9: агрегаты `admin_overview()` — только активные платные в MRR."""

    def setUp(self):
        super().setUp()
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        seed_admin_billing(self.now)

    def test_aggregates_and_revenue_rules(self):
        overview = admin_overview(now=self.now)
        self.assertEqual(set(overview), {
            "active_paid", "free", "mrr_rub", "past_due", "payments_30d", "owners",
        })
        self.assertEqual(overview["active_paid"], 2)
        self.assertEqual(overview["free"], 1)
        self.assertEqual(overview["past_due"], 1)
        # 690 + 1290: Free не выручка, past_due считается отдельно.
        self.assertEqual(overview["mrr_rub"], 1980)
        # Успешные платежи за 30 дней: failed и платёж 40-дневной давности не входят.
        self.assertEqual(overview["payments_30d"], 1980)

    def test_owner_rows_have_only_allowed_fields(self):
        overview = admin_overview(now=self.now)
        rows = {row["owner"]: row for row in overview["owners"]}
        self.assertEqual(set(rows), {"paid-start", "paid-pro", "pastdue", "free-owner"})
        for row in rows.values():
            self.assertEqual(
                set(row), {"owner", "plan", "status", "period_end", "usage_30d"}
            )
        self.assertEqual(rows["paid-start"]["plan"], "start")
        self.assertEqual(rows["paid-start"]["status"], "active")
        self.assertTrue(rows["paid-start"]["period_end"].endswith("Z"))
        self.assertEqual(rows["paid-start"]["usage_30d"], 7)
        self.assertEqual(rows["paid-pro"]["usage_30d"], 3)
        self.assertEqual(rows["free-owner"]["plan"], "free")
        self.assertIsNone(rows["free-owner"]["period_end"])
        self.assertEqual(rows["free-owner"]["usage_30d"], 5)
        self.assertEqual(rows["pastdue"]["status"], "past_due")

    def test_past_due_rows_are_reported_first(self):
        overview = admin_overview(now=self.now)
        self.assertEqual(overview["owners"][0]["owner"], "pastdue")

    def test_payments_are_whole_rubles(self):
        add_payment("paid-start", "pay-admin-fraction", "start", 12345, when=self.now)
        overview = admin_overview(now=self.now)
        # 198000 + 12345 копеек → 2103 целых рубля (копейки отброшены).
        self.assertIsInstance(overview["payments_30d"], int)
        self.assertEqual(overview["payments_30d"], 2103)


class AdminBillingPageTest(TemporaryDatabaseTest, unittest.TestCase):
    """Task 9: `GET /admin/billing` и `/admin/billing.json` только для админа."""

    ADMIN = "admin-billing"
    PLAIN = "plain-user"

    def setUp(self):
        super().setUp()
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        seed_admin_billing(self.now)
        # Личные данные не должны попасть ни на страницу, ни в JSON.
        users.upsert("paid-start", "secret@example.com", "Секретное Имя")
        self._env = patch.dict(os.environ, {"MAIS_MCP_ADMIN_OWNERS": self.ADMIN})
        self._env.start()
        self.app = create_app()
        self.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        self.guest = self.app.test_client()
        self.admin = self.app.test_client()
        with self.admin.session_transaction() as sess:
            sess["owner"] = self.ADMIN
            sess.permanent = True
        self.plain = self.app.test_client()
        with self.plain.session_transaction() as sess:
            sess["owner"] = self.PLAIN
            sess.permanent = True

    def tearDown(self):
        self._env.stop()
        super().tearDown()

    def test_admin_only_page_and_json(self):
        self.assertEqual(self.admin.get("/admin/billing").status_code, 200)
        self.assertEqual(self.admin.get("/admin/billing.json").status_code, 200)
        self.assertEqual(self.plain.get("/admin/billing").status_code, 403)
        self.assertEqual(self.plain.get("/admin/billing.json").status_code, 403)

    def test_guest_redirects_to_login(self):
        for path in ("/admin/billing", "/admin/billing.json"):
            response = self.guest.get(path)
            self.assertEqual(response.status_code, 302, path)
            location = urlparse(response.headers["Location"])
            self.assertEqual(location.path, "/login", path)
            self.assertEqual(parse_qs(location.query)["next"], [path], path)

    def test_page_renders_kpi_and_owner_table(self):
        body = self.admin.get("/admin/billing").get_data(as_text=True)
        for marker in ("Подписки и выручка", "Активные платные", "MRR",
                       "Ожидают оплаты", "Оплаты за 30 дней", "data-cards",
                       "data-table", "data-block", "paid-start", "paid-pro",
                       "free-owner", "Старт", "Про", "Free",
                       "Активна", "Ожидает оплаты", "1 980 ₽", "Период до"):
            self.assertIn(marker, body, marker)
        self.assertEqual(body.count('class="data-card"'), 5)
        self.assertNotIn("secret@example.com", body)
        self.assertNotIn("Секретное Имя", body)

    def test_page_links_data_and_back(self):
        billing = self.admin.get("/admin/billing").get_data(as_text=True)
        self.assertIn('href="/admin/data"', billing)
        data = self.admin.get("/admin/data").get_data(as_text=True)
        self.assertIn('href="/admin/billing"', data)

    def test_json_aggregates_without_pii(self):
        response = self.admin.get("/admin/billing.json")
        payload = json.loads(response.get_data(as_text=True))
        self.assertEqual(set(payload), {
            "active_paid", "free", "mrr_rub", "past_due", "payments_30d", "owners",
        })
        self.assertEqual(payload["active_paid"], 2)
        self.assertEqual(payload["mrr_rub"], 1980)
        self.assertEqual(payload["payments_30d"], 1980)
        for row in payload["owners"]:
            self.assertEqual(
                set(row), {"owner", "plan", "status", "period_end", "usage_30d"}
            )
        text = response.get_data(as_text=True)
        for secret in ("secret@example.com", "Секретное Имя", "ext-", "raw-",
                       "token", "subscription_id"):
            self.assertNotIn(secret, text, secret)

    def test_page_renders_with_strict_undefined(self):
        self.app.jinja_env.undefined = StrictUndefined
        response = self.admin.get("/admin/billing")
        self.assertEqual(response.status_code, 200)

    def test_empty_database_shows_empty_state(self):
        for table in ("usage_events", "payments", "subscriptions"):
            db.execute(f"DELETE FROM {table}")
        body = self.admin.get("/admin/billing").get_data(as_text=True)
        self.assertIn("Подписок пока нет.", body)
        payload = json.loads(
            self.admin.get("/admin/billing.json").get_data(as_text=True)
        )
        self.assertEqual(payload["owners"], [])
        self.assertEqual(payload["active_paid"], 0)
        self.assertEqual(payload["free"], 0)
        self.assertEqual(payload["mrr_rub"], 0)
        self.assertEqual(payload["payments_30d"], 0)

    def test_routes_disable_caching(self):
        for path in ("/admin/billing", "/admin/billing.json"):
            response = self.admin.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertEqual(response.headers.get("Cache-Control"), "no-store", path)

    def test_unknown_plan_displays_free(self):
        from webapp.views.admin import _billing_admin_rows

        rows = _billing_admin_rows({"owners": [{
            "owner": "legacy", "plan": "retired", "status": "active",
            "period_end": None, "usage_30d": 0,
        }]})
        self.assertEqual(rows[0]["plan_name"], "Free")


class PricingLinksTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)

    def test_landing_header_and_footer_link_to_pricing(self):
        body = self.app.test_client().get("/").get_data(as_text=True)
        self.assertIn("Начните бесплатно", body)
        self.assertIn('id="pricing"', body)
        self.assertIn('href="/pricing"', body)
        self.assertGreaterEqual(body.count('href="/pricing"'), 3)
        footer = body.split('class="site-footer"', 1)[1]
        self.assertIn('href="/pricing"', footer)

    def test_landing_cta_leads_to_login_then_billing(self):
        body = self.app.test_client().get("/").get_data(as_text=True)
        self.assertIn('href="/login?next=/billing"', body)

    def test_authenticated_landing_cta_leads_to_billing(self):
        client = self.app.test_client()
        with client.session_transaction() as sess:
            sess["owner"] = "pricing-test-owner"
        body = client.get("/").get_data(as_text=True)
        self.assertIn('href="/billing"', body)
        self.assertNotIn('href="/login?next=/billing"', body)

    def test_landing_pricing_notice_when_billing_off(self):
        with patch.dict(os.environ, {"MAIS_MCP_BILLING_ENABLED": "false"}):
            body = self.app.test_client().get("/").get_data(as_text=True)
        self.assertIn("Тарифы пока не активны", body)

    def test_landing_pricing_notice_hidden_when_billing_on(self):
        with patch.dict(os.environ, {"MAIS_MCP_BILLING_ENABLED": "true"}):
            body = self.app.test_client().get("/").get_data(as_text=True)
        self.assertNotIn("Тарифы пока не активны", body)


if __name__ == "__main__":
    unittest.main()
