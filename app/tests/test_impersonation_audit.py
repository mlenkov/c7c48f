"""T-6.3: impersonation banner + audit + dangerous action blocking."""

from __future__ import annotations

import os
import unittest

from auth import admins as admin_store
from auth import users as user_store
from auth.secrets import generate_key
from storage import db
from tests.db_isolation import TemporaryDatabaseTest
from webapp import create_app


class ImpersonationAuditTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        self._old = {k: os.environ.get(k) for k in (
            "MAIS_MCP_TOKEN_ENCRYPTION_KEY",
            "MAIS_MCP_ADMIN_LOGINS",
        )}
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        os.environ.pop("MAIS_MCP_ADMIN_LOGINS", None)
        super().setUp()
        self.app = create_app()
        self.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        self.client = self.app.test_client()

        # users: admin and target
        self.admin = "admin-owner"
        self.target = "target-owner"
        user_store.upsert(self.admin, email="admin@example.com", name="Admin")
        user_store.upsert(self.target, email="target@example.com", name="Target")
        admin_store.add_admin(self.admin, added_by="test")

    def tearDown(self):
        super().tearDown()
        for key, value in self._old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _login_as_admin(self):
        with self.client.session_transaction() as sess:
            sess["owner"] = self.admin
            sess.pop("impersonator", None)

    def _impersonate(self):
        self._login_as_admin()
        resp = self.client.post(f"/admin/users/{self.target}/impersonate", follow_redirects=False)
        self.assertEqual(resp.status_code, 303)

    def test_impersonation_shows_banner_and_writes_audit_events(self):
        self._impersonate()

        # Banner must be present in cabinet UI (RED on parent: no banner marker).
        page = self.client.get("/integrations")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("data-impersonation-banner", html)
        self.assertIn("Вы действуете как", html)
        self.assertIn(self.target, html)

        # Start audit event must exist.
        start = db.query_one(
            "SELECT * FROM audit_events WHERE event=? AND owner=? ORDER BY id DESC LIMIT 1",
            ("admin_impersonate_start", self.admin),
        )
        self.assertIsNotNone(start)
        self.assertEqual(start["outcome"], self.target)

        # Stop returns to admin and logs end.
        stop = self.client.post("/admin/impersonate/stop", follow_redirects=False)
        self.assertEqual(stop.status_code, 303)
        end = db.query_one(
            "SELECT * FROM audit_events WHERE event=? AND owner=? ORDER BY id DESC LIMIT 1",
            ("admin_impersonate_stop", self.admin),
        )
        self.assertIsNotNone(end)

    def test_dangerous_token_action_blocked_during_impersonation(self):
        self._impersonate()
        # On parent there is no impersonation block for token creation -> RED on parent.
        resp = self.client.post(
            "/api/tokens",
            json={"name": "should-not-create", "days": 30, "scope": "read_only"},
        )
        self.assertEqual(resp.status_code, 403)
        data = resp.get_json() or {}
        self.assertIn("error", data)
        # Token must not be created.
        rows = db.query("SELECT * FROM agent_tokens WHERE owner=?", (self.target,))
        self.assertEqual(rows, [])


if __name__ == "__main__":
    unittest.main()
