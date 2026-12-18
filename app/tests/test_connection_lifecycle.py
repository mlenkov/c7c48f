"""Жизненный цикл подключения: refresh OAuth, реальная проверка, reauth."""

from __future__ import annotations

import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from auth.secrets import SecretStore, generate_key
from auth.store import STORE
from mais_mcp.errors import ToolError
from providers.yandex.common import ProviderError
from storage import cabinet, db
from webapp import create_app

OWNER = "demo-owner"


class ConnectionLifecycleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old = {k: os.environ.get(k) for k in (
            "MAIS_MCP_DB_PATH", "MAIS_MCP_TOKEN_ENCRYPTION_KEY", "MAIS_MCP_SKIP_LEGACY",
            "MAIS_MCP_OWNER", "YANDEX_FOLDER_ID", "MAIS_MCP_SECRET_KEY")}
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="mais-mcp-lifecycle-")
        root = Path(cls._tmpdir.name)
        (root / ".secrets").mkdir(mode=0o700, exist_ok=True)
        cls._old_root = cabinet.ROOT
        cabinet.ROOT = root
        cls.db_path = str(root / "lifecycle.sqlite3")
        os.environ["MAIS_MCP_DB_PATH"] = cls.db_path
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        os.environ["MAIS_MCP_SECRET_KEY"] = "test-key"
        os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
        os.environ["MAIS_MCP_OWNER"] = OWNER
        cls.key = os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"]
        cls.app = create_app()
        cls.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        cls.client = cls.app.test_client()
        with cls.client.session_transaction() as sess:
            sess["owner"] = OWNER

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
        db.execute("DELETE FROM account_meta")
        db.execute("DELETE FROM connections")
        db.execute("DELETE FROM secrets")

    # ------------------------------------------------------------------ helpers

    def _write_secret(self, token_ref: str, values: dict) -> None:
        store = SecretStore(token_ref, self.key)
        for name, value in values.items():
            if value:
                store.put(name, value)

    def _insert_connection(self, source: str, *, auth_type: str = "manual",
                           expires_at: str = "", secret: dict | None = None,
                           account_ref: str = "", site_id: int | None = None) -> tuple[str, str]:
        connection_id = str(uuid.uuid4())
        token_ref = ""
        if secret:
            token_ref = f"{source}-test-{uuid.uuid4().hex[:10]}"
            self._write_secret(token_ref, secret)
        db.execute(
            "INSERT INTO connections(connection_id,source,owner,label,account_ref,site_id,"
            "token_ref,full_access,auth_type,expires_at) VALUES(?,?,?,?,?,?,?,0,?,?)",
            (connection_id, source, OWNER, f"{source} test", account_ref, site_id,
             token_ref, auth_type, expires_at),
        )
        db.execute(
            "INSERT OR REPLACE INTO account_meta(connection_id,context_md,goals,shared_account_id,"
            "validation_state,validation_message,checked_at) VALUES(?,?,?,?,?,?,?)",
            (connection_id, "", "[]", "", "unchecked", "Доступ ещё не подтверждён проверкой.", None),
        )
        return connection_id, token_ref

    def _make_expired_oauth_connection(self, refresh_token: str | None = None):
        """OAuth-подключение с истёкшим токеном.

        Без refresh_token `resolve` не может обновить токен и обязан вернуть
        reauth_required, а не пропустить подключение к провайдеру.
        """
        secret = {"access_token": "expired-access", "expires_at": "2020-01-01T00:00:00Z"}
        if refresh_token:
            secret["refresh_token"] = refresh_token
        connection_id, token_ref = self._insert_connection(
            "direct", auth_type="oauth", expires_at="2020-01-01T00:00:00Z", secret=secret)
        return connection_id, OWNER, token_ref

    # --------------------------------------------------------------- resolve

    def test_expired_oauth_without_refresh_returns_reauth_required(self):
        connection_id, owner, _ = self._make_expired_oauth_connection()
        with self.assertRaises(ToolError) as ctx:
            STORE.resolve(connection_id, owner, "direct")
        self.assertEqual(ctx.exception.code, "reauth_required")
        self.assertTrue(ctx.exception.hint)
        self.assertNotIn("expired-access", str(ctx.exception.as_dict()))

    def test_expired_oauth_with_refresh_is_refreshed(self):
        connection_id, owner, _ = self._make_expired_oauth_connection(refresh_token="refresh-1")
        with patch("auth.yandex_provider.refresh",
                   return_value={"access_token": "fresh-access",
                                 "refresh_token": "refresh-2", "expires_in": 3600}) as refresh:
            row = STORE.resolve(connection_id, owner, "direct")
        refresh.assert_called_once()
        self.assertEqual(refresh.call_args.args, ("refresh-1", "direct"))
        self.assertEqual(row["auth_type"], "oauth")
        self.assertGreater(row["expires_at"], "2020-01-01T00:00:00Z")
        self.assertEqual(cabinet.oauth_tokens(connection_id)["access_token"], "fresh-access")

    def test_fresh_oauth_is_returned_without_refresh(self):
        connection_id, _ = self._insert_connection(
            "direct", auth_type="oauth", expires_at="2999-01-01T00:00:00Z",
            secret={"access_token": "fresh", "refresh_token": "r", "expires_at": "2999-01-01T00:00:00Z"})
        with patch("auth.yandex_provider.refresh") as refresh:
            row = STORE.resolve(connection_id, OWNER, "direct")
        refresh.assert_not_called()
        self.assertEqual(row["connection_id"], connection_id)

    def test_expired_manual_connection_is_not_blocked(self):
        connection_id, _ = self._insert_connection(
            "direct", auth_type="manual", expires_at="2020-01-01T00:00:00Z",
            secret={"token": "manual-token"})
        row = STORE.resolve(connection_id, OWNER, "direct")
        self.assertEqual(row["connection_id"], connection_id)

    def test_oauth_empty_db_expiry_uses_secret_expiry_and_requires_reauth(self):
        # DB expires_at пуст, срок лежит только в SecretStore и уже прошёл.
        connection_id, _ = self._insert_connection(
            "direct", auth_type="oauth", expires_at="",
            secret={"access_token": "expired-access",
                    "expires_at": "2020-01-01T00:00:00Z"})
        with self.assertRaises(ToolError) as ctx:
            STORE.resolve(connection_id, OWNER, "direct")
        self.assertEqual(ctx.exception.code, "reauth_required")
        self.assertNotIn("expired-access", str(ctx.exception.as_dict()))

    def test_oauth_empty_db_expiry_with_refresh_uses_secret_expiry(self):
        connection_id, _ = self._insert_connection(
            "direct", auth_type="oauth", expires_at="",
            secret={"access_token": "old-access", "refresh_token": "legacy-refresh",
                    "expires_at": "2020-01-01T00:00:00Z"})
        with patch("auth.yandex_provider.refresh",
                   return_value={"access_token": "fresh-access",
                                 "refresh_token": "fresh-refresh",
                                 "expires_in": 3600}) as refresh:
            row = STORE.resolve(connection_id, OWNER, "direct")
        refresh.assert_called_once()
        self.assertEqual(refresh.call_args.args, ("legacy-refresh", "direct"))
        self.assertGreater(row["expires_at"], "2020-01-01T00:00:00Z")
        self.assertEqual(cabinet.oauth_tokens(connection_id)["access_token"], "fresh-access")

    # ---------------------------------------------------------------- verify

    def test_verify_direct_calls_provider_and_marks_verified(self):
        connection_id, _ = self._insert_connection(
            "direct", secret={"token": "direct-token"}, account_ref="login")
        with patch("providers.yandex.direct.DirectBackend.get",
                   return_value={"result": {"Campaigns": []}}) as get:
            result = cabinet.verify_connection(OWNER, connection_id)
        get.assert_called_once()
        params = get.call_args.args[1]
        self.assertEqual(params["Page"]["Limit"], 1)
        self.assertEqual(result["state"], "verified")
        self.assertTrue(result["checked_at"])
        health = cabinet.connection_health(OWNER, connection_id)
        self.assertEqual(health["state"], "verified")
        self.assertEqual(health["checked_at"], result["checked_at"])

    def test_verify_provider_error_marks_failed_not_verified(self):
        connection_id, _ = self._insert_connection(
            "direct", secret={"token": "direct-token"})
        with patch("providers.yandex.direct.DirectBackend.get",
                   side_effect=ProviderError("provider_error", "provider HTTP 500")):
            result = cabinet.verify_connection(OWNER, connection_id)
        self.assertEqual(result["state"], "failed")
        self.assertEqual(cabinet.connection_health(OWNER, connection_id)["state"], "failed")

    def test_verify_reauth_error_marks_reauth_required(self):
        connection_id, _ = self._insert_connection(
            "metrica", secret={"token": "metrica-token"})
        with patch("providers.yandex.metrica.MetricaBackend.counters_list",
                   side_effect=ProviderError("reauth_required", "provider HTTP 401")):
            result = cabinet.verify_connection(OWNER, connection_id)
        self.assertEqual(result["state"], "reauth_required")

    def test_verify_unexpected_exception_is_failed_and_safe(self):
        connection_id, _ = self._insert_connection(
            "direct", secret={"token": "supersecret-value"})
        with patch("providers.yandex.direct.DirectBackend.get",
                   side_effect=RuntimeError("Authorization: Bearer supersecret-value")):
            result = cabinet.verify_connection(OWNER, connection_id)
        self.assertEqual(result["state"], "failed")
        self.assertNotIn("supersecret-value", result["message"])

    def test_verify_redacts_bare_token_value_from_exception(self):
        token = "bare-secret-token-12345"
        connection_id, _ = self._insert_connection("direct", secret={"token": token})
        with patch("providers.yandex.direct.DirectBackend.get",
                   side_effect=RuntimeError("boom " + token)):
            result = cabinet.verify_connection(OWNER, connection_id)
        self.assertEqual(result["state"], "failed")
        self.assertNotIn(token, result["message"])
        self.assertNotIn(token, cabinet.connection_health(OWNER, connection_id)["message"])
        row = db.query_one(
            "SELECT validation_message FROM account_meta WHERE connection_id=?",
            (connection_id,))
        self.assertNotIn(token, row["validation_message"])
        body = self.client.get("/api/integrations").get_data(as_text=True)
        self.assertNotIn(token, body)

    def test_verify_wordstat_unavailable_is_not_verified(self):
        connection_id, _ = self._insert_connection("wordstat")
        with patch("providers.yandex.wordstat.WordstatBackend.regions_tree",
                   side_effect=ProviderError(
                       "provider_unavailable",
                       "YANDEX_FOLDER_ID and encrypted Yandex Cloud API key are required")):
            result = cabinet.verify_connection(OWNER, connection_id)
        self.assertIn(result["state"], ("failed", "reauth_required"))
        self.assertNotEqual(result["state"], "verified")

    def test_verify_callibri_calls_fetch_sites(self):
        connection_id, _ = self._insert_connection(
            "callibri", secret={"access_token": "callibri-token"},
            account_ref="test@example.com", site_id=100001)
        with patch("providers.callibri.live.fetch_sites",
                   return_value=[{"site_id": 100001}]) as fetch:
            result = cabinet.verify_connection(OWNER, connection_id)
        fetch.assert_called_once_with("test@example.com", "callibri-token")
        self.assertEqual(result["state"], "verified")

    # -------------------------------------------------------------------- UI

    def test_integrations_page_shows_lifecycle_fields_and_reauth_link(self):
        connection_id, _ = self._insert_connection(
            "direct", auth_type="oauth", expires_at="2020-01-01T00:00:00Z",
            secret={"access_token": "hidden-token", "refresh_token": "r",
                    "expires_at": "2020-01-01T00:00:00Z"})
        db.execute(
            "UPDATE account_meta SET validation_state=?, validation_message=?, checked_at=?"
            " WHERE connection_id=?",
            ("reauth_required", "Переподключите источник.", "2026-12-05T10:00:00Z", connection_id),
        )
        body = self.client.get("/integrations").get_data(as_text=True)
        self.assertIn("OAuth", body)
        self.assertIn("2020-01-01", body)
        self.assertIn("Переподключить", body)
        self.assertIn(f"integration_id={connection_id}", body)
        self.assertIn("Переподключите источник.", body)
        self.assertNotIn("hidden-token", body)

    def test_api_verify_returns_state_without_secret(self):
        connection_id, _ = self._insert_connection(
            "direct", secret={"token": "hidden-token"})
        with patch("providers.yandex.direct.DirectBackend.get",
                   return_value={"result": {"Campaigns": []}}):
            response = self.client.post(f"/api/integrations/{connection_id}/verify", json={})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["state"], "verified")
        self.assertNotIn("hidden-token", response.get_data(as_text=True))

    def test_api_list_integrations_includes_lifecycle_fields(self):
        connection_id, _ = self._insert_connection(
            "direct", auth_type="oauth", expires_at="2999-01-01T00:00:00Z",
            secret={"access_token": "hidden-token"})
        response = self.client.get("/api/integrations")
        row = next(r for r in response.get_json()["integrations"]
                   if r["connection_id"] == connection_id)
        self.assertEqual(row["auth_type"], "oauth")
        self.assertEqual(row["expires_at"], "2999-01-01T00:00:00Z")
        self.assertIn("validation_state", row)
        self.assertNotIn("hidden-token", response.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
