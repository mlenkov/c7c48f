"""T-1.6a: brute-force throttle on /login/password."""

from __future__ import annotations

import os
import unittest
from pathlib import Path

from auth import users
from auth.secrets import generate_key
from storage import db
from tests.db_isolation import TemporaryDatabaseTest
from webapp import create_app
from webapp.views import auth as auth_view

_ENV = (
    "MAIS_MCP_DB_PATH",
    "MAIS_MCP_TOKEN_ENCRYPTION_KEY",
    "MAIS_MCP_SKIP_LEGACY",
    "MAIS_MCP_ADMIN_OWNERS",
)


class LoginThrottleTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self._old = {key: os.environ.get(key) for key in _ENV}
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
        os.environ["MAIS_MCP_ADMIN_OWNERS"] = "demo-owner"
        # reset in-memory throttle state (head only; absent on parent)
        bucket = getattr(auth_view, "_LOGIN_THROTTLE", None)
        if isinstance(bucket, dict):
            bucket.clear()
        blocked = getattr(auth_view, "_LOGIN_THROTTLE_BLOCKED", None)
        if isinstance(blocked, dict):
            blocked.clear()
        self.app = create_app()
        self.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        self.client = self.app.test_client()
        users.upsert("demo-owner", "owner@example.test", "Owner", make_owner=True)
        users.set_password("demo-owner", "secret123")

    def tearDown(self):
        for key, value in self._old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        super().tearDown()

    def _post_login(self, login: str = "demo-owner", password: str = "wrong", next_url: str = ""):
        return self.client.post(
            "/login/password",
            data={"login": login, "password": password, "next": next_url},
        )

    def test_6th_login_attempt_within_minute_returns_429(self):
        # 5 attempts are allowed (processed as auth failures), 6th is throttled.
        for i in range(5):
            resp = self._post_login(password="wrong-pass")
            self.assertNotEqual(
                resp.status_code,
                429,
                f"attempt {i + 1} should not be throttled yet (got {resp.status_code})",
            )
            self.assertEqual(resp.status_code, 401)

        resp = self._post_login(password="wrong-pass")
        self.assertEqual(resp.status_code, 429)
        body = resp.get_data(as_text=True).lower()
        self.assertTrue(
            ("too many" in body) or ("слишком" in body) or ("попробуйте" in body),
            body[:300],
        )
        self.assertIn("Retry-After", resp.headers)

    def test_throttled_attempt_is_recorded_in_audit_events(self):
        for _ in range(5):
            self._post_login(password="wrong-pass")
        resp = self._post_login(password="wrong-pass")
        self.assertEqual(resp.status_code, 429)

        rows = db.query(
            "SELECT event, outcome, owner, input_sha256 FROM audit_events WHERE event=? ORDER BY id DESC",
            ("login_throttled",),
        )
        self.assertTrue(rows, "expected login_throttled audit event")
        row = rows[0]
        self.assertEqual(row["event"], "login_throttled")
        self.assertEqual(row["outcome"], "throttled")
        # owner should be the normalized login target (not password/token)
        self.assertEqual(row["owner"], "demo-owner")
        self.assertTrue(row["input_sha256"])

    def test_successful_login_after_pause_works(self):
        # exhaust limit with bad attempts
        for _ in range(5):
            resp = self._post_login(password="wrong-pass")
            self.assertEqual(resp.status_code, 401)

        # simulate pause / window expiry by resetting throttle state (head).
        # On parent there is no throttle, so this is a no-op and login already works.
        bucket = getattr(auth_view, "_LOGIN_THROTTLE", None)
        if isinstance(bucket, dict):
            bucket.clear()
        blocked = getattr(auth_view, "_LOGIN_THROTTLE_BLOCKED", None)
        if isinstance(blocked, dict):
            blocked.clear()

        resp = self._post_login(password="secret123")
        self.assertEqual(resp.status_code, 303)
        self.assertEqual(resp.headers["Location"], "/integrations")
        with self.client.session_transaction() as sess:
            self.assertEqual(sess["owner"], "demo-owner")

    def test_throttle_is_per_ip_and_login(self):
        # different login should have independent bucket
        for _ in range(5):
            self._post_login(login="demo-owner", password="wrong-pass")
        # same ip but different login is not throttled by the owner's bucket
        resp = self._post_login(login="other-user", password="wrong-pass")
        self.assertNotEqual(resp.status_code, 429)
        # original login is throttled
        resp = self._post_login(login="demo-owner", password="wrong-pass")
        self.assertEqual(resp.status_code, 429)


if __name__ == "__main__":
    unittest.main()
