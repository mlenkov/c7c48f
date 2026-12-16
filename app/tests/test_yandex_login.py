"""Вход через Яндекс ID: state, повторный callback, ошибки провайдера."""

from __future__ import annotations

import os
import unittest
import urllib.parse
from pathlib import Path
from unittest.mock import patch

from auth import users, yandex
from auth.secrets import generate_key
from webapp import create_app


class YandexLoginTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old = {k: os.environ.get(k) for k in (
            "MAIS_MCP_DB_PATH", "MAIS_MCP_TOKEN_ENCRYPTION_KEY", "MAIS_MCP_SKIP_LEGACY",
            "MAIS_MCP_ADMIN_OWNERS", "MAIS_MCP_OAUTH_LOG")}
        os.environ["MAIS_MCP_DB_PATH"] = "/tmp/opencode/test-yandex-login.sqlite3"
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
        os.environ["MAIS_MCP_ADMIN_OWNERS"] = "analytics.mais"
        os.environ["MAIS_MCP_OAUTH_LOG"] = "/tmp/opencode/test-oauth-log.jsonl"
        for suffix in ("", "-wal", "-shm"):
            Path("/tmp/opencode/test-yandex-login.sqlite3" + suffix).unlink(missing_ok=True)
        Path("/tmp/opencode/test-oauth-log.jsonl").unlink(missing_ok=True)
        cls.app = create_app()
        cls.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)

    @classmethod
    def tearDownClass(cls):
        for suffix in ("", "-wal", "-shm"):
            Path("/tmp/opencode/test-yandex-login.sqlite3" + suffix).unlink(missing_ok=True)
        Path("/tmp/opencode/test-oauth-log.jsonl").unlink(missing_ok=True)
        for key, value in cls.old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def setUp(self):
        credentials = patch.object(yandex, "app_credentials", return_value={
            "client_id": "test-client",
            "client_secret": "test-secret",
            "redirect_uri": "https://example.test/auth/yandex/callback",
        })
        credentials.start()
        self.addCleanup(credentials.stop)
        self.client = self.app.test_client()
        self.state = self._start()

    def _start(self) -> str:
        response = self.client.get("/auth/yandex/start")
        self.assertEqual(response.status_code, 303)
        location = response.headers["Location"]
        self.assertTrue(location.startswith("https://oauth.yandex.ru/authorize?"))
        return urllib.parse.parse_qs(urllib.parse.urlparse(location).query)["state"][0]

    def _callback(self, code: str, state: str | None = None):
        query = urllib.parse.urlencode({"code": code, "state": state or self.state})
        return self.client.get("/auth/yandex/callback?" + query)

    def _patch_exchange(self, **kwargs):
        return patch.object(yandex, "exchange", **kwargs)

    def test_success_sets_session_and_creates_user(self):
        with self._patch_exchange(return_value="access-token"), \
             patch.object(yandex, "user_info",
                          return_value={"login": "mllenkov", "default_email": "m@yandex.ru"}):
            response = self._callback("code-success")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["Location"], "/integrations")
        with self.client.session_transaction() as sess:
            self.assertEqual(sess["owner"], "mllenkov")
        self.assertIsNotNone(users.get("mllenkov"))

    def test_replayed_callback_is_idempotent(self):
        with self._patch_exchange(return_value="access-token") as exchange, \
             patch.object(yandex, "user_info",
                          return_value={"login": "mllenkov", "default_email": "m@yandex.ru"}):
            first = self._callback("code-replay")
            self.assertEqual(first.status_code, 303)
            # Повторный (параллельный) запрос приходит с тем же state-cookie.
            self.client.set_cookie("mais_oauth_state", self.state)
            second = self._callback("code-replay")
        self.assertEqual(second.status_code, 303)
        self.assertEqual(second.headers["Location"], "/integrations")
        self.assertEqual(exchange.call_count, 1)

    def test_start_and_callback_preserve_next(self):
        response = self.client.get("/auth/yandex/start?next=/admin/data")
        self.assertEqual(response.status_code, 303)
        state = urllib.parse.parse_qs(
            urllib.parse.urlparse(response.headers["Location"]).query)["state"][0]
        with self._patch_exchange(return_value="access-token"), \
             patch.object(yandex, "user_info",
                          return_value={"login": "mllenkov", "default_email": "m@yandex.ru"}):
            callback = self.client.get(
                f"/auth/yandex/callback?code=code-next&state={state}")
        self.assertEqual(callback.status_code, 303)
        self.assertEqual(callback.headers["Location"], "/admin/data")
        cookies = "; ".join(callback.headers.getlist("Set-Cookie"))
        self.assertIn("mais_login_next=;", cookies)

    def test_callback_without_state_after_success_redirects_to_cabinet(self):
        with self.client.session_transaction() as sess:
            sess["owner"] = "mllenkov"
        self.client.delete_cookie("mais_oauth_state")
        with self._patch_exchange(return_value="access-token") as exchange:
            response = self._callback("code-refresh")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["Location"], "/integrations")
        self.assertEqual(exchange.call_count, 0)

    def test_invalid_grant_shows_human_message_and_removes_state(self):
        error = yandex.YandexAuthError("token HTTP 400: invalid_grant — Code has expired")
        with self._patch_exchange(side_effect=error):
            response = self._callback("code-expired")
        self.assertEqual(response.status_code, 400)
        body = response.get_data(as_text=True)
        self.assertIn("использован или устарел", body)
        self.assertIn("invalid_grant", body)
        self.assertIn("mais_oauth_state=;", response.headers.get("Set-Cookie", ""))

    def test_state_mismatch_rejected(self):
        with self._patch_exchange(return_value="access-token") as exchange:
            response = self._callback("code-x", state="forged")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(exchange.call_count, 0)
        self.assertIn("state", response.get_data(as_text=True).lower())

    def test_missing_state_without_session_rejected(self):
        client = self.app.test_client()
        with self._patch_exchange(return_value="access-token") as exchange:
            response = client.get("/auth/yandex/callback?code=code-y&state=whatever")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(exchange.call_count, 0)
        self.assertIn("устарела", response.get_data(as_text=True))

    def test_attempts_are_logged_without_codes(self):
        with self._patch_exchange(return_value="access-token"), \
             patch.object(yandex, "user_info",
                          return_value={"login": "mllenkov", "default_email": "m@yandex.ru"}):
            self._callback("code-logged")
        text = Path("/tmp/opencode/test-oauth-log.jsonl").read_text(encoding="utf-8")
        self.assertIn('"event": "success"', text)
        self.assertIn(yandex.code_hash("code-logged")[:12], text)
        self.assertNotIn("code-logged", text)


if __name__ == "__main__":
    unittest.main()
