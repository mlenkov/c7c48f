"""Поток Direct через код подтверждения (API-приложение без Web-callback)."""

from __future__ import annotations

import os
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest.mock import patch

from auth import oauth_apps, yandex_provider
from auth.secrets import generate_key
from storage import cabinet, db
from webapp import create_app

OWNER = "analytics.mais"


class DirectCodeFlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old = {k: os.environ.get(k) for k in (
            "MAIS_MCP_DB_PATH", "MAIS_MCP_TOKEN_ENCRYPTION_KEY",
            "MAIS_MCP_SKIP_LEGACY", "MAIS_MCP_OWNER", "MAIS_MCP_SECRET_KEY")}
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="mais-mcp-direct-code-")
        root = Path(cls._tmpdir.name)
        (root / ".secrets").mkdir(mode=0o700, exist_ok=True)
        cls._old_root = cabinet.ROOT
        cabinet.ROOT = root
        os.environ["MAIS_MCP_DB_PATH"] = str(root / "code.sqlite3")
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
        os.environ["MAIS_MCP_OWNER"] = OWNER
        os.environ["MAIS_MCP_SECRET_KEY"] = "test-key"
        cls.app = create_app()
        cls.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        cls.client = cls.app.test_client()
        with cls.client.session_transaction() as sess:
            sess["owner"] = OWNER
            sess["yandex_login"] = OWNER
            sess.permanent = True

    @classmethod
    def tearDownClass(cls):
        cabinet.ROOT = cls._old_root
        cls._tmpdir.cleanup()
        for key, value in cls.old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def setUp(self):
        db.execute("DELETE FROM connections")
        db.execute("DELETE FROM account_meta")
        db.execute("DELETE FROM oauth_apps")
        oauth_apps.save("direct", client_id="test-direct", secret="test-secret",
                        scopes="direct:api", updated_by=OWNER)
        oauth_apps.save("metrica", client_id="test-metrica", secret="test-secret",
                        scopes="metrika:read login:info", updated_by=OWNER)

    def _connections(self) -> list[dict]:
        return [c for c in cabinet.connections(OWNER) if c["source"] == "direct"]

    def test_start_redirects_to_code_flow_without_redirect_uri(self):
        response = self.client.get("/oauth/yandex-provider/start?source=direct")
        self.assertEqual(response.status_code, 302)
        location = response.headers["Location"]
        self.assertTrue(location.startswith("https://oauth.yandex.ru/authorize?"))
        parsed = urllib.parse.parse_qs(urllib.parse.urlparse(location).query)
        self.assertEqual(parsed["client_id"], ["test-direct"])
        self.assertEqual(parsed["scope"], ["direct:api"])
        self.assertEqual(parsed["force_confirm"], ["yes"])
        self.assertNotIn("redirect_uri", parsed)

    def test_code_page_requires_login_and_shows_form(self):
        page = self.client.get("/oauth/yandex-provider/code?source=direct")
        self.assertEqual(page.status_code, 200)
        body = page.get_data(as_text=True)
        self.assertIn("Код подтверждения", body)
        self.assertIn("oauth.yandex.ru/authorize", body)

        anon = self.app.test_client()
        response = anon.get("/oauth/yandex-provider/code?source=direct")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])

    def test_valid_code_creates_connection_with_direct_login(self):
        with patch.object(yandex_provider, "exchange_code",
                          return_value={"access_token": "direct-token",
                                        "expires_in": 3600}) as exchange, \
             patch("webapp.views.oauth._direct_login", return_value="analytics-mais"):
            response = self.client.post("/oauth/yandex-provider/code",
                                        data={"source": "direct", "code": "the-code",
                                              "label": "Мой Директ"})
        self.assertEqual(response.status_code, 303)
        exchange.assert_called_once()
        self.assertEqual(exchange.call_args.args[0], "the-code")
        rows = self._connections()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["account_ref"], "analytics-mais")
        self.assertEqual(rows[0]["label"], "Мой Директ")
        self.assertEqual(cabinet.oauth_tokens(rows[0]["connection_id"])["access_token"],
                         "direct-token")

    def test_provider_error_creates_nothing(self):
        with patch.object(yandex_provider, "exchange_code",
                          side_effect=yandex_provider.ProviderOAuthError(
                              "Direct API error 58: Незавершенная регистрация")):
            response = self.client.post("/oauth/yandex-provider/code",
                                        data={"source": "direct", "code": "bad"})
        self.assertEqual(response.status_code, 502)
        self.assertIn("58", response.get_data(as_text=True))
        self.assertEqual(self._connections(), [])

    def test_empty_code_is_rejected(self):
        response = self.client.post("/oauth/yandex-provider/code",
                                    data={"source": "direct", "code": "  "})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self._connections(), [])

    def test_non_code_source_is_rejected(self):
        response = self.client.post("/oauth/yandex-provider/code",
                                    data={"source": "metrica", "code": "x"})
        self.assertEqual(response.status_code, 400)

    def test_integrations_page_offers_code_flow_for_direct(self):
        page = self.client.get("/integrations").get_data(as_text=True)
        self.assertIn("/oauth/yandex-provider/code?source=direct", page)
        self.assertNotIn("/oauth/yandex-provider/start?source=direct", page)
        self.assertIn("/oauth/yandex-provider/start?source=metrica", page)


if __name__ == "__main__":
    unittest.main()
