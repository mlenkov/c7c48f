"""Все страницы рендерятся без необъявленных переменных (StrictUndefined)."""

from __future__ import annotations

import os
import re
import unittest
from pathlib import Path

from auth import users
from auth.secrets import generate_key
from storage import cabinet as store
from storage import db
from jinja2 import StrictUndefined
from webapp import create_app


class TemplateRenderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old = {k: os.environ.get(k) for k in (
            "MAIS_MCP_DB_PATH", "MAIS_MCP_TOKEN_ENCRYPTION_KEY", "MAIS_MCP_SKIP_LEGACY",
            "MAIS_MCP_ADMIN_OWNERS", "MAIS_MCP_OWNER", "MAIS_MCP_LIVE_SOURCES")}
        os.environ["MAIS_MCP_DB_PATH"] = "/tmp/opencode/test-templates.sqlite3"
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
        os.environ["MAIS_MCP_ADMIN_OWNERS"] = "analytics.mais"
        os.environ["MAIS_MCP_OWNER"] = "analytics.mais"
        os.environ["MAIS_MCP_LIVE_SOURCES"] = "metrica,callibri"
        for suffix in ("", "-wal", "-shm"):
            Path("/tmp/opencode/test-templates.sqlite3" + suffix).unlink(missing_ok=True)
        users.upsert("analytics.mais", "analytics@yandex.ru", "Analytics")
        store.add_connection("analytics.mais", "wordstat", "Wordstat тест", {})
        store.create_token("analytics.mais", "Тестовый агент", None)
        store.create_project("analytics.mais", "Тестовый проект", "Описание", "", [])
        store.create_feedback("analytics.mais", "bug", "Тестовый заголовок",
                              "Что-то сломалось", "", "")
        db.execute(
            "INSERT INTO audit_events(at,event,owner,tool,action_id,mode,connection_id,outcome,input_sha256)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            ("2026-12-03T09:00:00Z", "mcp_request", "analytics.mais", "execute_action",
             "wordstat.regions.tree.get", "read", "", "ok", ""))
        cls.app = create_app()
        cls.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        cls.app.jinja_env.undefined = StrictUndefined
        cls.anon = cls.app.test_client()
        cls.admin = cls.app.test_client()
        with cls.admin.session_transaction() as sess:
            sess["owner"] = "analytics.mais"
            sess.permanent = True

    @classmethod
    def tearDownClass(cls):
        for suffix in ("", "-wal", "-shm"):
            Path("/tmp/opencode/test-templates.sqlite3" + suffix).unlink(missing_ok=True)
        for key, value in cls.old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def setUp(self):
        from reports import live_report

        live_report.clear_cache()

    def test_public_pages_render_strictly(self):
        for path in ("/", "/login", "/login?next=%2Fadmin%2Fdata", "/login?reset=1",
                     "/login/token", "/login/token?next=%2Fadmin%2Fdata", "/docs",
                     "/status", "/oferta", "/privacy", "/cookies"):
            response = self.anon.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertIn(b"<!doctype html>", response.data, path)

    def test_cabinet_pages_render_strictly(self):
        for path in ("/integrations", "/projects", "/agent", "/catalog",
                     "/reports", "/activity", "/feedback", "/settings"):
            response = self.admin.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertIn(b"admin-sidebar", response.data, path)

    def test_populated_branches(self):
        self.assertIn("Wordstat тест", self.admin.get("/integrations").get_data(as_text=True))
        self.assertIn("Тестовый агент", self.admin.get("/agent").get_data(as_text=True))
        self.assertIn("Тестовый проект", self.admin.get("/projects").get_data(as_text=True))
        self.assertIn("Тестовый заголовок", self.admin.get("/feedback").get_data(as_text=True))
        self.assertIn("wordstat.regions.tree.get",
                      self.admin.get("/activity").get_data(as_text=True))

    def test_admin_pages_render_strictly(self):
        for path in ("/admin/users", "/admin/users/analytics.mais", "/admin/system",
                     "/admin/oauth-apps", "/admin/logs", "/admin/data"):
            response = self.admin.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertIn(b"admin-sidebar", response.data, path)

    def test_templates_have_no_inline_styles(self):
        root = Path(__file__).resolve().parents[1] / "webapp" / "templates"
        pattern = re.compile(r"\bstyle\s*=", re.IGNORECASE)
        offenders = []
        for path in root.rglob("*.html"):
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if pattern.search(line) and "data-legend" not in line:
                    offenders.append(f"{path.relative_to(root)}:{number}")
        self.assertEqual(offenders, [])


    def test_error_page_renders_strictly(self):
        response = self.anon.get("/admin/data")
        self.assertEqual(response.status_code, 302)
        response = self.anon.get("/no-such-page")
        self.assertEqual(response.status_code, 404)
        self.assertIn("Страница не найдена", response.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
