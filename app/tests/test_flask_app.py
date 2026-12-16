"""Flask-приложение: публичные страницы, кабинет, API, MCP, CSRF."""

from __future__ import annotations

import os
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from auth import users
from auth.secrets import generate_key
from reports import live_report
from storage import db
from webapp import create_app


class FlaskAppTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old = {k: os.environ.get(k) for k in (
            "MAIS_MCP_DB_PATH", "MAIS_MCP_TOKEN_ENCRYPTION_KEY", "MAIS_MCP_SKIP_LEGACY",
            "MAIS_MCP_ADMIN_OWNERS", "MAIS_MCP_API_TOKEN", "MAIS_MCP_OWNER")}
        os.environ["MAIS_MCP_DB_PATH"] = "/tmp/opencode/test-flask.sqlite3"
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
        os.environ["MAIS_MCP_ADMIN_OWNERS"] = "analytics.mais"
        os.environ["MAIS_MCP_API_TOKEN"] = "test-token"
        os.environ["MAIS_MCP_OWNER"] = "analytics.mais"
        for suffix in ("", "-wal", "-shm"):
            Path("/tmp/opencode/test-flask.sqlite3" + suffix).unlink(missing_ok=True)
        users.upsert("analytics.mais", "analytics@yandex.ru", "Analytics")
        cls.app = create_app()
        cls.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        cls.client = cls.app.test_client()

        cls.admin = cls.app.test_client()
        with cls.admin.session_transaction() as sess:
            sess["owner"] = "analytics.mais"
            sess.permanent = True

        cls.plain = cls.app.test_client()
        with cls.plain.session_transaction() as sess:
            sess["owner"] = "plainuser"
            sess.permanent = True

    @classmethod
    def tearDownClass(cls):
        for suffix in ("", "-wal", "-shm"):
            Path("/tmp/opencode/test-flask.sqlite3" + suffix).unlink(missing_ok=True)
        for key, value in cls.old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def setUp(self):
        live_report.clear_cache()

    def test_public_pages(self):
        for path in ("/", "/login", "/login/token", "/docs", "/pricing",
                     "/status", "/healthz", "/oferta", "/privacy", "/cookies", "/llms.txt",
                     "/index.md", "/docs.md"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, path)

    def test_landing_content(self):
        body = self.client.get("/").get_data(as_text=True)
        self.assertIn("Подключите ИИ к", body)
        self.assertIn("Подключить агента", body)
        self.assertIn("действий в каталоге", body)
        from catalog import loader
        self.assertIn(f">{len(loader.load_actions())}<", body)
        self.assertIn(">6<", body)

    def test_public_header_reflects_session(self):
        guest = self.client.get("/").get_data(as_text=True)
        self.assertIn(">Войти<", guest)
        owner = self.admin.get("/").get_data(as_text=True)
        self.assertNotIn(">Войти<", owner)
        self.assertIn('href="/integrations"', owner)
        self.assertIn("analytics.mais", owner)

    def test_login_pages_content(self):
        login = self.client.get("/login").get_data(as_text=True)
        self.assertIn("Войти в MAIS MCP", login)
        self.assertIn("/auth/yandex/start", login)
        self.assertNotIn('name="token"', login)
        token = self.client.get("/login/token").get_data(as_text=True)
        self.assertIn('name="token"', token)
        self.assertIn('name="csrf_token"', token)

    def test_static(self):
        self.assertEqual(self.client.get("/static/theme.css").status_code, 200)
        self.assertEqual(self.client.get("/static/cabinet.js").status_code, 200)

    def test_cabinet_requires_login(self):
        for path in ("/integrations", "/projects", "/agent", "/catalog", "/activity",
                     "/reports", "/feedback", "/settings", "/admin/data"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 302, path)
            self.assertTrue(response.headers["Location"].startswith("/login?next="), path)

    def test_cabinet_pages(self):
        for path in ("/integrations", "/projects", "/agent", "/catalog",
                     "/activity", "/feedback", "/settings"):
            page = self.admin.get(path)
            self.assertEqual(page.status_code, 200, path)
            body = page.get_data(as_text=True)
            self.assertIn("admin-sidebar", body, path)
            self.assertIn("<title>", body, path)

    def test_integrations_form_is_generated_from_manifest(self):
        from integrations import registry

        body = self.admin.get("/integrations").get_data(as_text=True)
        for code in ("direct", "metrica", "callibri"):
            marker = f'data-source-form="{code}"'
            start = body.index(marker)
            form = body[start:body.index("</form>", start)]
            for spec in registry.get(code).auth.fields:
                self.assertIn(f'name="{spec.key}"', form, f"{code}.{spec.key}")
        # Поля, которых нет в манифесте, не должны появляться ни у кого.
        direct = body[body.index('data-source-form="direct"'):]
        direct = direct[:direct.index("</form>")]
        self.assertNotIn('name="user_email"', direct)
        self.assertNotIn('name="counter_id"', direct)
        self.assertNotIn('name="site_id"', direct)
        # Wordstat — accountless: только название подключения, без секретов.
        wordstat = body[body.index('data-source-form="wordstat"'):]
        wordstat = wordstat[:wordstat.index("</form>")]
        self.assertNotIn('name="token"', wordstat)
        self.assertIn("Wordstat не требует аккаунта", wordstat)
        # Секреты рендерятся только как password, значения не подставляются.
        for code in ("direct", "metrica", "callibri"):
            start = body.index(f'data-source-form="{code}"')
            form = body[start:body.index("</form>", start)]
            for spec in registry.get(code).auth.fields:
                if not spec.secret:
                    continue
                chunk = form.split(f'name="{spec.key}"', 1)[1].split(">", 1)[0]
                self.assertIn('type="password"', chunk)
                self.assertNotIn("value=", chunk)

    def test_admin_redirects(self):
        self.assertEqual(self.client.get("/admin").status_code, 302)

    def test_api_requires_auth(self):
        self.assertEqual(self.client.get("/api/tokens").status_code, 401)

    def test_api_and_admin_data(self):
        created = self.admin.post("/api/tokens", json={"name": "flask-test"})
        self.assertEqual(created.status_code, 200)
        self.assertTrue(created.get_json()["token"].startswith("mais-mcp-"))
        self.assertEqual(self.admin.get("/admin/data").status_code, 200)
        self.assertEqual(self.admin.get("/admin/data.json").status_code, 200)
        self.assertEqual(self.plain.get("/admin/data").status_code, 403)
        self.assertEqual(self.plain.get("/admin/data.json").status_code, 403)

    def test_data_menu_is_admin_only(self):
        admin_body = self.admin.get("/integrations").get_data(as_text=True)
        self.assertIn('href="/admin/data"', admin_body)
        plain_body = self.plain.get("/integrations").get_data(as_text=True)
        self.assertNotIn('href="/admin/data"', plain_body)
        self.assertEqual(self.plain.get("/admin/data").status_code, 403)

    def test_admin_users_and_system(self):
        self.assertEqual(self.admin.get("/admin/users").status_code, 200)
        system = self.admin.get("/admin/system")
        self.assertEqual(system.status_code, 200)
        self.assertIn("Администраторы", system.get_data(as_text=True))
        self.assertEqual(self.admin.get("/admin/logs").status_code, 200)
        self.assertEqual(self.plain.get("/admin/users").status_code, 403)

    def test_mcp_initialize(self):
        response = self.admin.post(
            "/mcp",
            headers={"Authorization": "Bearer test-token",
                     "Accept": "application/json, text/event-stream"},
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                  "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                             "clientInfo": {"name": "test", "version": "1"}}})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["result"]["serverInfo"]["name"], "mais-mcp")

    def test_mcp_rejects_extra_usage_query(self):
        response = self.admin.post(
            "/mcp?extra_usage=true",
            headers={"Authorization": "Bearer test-token",
                     "Accept": "application/json"},
            json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"]["code"], "invalid_input")

    def test_login_returns_to_next(self):
        client = self.app.test_client()
        response = client.post("/login", data={"token": "test-token", "next": "/admin/data"})
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["Location"], "/admin/data")
        self.assertEqual(client.get("/admin/data").status_code, 200)

    def test_login_ignores_external_next(self):
        for bad in ("https://evil.example/x", "//evil.example/x", "/\\evil.example",
                    "/login?next=/admin/data"):
            client = self.app.test_client()
            response = client.post("/login", data={"token": "test-token", "next": bad})
            self.assertEqual(response.headers["Location"], "/integrations", bad)

    def test_login_page_cache_headers(self):
        reset = self.client.get("/login?reset=1")
        self.assertEqual(reset.headers["Cache-Control"], "no-store")
        self.assertEqual(reset.headers["Clear-Site-Data"], '"cache"')
        plain = self.client.get("/login")
        self.assertEqual(plain.headers["Cache-Control"], "no-store")
        self.assertNotIn("Clear-Site-Data", plain.headers)

    def test_logout(self):
        client = self.app.test_client()
        with client.session_transaction() as sess:
            sess["owner"] = "analytics.mais"
        response = client.post("/logout")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["Location"], "/login?reset=1")
        self.assertEqual(client.get("/settings").status_code, 302)

    def test_data_page_content(self):
        body = self.admin.get("/admin/data").get_data(as_text=True)
        for marker in ("Данные интеграций", "Топ интеграций", "Действия", "Надёжность",
                       "Динамика по дням", "Методика", "data-tabs", "chart-card",
                       "chart-cursor"):
            self.assertIn(marker, body)
        self.assertNotIn("@yandex.ru", body)

    def test_status_page_content(self):
        body = self.client.get("/status").get_data(as_text=True)
        self.assertIn("ИСТОЧНИКИ ДАННЫХ", body)
        self.assertIn("Инциденты", body)
        self.assertIn("Ожидает доступ", body)

    def test_reports_page(self):
        self.assertEqual(self.client.get("/reports").status_code, 302)
        page = self.admin.get("/reports")
        self.assertEqual(page.status_code, 200)
        body = page.get_data(as_text=True)
        for marker in ("Недельный отчёт", "Источники", "Ограничения", "Методика",
                       "data-cards", "data-table", "data-block", 'href="/status"'):
            self.assertIn(marker, body)
        self.assertNotIn("@yandex.ru", body)

    def test_reports_chart_renders_with_live_series(self):
        report = {
            "period": {"from": "2026-11-01", "to": "2026-11-29"},
            "generated_at": "2026-12-05T10:00:00Z",
            "metrica": {"kind": "live", "label": "Яндекс Метрика", "visits": 4,
                        "leads": 2, "rows": [{"Date": "2026-11-01", "Goals": 2}]},
            "direct": {"kind": "blocked", "label": "Яндекс Директ",
                       "reason": "Direct: нет подключения", "limitations": []},
            "callibri": {"kind": "live", "label": "Callibri", "total": 7,
                         "leads": 3, "items": []},
            "series": [{"date": "2026-11-01", "sources": {"metrica": 2, "callibri": 3}}],
            "limitations": ["Direct: нет подключения"],
        }
        with patch("webapp.views.cabinet.live_report.weekly", return_value=report):
            page = self.admin.get("/reports")
        self.assertEqual(page.status_code, 200)
        body = page.get_data(as_text=True)
        for marker in ("data-tabs", "data-chart", "chart-cursor", "chart-card",
                       "data-svg", "seg-metrica", "seg-callibri"):
            self.assertIn(marker, body)

    def test_report_cards_use_dash_for_blocked_and_error(self):
        from webapp.views.cabinet import _report_cards

        report = {
            "period": {"from": "2026-11-01", "to": "2026-11-29"},
            "metrica": {"kind": "error", "reason": "provider_error: boom"},
            "direct": {"kind": "blocked", "reason": "Direct: нет подключения"},
            "callibri": {"kind": "live", "total": 0, "leads": 0},
        }
        cards = {card["title"]: card["value"] for card in _report_cards(report)}
        self.assertEqual(cards["Визиты Метрики"], "—")
        self.assertEqual(cards["Расход Директа"], "—")
        self.assertEqual(cards["Звонки Callibri"], "0")
        report["callibri"] = {"kind": "fixture", "total": 0, "leads": 0}
        cards = {card["title"]: card["value"] for card in _report_cards(report)}
        self.assertEqual(cards["Звонки Callibri"], "—")

    def test_reports_page_survives_empty_provider_rows(self):
        # Пустой ответ провайдера раньше ломал /reports: сумма пустого списка
        # давала int, у которого в Python 3.11 нет is_integer().
        rows = (
            ("9f0e1d2c-3b4a-4958-8c7d-6e5f4a3b2c10", "metrica", "123", None),
            ("9f0e1d2c-3b4a-4958-8c7d-6e5f4a3b2c11", "direct", "login", None),
            ("9f0e1d2c-3b4a-4958-8c7d-6e5f4a3b2c12", "callibri", "a@example.com", 1),
        )
        try:
            for connection_id, source, account_ref, site_id in rows:
                db.execute(
                    "INSERT INTO connections(connection_id,source,owner,label,account_ref,"
                    "site_id,token_ref,full_access) VALUES(?,?,?,?,?,?,?,0)",
                    (connection_id, source, "analytics.mais", source, account_ref, site_id,
                     f"token-{source}"),
                )
            live_report.clear_cache()

            def empty(owner, action_id, connection_id, arguments):
                if action_id == "direct.reports.submit":
                    return {"result": {"report_id": "r1"}}
                if action_id.startswith("metrica.") or action_id == "direct.reports.get":
                    return {"result": {"rows": []}}
                return {"result": {"items": [], "total": 0}}

            with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live",
                                         "MAIS_MCP_LIVE_SOURCES": ""}), \
                 patch.object(live_report, "_read", side_effect=empty):
                page = self.admin.get("/reports")
            self.assertEqual(page.status_code, 200)
            body = page.get_data(as_text=True)
            self.assertIn("0 визитов · 0 лидов", body)
            self.assertIn("отчёт за период пуст", body)
        finally:
            db.execute("DELETE FROM connections WHERE connection_id IN (?,?,?)",
                       tuple(row[0] for row in rows))
            live_report.clear_cache()

    def test_reports_page_shows_pending_and_period_label(self):
        report = {
            "period": {"from": "2026-11-23", "to": "2026-11-29"},
            "period_label": "последняя полная неделя (пн–вс, UTC)",
            "generated_at": "2026-12-06T10:00:00Z",
            "metrica": {"kind": "live", "label": "Яндекс Метрика", "visits": 7,
                        "leads": None, "rows": [], "limitations": []},
            "direct": {"kind": "pending", "label": "Яндекс Директ",
                       "reason": "Direct: отчёт ещё готовится; повторите через 15 с",
                       "retry_after": 15, "limitations": []},
            "callibri": {"kind": "live", "label": "Callibri", "total": 7,
                         "leads": 3, "items": [], "lead_items": [], "limitations": []},
            "pending": True, "series": [], "limitations": [],
        }
        with patch("webapp.views.cabinet.live_report.weekly", return_value=report):
            page = self.admin.get("/reports")
        self.assertEqual(page.status_code, 200)
        body = page.get_data(as_text=True)
        self.assertIn("2026-11-23 — 2026-11-29", body)
        self.assertIn("последняя полная неделя (пн–вс, UTC)", body)
        self.assertIn("Готовится", body)
        self.assertIn("повторите через 15 с", body)
        # Pending-источник не показывает чисел; неизвестный KPI — не ноль и не None.
        self.assertNotIn("0 ₽", body)
        self.assertIn("7 визитов · — лидов", body)
        self.assertIn("7 звонков · 3 лидов", body)
        self.assertNotIn("None", body)

    def test_report_cards_do_not_invent_zero_for_unknown_metric(self):
        from webapp.views.cabinet import _report_cards

        report = {
            "period": {"from": "2026-11-23", "to": "2026-11-29"},
            "period_label": "последняя полная неделя (пн–вс, UTC)",
            "metrica": {"kind": "live", "visits": 7, "leads": None},
            "direct": {"kind": "pending", "reason": "готовится", "retry_after": 15},
            "callibri": {"kind": "live", "total": 4, "leads": 2},
        }
        cards = {card["title"]: card for card in _report_cards(report)}
        self.assertEqual(cards["Визиты Метрики"]["value"], "7")
        self.assertIn("цель: — лидов", cards["Визиты Метрики"]["hint"])
        self.assertEqual(cards["Расход Директа"]["value"], "—")
        self.assertIn("Готовится · готовится", cards["Расход Директа"]["hint"])
        self.assertEqual(cards["Период"]["value"], "2026-11-23 — 2026-11-29")
        self.assertEqual(cards["Период"]["hint"], report["period_label"])

    def test_reports_are_cached_and_refresh_bypasses_cache(self):
        calls = {"n": 0}
        report = {
            "period": {"from": "2026-11-01", "to": "2026-11-29"},
            "generated_at": "2026-12-05T10:00:00Z",
            "metrica": {"kind": "blocked", "label": "Яндекс Метрика",
                        "reason": "нет credential", "limitations": []},
            "direct": {"kind": "blocked", "label": "Яндекс Директ",
                       "reason": "нет credential", "limitations": []},
            "callibri": {"kind": "blocked", "label": "Callibri",
                         "reason": "нет credential", "limitations": []},
            "series": [], "limitations": [],
        }

        def fake_weekly(owner, period=None):
            calls["n"] += 1
            return report

        with patch("webapp.views.cabinet.live_report.weekly", side_effect=fake_weekly), \
             patch.dict(os.environ, {"MAIS_MCP_REPORT_CACHE_TTL": "60"}):
            live_report.clear_cache()
            self.assertEqual(self.admin.get("/reports").status_code, 200)
            self.assertEqual(self.admin.get("/reports").status_code, 200)
            self.assertEqual(calls["n"], 1)
            self.assertEqual(self.admin.get("/reports?refresh=1").status_code, 200)
            self.assertEqual(calls["n"], 2)
        live_report.clear_cache()


class CsrfTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old = {k: os.environ.get(k) for k in (
            "MAIS_MCP_DB_PATH", "MAIS_MCP_TOKEN_ENCRYPTION_KEY", "MAIS_MCP_SKIP_LEGACY",
            "MAIS_MCP_ADMIN_OWNERS", "MAIS_MCP_API_TOKEN", "MAIS_MCP_OWNER")}
        os.environ["MAIS_MCP_DB_PATH"] = "/tmp/opencode/test-csrf.sqlite3"
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
        os.environ["MAIS_MCP_ADMIN_OWNERS"] = "analytics.mais"
        os.environ["MAIS_MCP_API_TOKEN"] = "test-token"
        os.environ["MAIS_MCP_OWNER"] = "analytics.mais"
        for suffix in ("", "-wal", "-shm"):
            Path("/tmp/opencode/test-csrf.sqlite3" + suffix).unlink(missing_ok=True)
        cls.app = create_app()
        cls.app.config["TESTING"] = True
        cls.client = cls.app.test_client()

    @classmethod
    def tearDownClass(cls):
        for suffix in ("", "-wal", "-shm"):
            Path("/tmp/opencode/test-csrf.sqlite3" + suffix).unlink(missing_ok=True)
        for key, value in cls.old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_login_without_csrf_is_rejected(self):
        response = self.client.post("/login", data={"token": "test-token"})
        self.assertEqual(response.status_code, 400)

    def test_login_with_csrf_succeeds(self):
        page = self.client.get("/login/token").get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
        response = self.client.post("/login", data={"csrf_token": token, "token": "test-token"})
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["Location"], "/integrations")
        with self.client.session_transaction() as sess:
            self.assertEqual(sess["owner"], "analytics.mais")

    def test_api_without_csrf_rejected(self):
        with self.client.session_transaction() as sess:
            sess["owner"] = "analytics.mais"
        response = self.client.post("/api/tokens", json={"name": "x"})
        self.assertEqual(response.status_code, 400)


if __name__ == "__main__":
    unittest.main()
