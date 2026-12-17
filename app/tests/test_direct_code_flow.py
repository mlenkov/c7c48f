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

OWNER = "demo-owner"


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
             patch.object(yandex_provider, "login_for", return_value="demo-owner"):
            response = self.client.post("/oauth/yandex-provider/code",
                                        data={"source": "direct", "code": "the-code",
                                              "label": "Мой Директ"})
        self.assertEqual(response.status_code, 303)
        exchange.assert_called_once()
        self.assertEqual(exchange.call_args.args[0], "the-code")
        rows = self._connections()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["account_ref"], "demo-owner")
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

    def test_code_flow_ui_unambiguous_no_browser_oauth(self):
        """T-5.1 regression: code-flow mode UI must not say 'Войти через Яндекс'
        and must make 'Получить код / вставить код' flow explicit."""
        # Direct code page: no browser OAuth wording, explicit code instructions.
        page = self.client.get("/oauth/yandex-provider/code?source=direct")
        self.assertEqual(page.status_code, 200)
        body = page.get_data(as_text=True)
        self.assertNotIn("Войти через Яндекс", body)
        self.assertIn("Получить код", body)
        self.assertIn("встав", body.lower())  # вставить/вставьте код
        # Deep-link to Yandex code-issuance page present.
        self.assertIn("oauth.yandex.ru/authorize", body)
        # Post-submit check hint present.
        self.assertIn("Проверьте", body)
        # Integrations page: direct uses code-flow CTA, not browser OAuth.
        integrations = self.client.get("/integrations").get_data(as_text=True)
        self.assertIn("/oauth/yandex-provider/code?source=direct", integrations)
        self.assertNotIn("/oauth/yandex-provider/start?source=direct", integrations)

    def test_foreign_login_in_direct_flow_refused_no_connection(self):
        """D5 regression: foreign code/login in Direct flow => refusal, no connection created."""
        with patch.object(yandex_provider, "exchange_code",
                          return_value={"access_token": "tok-foreign",
                                        "expires_in": 3600}) as exchange, \
             patch.object(yandex_provider, "login_for", return_value="stranger-login"):
            response = self.client.post("/oauth/yandex-provider/code",
                                        data={"source": "direct", "code": "foreign-code"})
        exchange.assert_called_once()
        self.assertEqual(response.status_code, 403)
        body = response.get_data(as_text=True)
        self.assertIn("не совпадает", body)
        self.assertNotIn("tok-foreign", body)
        self.assertEqual(self._connections(), [])

    def test_provider_error_during_code_exchange_has_no_token_leak(self):
        """Provider error during code exchange => clear error without token leak."""
        secret = "secret-token-LEAK-123"
        with patch.object(yandex_provider, "exchange_code",
                          side_effect=yandex_provider.ProviderOAuthError(
                              f"bad token={secret}")):
            response = self.client.post("/oauth/yandex-provider/code",
                                        data={"source": "direct", "code": "bad"})
        self.assertEqual(response.status_code, 502)
        body = response.get_data(as_text=True)
        self.assertNotIn(secret, body)
        self.assertNotIn("tok-foreign", body)
        # Clear error surfaced (sanitized)
        self.assertTrue(len(body) > 0)
        self.assertEqual(self._connections(), [])


if __name__ == "__main__":
    unittest.main()
