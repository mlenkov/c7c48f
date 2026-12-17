"""D5: owner binding must be enforced for both OAuth flows."""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from tests.db_isolation import TemporaryDatabaseTest
from webapp import create_app


class OAuthOwnerBindingTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        # These tests assert "no connection created" on reject; disable demo seed.
        os.environ["MAIS_MCP_DEV_FIXTURES"] = "0"
        from storage import db
        db.reset_pool()
        os.environ.setdefault("MAIS_MCP_SECRET_KEY", "test-secret")
        self.app = create_app()
        self.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False, SECRET_KEY="test-secret")
        self.client = self.app.test_client()

    def _login(self, owner: str = "demo-owner"):
        with self.client.session_transaction() as sess:
            sess["owner"] = owner
            sess["yandex_login"] = owner

    def _connections(self):
        from storage import db
        rows = db.connect().execute("SELECT owner,source,account_ref FROM connections").fetchall()
        return [dict(r) for r in rows]

    def test_code_submit_rejects_foreign_login_and_creates_no_connection(self):
        self._login("demo-owner")
        fake = {"access_token": "at", "refresh_token": "rt", "expires_in": 3600}
        with patch("webapp.views.oauth.oauth_apps.web_redirect", return_value=False), \
             patch("webapp.views.oauth.yandex_provider.exchange_code", return_value=fake), \
             patch("webapp.views.oauth.yandex_provider.login_for", return_value="other-user"):
            resp = self.client.post("/oauth/yandex-provider/code", data={"source": "metrica", "code": "abc"})
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(self._connections(), [])

    def test_code_submit_rejects_unknown_login_for_nondirect_source(self):
        self._login("demo-owner")
        fake = {"access_token": "at", "refresh_token": "rt", "expires_in": 3600}
        with patch("webapp.views.oauth.oauth_apps.web_redirect", return_value=False), \
             patch("webapp.views.oauth.yandex_provider.exchange_code", return_value=fake), \
             patch("webapp.views.oauth.yandex_provider.login_for", return_value="unknown"):
            resp = self.client.post("/oauth/yandex-provider/code", data={"source": "metrica", "code": "abc"})
        self.assertIn(resp.status_code, (403, 502))
        self.assertEqual(self._connections(), [])

    def test_store_rejects_owner_mismatch(self):
        from storage import cabinet

        with self.assertRaises(cabinet.OwnerBindingError):
            cabinet.add_oauth_connection(
                "demo-owner", "direct", "other-user", "at", "rt", "2030-01-01T00:00:00Z"
            )
        self.assertEqual(self._connections(), [])

    def test_store_rejects_unknown_login(self):
        from storage import cabinet

        with self.assertRaises(cabinet.OwnerBindingError):
            cabinet.add_oauth_connection(
                "demo-owner", "direct", "unknown", "at", "rt", "2030-01-01T00:00:00Z"
            )
        self.assertEqual(self._connections(), [])


if __name__ == "__main__":
    unittest.main()
