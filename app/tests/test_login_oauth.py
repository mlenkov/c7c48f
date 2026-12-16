"""Вход через Яндекс ID: выбор аккаунта, ошибки OAuth, реальный логин в сессии."""

from __future__ import annotations

import os
import unittest
import urllib.parse
from pathlib import Path
from unittest.mock import patch

from auth import yandex as yandex_auth
from auth.secrets import generate_key
from tests.db_isolation import TemporaryDatabaseTest
from webapp import create_app

_ENV = (
    "MAIS_MCP_DB_PATH", "MAIS_MCP_TOKEN_ENCRYPTION_KEY", "MAIS_MCP_SKIP_LEGACY",
    "MAIS_MCP_ADMIN_OWNERS", "MAIS_MCP_OAUTH_LOG", "MAIS_MCP_YANDEX_OWNER",
)


class LoginOAuthTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self._old = {key: os.environ.get(key) for key in _ENV}
        self.log_path = Path(self._temp_db_dir.name) / "oauth-log.jsonl"
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
        os.environ["MAIS_MCP_ADMIN_OWNERS"] = "analytics.mais"
        os.environ["MAIS_MCP_OAUTH_LOG"] = str(self.log_path)
        os.environ.pop("MAIS_MCP_YANDEX_OWNER", None)
        self.app = create_app()
        self.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)

        credentials = patch.object(yandex_auth, "app_credentials", return_value={
            "client_id": "test-client",
            "client_secret": "test-secret",
            "redirect_uri": "https://example.test/auth/yandex/callback",
        })
        credentials.start()
        self.addCleanup(credentials.stop)
        self.client = self.app.test_client()
        self.state = self._start()

    def tearDown(self):
        for key, value in self._old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        super().tearDown()

    def _start(self) -> str:
        response = self.client.get("/auth/yandex/start")
        self.assertEqual(response.status_code, 303)
        location = response.headers["Location"]
        self.assertTrue(location.startswith("https://oauth.yandex.ru/authorize?"))
        return urllib.parse.parse_qs(urllib.parse.urlparse(location).query)["state"][0]

    def _callback(self, code: str, state: str | None = None):
        query = urllib.parse.urlencode({"code": code, "state": state or self.state})
        return self.client.get("/auth/yandex/callback?" + query)

    def test_login_authorize_url_forces_account_choice(self):
        url = yandex_auth.authorize_url("state-1")
        parsed = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        self.assertEqual(parsed["force_confirm"], ["yes"])

    def test_login_callback_access_denied_is_explained(self):
        response = self.client.get(
            "/auth/yandex/callback?error=access_denied&error_description=denied")
        self.assertEqual(response.status_code, 400)
        body = response.get_data(as_text=True).lower()
        self.assertIn("доступ", body)
        self.assertIn("denied", body)
        self.assertNotIn("не вернул код", body)

    def test_error_callback_logs_error_code_without_code_or_token(self):
        with patch.object(yandex_auth, "exchange") as exchange:
            response = self.client.get(
                "/auth/yandex/callback?" + urllib.parse.urlencode({
                    "error": "access_denied",
                    "error_description": "denied-detail-must-not-be-logged",
                    "code": "leak-secret-code",
                }))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(exchange.call_count, 0)
        text = self.log_path.read_text(encoding="utf-8")
        self.assertIn('"event": "oauth_error"', text)
        self.assertIn("access_denied", text)
        self.assertNotIn("denied-detail-must-not-be-logged", text)
        self.assertNotIn("leak-secret-code", text)
        self.assertNotIn("token", text)

    def test_long_script_error_description_is_escaped_and_truncated(self):
        prefix = "<script>alert(1)</script>"
        description = prefix + "A" * 500
        response = self.client.get(
            "/auth/yandex/callback?" + urllib.parse.urlencode({
                "error": "access_denied",
                "error_description": description,
            }))
        self.assertEqual(response.status_code, 400)
        body = response.get_data(as_text=True)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", body)
        self.assertNotIn(prefix, body)
        # 200-char bound: 25 chars of script markup + 175 remaining characters.
        self.assertIn("A" * 175, body)
        self.assertNotIn("A" * 176, body)

    def test_session_stores_real_login_even_with_dev_override(self):
        with patch.dict(os.environ, {"MAIS_MCP_YANDEX_OWNER": "analytics.mais"}), \
             patch.object(yandex_auth, "exchange", return_value="access-token"), \
             patch.object(yandex_auth, "user_info",
                          return_value={"login": "mllenkov", "default_email": "m@yandex.ru"}):
            response = self._callback("code-override")
        self.assertEqual(response.status_code, 303)
        with self.client.session_transaction() as sess:
            self.assertEqual(sess["owner"], "analytics.mais")
            self.assertEqual(sess["yandex_login"], "mllenkov")

    def test_no_state_but_session_keeps_known_yandex_login(self):
        with self.client.session_transaction() as sess:
            sess["owner"] = "mllenkov"
            sess["yandex_login"] = "mllenkov"
        self.client.delete_cookie("mais_oauth_state")
        with patch.object(yandex_auth, "exchange") as exchange:
            response = self._callback("code-refresh")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(exchange.call_count, 0)
        with self.client.session_transaction() as sess:
            self.assertEqual(sess["owner"], "mllenkov")
            self.assertEqual(sess["yandex_login"], "mllenkov")

    def test_replay_keeps_known_yandex_login(self):
        yandex_auth.remember_code(yandex_auth.code_hash("code-replayed"), "mllenkov")
        with self.client.session_transaction() as sess:
            sess["owner"] = "mllenkov"
            sess["yandex_login"] = "mllenkov"
        with patch.object(yandex_auth, "exchange") as exchange:
            response = self._callback("code-replayed")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(exchange.call_count, 0)
        with self.client.session_transaction() as sess:
            self.assertEqual(sess["owner"], "mllenkov")
            self.assertEqual(sess["yandex_login"], "mllenkov")

    def test_replay_from_another_account_clears_foreign_login(self):
        yandex_auth.remember_code(yandex_auth.code_hash("code-foreign"), "mllenkov")
        with self.client.session_transaction() as sess:
            sess["owner"] = "someone.else"
            sess["yandex_login"] = "someone.else"
        with patch.object(yandex_auth, "exchange") as exchange:
            response = self._callback("code-foreign")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(exchange.call_count, 0)
        with self.client.session_transaction() as sess:
            self.assertEqual(sess["owner"], "mllenkov")
            self.assertNotIn("yandex_login", sess)


if __name__ == "__main__":
    unittest.main()
