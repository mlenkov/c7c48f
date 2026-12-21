"""OAuth провайдеров: URL по source, state, callback, refresh, шифрование токенов."""

from __future__ import annotations

import os
import unittest
import urllib.parse
from pathlib import Path
from unittest.mock import MagicMock, patch

from auth import oauth_apps, yandex_provider
from integrations import settings as integration_settings
from auth.secrets import SecretStore, generate_key
from auth.store import STORE
from mais_mcp.errors import ToolError
from storage import cabinet, db
from tests.db_isolation import TemporaryDatabaseTest
from webapp import create_app

OWNER = "demo-owner"
_YANDEX_ENV = tuple(
    f"YANDEX_{source.upper()}_{suffix}"
    for source in ("direct", "metrica", "disk", "audience")
    for suffix in ("CLIENT_ID", "CLIENT_SECRET")
)


class ProviderOAuthTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        integration_settings.clear_cache()
        self._old = {k: os.environ.get(k) for k in (
            "MAIS_MCP_TOKEN_ENCRYPTION_KEY", "MAIS_MCP_SECRET_KEY",
            "MAIS_MCP_OWNER", "MAIS_MCP_ADMIN_OWNERS", "MAIS_MCP_SKIP_LEGACY",
            "YANDEX_PROVIDER_REDIRECT_URI", *_YANDEX_ENV)}
        root = Path(self._temp_db_dir.name)
        (root / ".secrets").mkdir(mode=0o700, exist_ok=True)
        self._old_root = cabinet.ROOT
        cabinet.ROOT = root
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        os.environ["MAIS_MCP_SECRET_KEY"] = "test-key"
        os.environ["MAIS_MCP_OWNER"] = OWNER
        os.environ["MAIS_MCP_ADMIN_OWNERS"] = OWNER
        os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
        for key in _YANDEX_ENV:
            os.environ.pop(key, None)
        for src in ("direct","metrica","disk","audience"):
            os.environ[f"YANDEX_{src.upper()}_CLIENT_ID"] = "test-client"
            os.environ[f"YANDEX_{src.upper()}_CLIENT_SECRET"] = "test-secret"
        os.environ["YANDEX_PROVIDER_REDIRECT_URI"] = \
            "https://example.test/oauth/yandex-provider/callback"
        self.app = create_app()
        self.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess["owner"] = OWNER
            # Реальный Яндекс-логин из /info (Task 4): owner — mapped-значение.
            sess["yandex_login"] = "demo-owner"

    def tearDown(self):
        integration_settings.clear_cache()
        cabinet.ROOT = self._old_root
        super().tearDown()
        for key, value in self._old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _secret_path(self, token_ref: str):
        # Secrets are stored in DB now; keep helper name for minimal test churn.
        return token_ref

    def _write_legacy_app(self, client_id: str = "legacy-id",
                          client_secret: str = "legacy-secret") -> None:
        # Legacy file fallback removed.
        return None

    def _clear_provider_env(self) -> None:
        for key in ("YANDEX_PROVIDER_CLIENT_ID", "YANDEX_PROVIDER_CLIENT_SECRET",
                    *_YANDEX_ENV):
            os.environ.pop(key, None)

    def test_authorize_url_has_scope_and_client(self):
        url = yandex_provider.authorize_url("direct", "state123")
        parsed = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        self.assertEqual(parsed["client_id"], ["test-client"])
        self.assertEqual(parsed["state"], ["state123"])
        self.assertIn("direct:api", parsed["scope"][0])
        self.assertNotIn("login:info", parsed["scope"][0])
        self.assertNotIn("metrika:read", parsed["scope"][0])
        metrica = urllib.parse.parse_qs(urllib.parse.urlparse(
            yandex_provider.authorize_url("metrica", "state123")).query)
        self.assertIn("metrika:read", metrica["scope"][0])
        self.assertIn("login:info", metrica["scope"][0])
        self.assertEqual(parsed["response_type"], ["code"])
        self.assertEqual(parsed["force_confirm"], ["yes"])
        self.assertEqual(parsed["redirect_uri"],
                         ["https://example.test/oauth/yandex-provider/callback"])

    def test_authorize_url_uses_source_application(self):
        url = yandex_provider.authorize_url("metrica", "state-m")
        parsed = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        self.assertEqual(parsed["client_id"], ["test-client"])
        self.assertIn("metrika:read", parsed["scope"][0])
        self.assertNotIn("direct:api", parsed["scope"][0])

    def test_authorize_url_accepts_login_hint(self):
        url = yandex_provider.authorize_url("direct", "state123",
                                            login_hint="user@yandex.ru")
        parsed = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        self.assertEqual(parsed["login_hint"], ["user@yandex.ru"])

    def test_authorize_url_rejects_non_oauth_source(self):
        with self.assertRaises(ValueError):
            yandex_provider.authorize_url("wordstat", "state123")

    def test_start_redirects_to_yandex(self):
        response = self.client.get("/oauth/yandex-provider/start?source=metrica")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].startswith(
            "https://oauth.yandex.ru/authorize?"))
        state = urllib.parse.parse_qs(
            urllib.parse.urlparse(response.headers["Location"]).query)["state"][0]
        self.assertIsNotNone(cabinet.pop_oauth_state(state, OWNER))

    def test_start_requires_session(self):
        anon = self.app.test_client()
        response = anon.get("/oauth/yandex-provider/start?source=direct")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].startswith("/login?next="))

    def test_start_rejects_unknown_source(self):
        response = self.client.get("/oauth/yandex-provider/start?source=callibri")
        self.assertEqual(response.status_code, 400)
        body = response.get_data(as_text=True)
        self.assertIn("Яндекс Директ", body)
        self.assertIn("Яндекс Метрика", body)

    def test_start_rejects_non_oauth_store_source(self):
        response = self.client.get("/oauth/yandex-provider/start?source=wordstat")
        self.assertEqual(response.status_code, 400)

    def test_start_unconfigured_source_returns_503(self):
        oauth_apps.save("metrica", client_id="cid", secret="s",
                        scopes="metrika:read login:info", enabled=False)
        response = self.client.get("/oauth/yandex-provider/start?source=metrica")
        self.assertEqual(response.status_code, 503)
        self.assertIn("metrica", response.get_data(as_text=True))

    def test_callback_creates_oauth_connection(self):
        state = cabinet.create_oauth_state(OWNER, "metrica", None)
        with patch.object(yandex_provider, "exchange",
                          return_value={"access_token": "ya-access",
                                        "refresh_token": "ya-refresh",
                                        "expires_in": 3600}) as exchange, \
             patch.object(yandex_provider, "login_for", return_value="demo-owner"):
            response = self.client.get(
                f"/oauth/yandex-provider/callback?code=abc&state={state}")
        exchange.assert_called_once_with("abc", "metrica")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["Location"], "/integrations?connected=metrica")
        row = next(r for r in cabinet.connections(OWNER)
                   if r["source"] == "metrica" and r["auth_type"] == "oauth")
        self.assertIn("demo-owner", row["label"])
        self.assertEqual(row["oauth_client_id"], "test-client")
        tokens = cabinet.oauth_tokens(row["connection_id"])
        self.assertEqual(tokens["access_token"], "ya-access")
        row_secret = db.query_one("SELECT payload_enc FROM secrets WHERE ref=?", (row["token_ref"],))
        self.assertIsNotNone(row_secret)
        self.assertNotIn("ya-access", row_secret["payload_enc"])

    def test_callback_exchanges_with_state_source(self):
        state = cabinet.create_oauth_state(OWNER, "metrica", None)
        with patch.object(yandex_provider, "exchange", return_value={
                "access_token": "a", "refresh_token": "r", "expires_in": 3600}) as exchange, \
             patch.object(yandex_provider, "login_for", return_value="demo-owner"):
            self.client.get(
                f"/oauth/yandex-provider/callback?code=abc&state={state}&source=direct")
        exchange.assert_called_once_with("abc", "metrica")

    def test_callback_error_has_own_message_and_keeps_state(self):
        state = cabinet.create_oauth_state(OWNER, "metrica", None)
        response = self.client.get(
            f"/oauth/yandex-provider/callback?error=access_denied"
            f"&error_description=denied&state={state}")
        self.assertEqual(response.status_code, 400)
        body = response.get_data(as_text=True).lower()
        self.assertIn("доступ", body)
        self.assertNotIn("state истёк", body)
        self.assertIsNotNone(cabinet.pop_oauth_state(state, OWNER))

    def test_callback_error_description_is_truncated(self):
        description = "<script>alert(1)</script>" + "A" * 500
        response = self.client.get(
            "/oauth/yandex-provider/callback?"
            + urllib.parse.urlencode({"error": "access_denied",
                                      "error_description": description}))
        self.assertEqual(response.status_code, 400)
        body = response.get_data(as_text=True)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", body)
        self.assertNotIn("<script>alert(1)</script>", body)
        # 25 символов разметки + 175 символов описания = граница 200.
        self.assertIn("A" * 175, body)
        self.assertNotIn("A" * 176, body)

    def test_callback_reconnect_persists_oauth_client_id(self):
        cid = cabinet.add_oauth_connection(
            OWNER, "direct", OWNER, "old", "old-refresh",
            "2020-01-01T00:00:00Z", oauth_client_id="old-id")
        state = cabinet.create_oauth_state(OWNER, "direct", cid)
        with patch.object(yandex_provider, "exchange", return_value={
                "access_token": "new", "refresh_token": "new-refresh",
                "expires_in": 3600}), \
             patch.object(yandex_provider, "login_for", return_value="demo-owner"):
            response = self.client.get(
                f"/oauth/yandex-provider/callback?code=abc&state={state}")
        self.assertEqual(response.status_code, 303)
        row = db.query_one(
            "SELECT oauth_client_id FROM connections WHERE connection_id=?", (cid,))
        self.assertEqual(row["oauth_client_id"], "test-client")

    def test_callback_rejects_bad_state(self):
        response = self.client.get("/oauth/yandex-provider/callback?code=abc&state=forged")
        self.assertEqual(response.status_code, 400)
        self.assertIn("state", response.get_data(as_text=True).lower())

    def test_refresh_updates_token(self):
        cid = cabinet.add_oauth_connection(OWNER, "direct", OWNER,
                                           "old-access", "refresh-1", "2020-01-01T00:00:00Z")
        with patch.object(yandex_provider, "refresh",
                          return_value={"access_token": "new-access",
                                        "refresh_token": "refresh-2",
                                        "expires_in": 3600}):
            token = cabinet.refresh_connection_token(cid)
        self.assertEqual(token, "new-access")
        self.assertEqual(cabinet.oauth_tokens(cid)["access_token"], "new-access")
        row = db.query_one("SELECT auth_type, token_ref FROM connections WHERE connection_id=?",
                           (cid,))
        self.assertEqual(row["auth_type"], "oauth")

    def test_refresh_uses_connection_application(self):
        cid = cabinet.add_oauth_connection(
            OWNER, "direct", OWNER, "old", "r1", "2020-01-01T00:00:00Z",
            oauth_client_id="cid-direct")
        with patch.object(yandex_provider, "refresh",
                          return_value={"access_token": "new", "expires_in": 3600}) as refresh:
            cabinet.refresh_connection_token(cid)
        self.assertEqual(refresh.call_args.args[0], "r1")
        self.assertEqual(refresh.call_args.args[1], "direct")
        self.assertEqual(refresh.call_args.kwargs.get("client_id"), "cid-direct")

    def test_refresh_resolves_saved_client_id_to_current_app(self):
        oauth_apps.save("direct", client_id="new-id", secret="new-secret",
                        scopes="direct:api login:info")
        oauth_apps.save("metrica", client_id="old-id", secret="old-secret",
                        scopes="metrika:read login:info")
        with patch.object(yandex_provider, "_post",
                          return_value={"access_token": "a"}) as post:
            yandex_provider.refresh("r1", "direct", client_id="old-id")
        payload = post.call_args.args[0]
        self.assertEqual(payload["client_id"], "old-id")
        self.assertEqual(payload["client_secret"], "old-secret")

    def test_refresh_rejects_unresolvable_saved_client_id_without_provider_call(self):
        oauth_apps.save("direct", client_id="new-id", secret="new-secret",
                        scopes="direct:api login:info")
        with patch.object(yandex_provider, "_post") as post:
            with self.assertRaises(yandex_provider.ProviderOAuthError) as caught:
                yandex_provider.refresh("r1", "direct", client_id="gone-id")
        post.assert_not_called()
        self.assertIn("переподключите", caught.exception.args[0].lower())


    def test_refresh_never_uses_other_source_when_own_app_is_disabled(self):
        oauth_apps.save("direct", client_id="own-id", secret="own-secret",
                        scopes="direct:api login:info", enabled=False)
        oauth_apps.save("metrica", client_id="other-id", secret="other-secret",
                        scopes="metrika:read login:info")
        with patch.object(yandex_provider, "_post") as post:
            with self.assertRaises(yandex_provider.ProviderOAuthError) as caught:
                yandex_provider.refresh("r1", "direct", client_id="other-id")
        post.assert_not_called()
        self.assertIn("отключено", caught.exception.args[0].lower())

    def test_update_oauth_tokens_empty_client_id_does_not_overwrite(self):
        cid = cabinet.add_oauth_connection(
            OWNER, "direct", OWNER, "old", "r1", "2020-01-01T00:00:00Z",
            oauth_client_id="keep-id")
        cabinet.update_oauth_tokens(cid, OWNER, "new", "r2", "2030-01-01T00:00:00Z",
                                    oauth_client_id="")
        row = db.query_one(
            "SELECT oauth_client_id FROM connections WHERE connection_id=?", (cid,))
        self.assertEqual(row["oauth_client_id"], "keep-id")

    def test_login_for_non_dict_response_is_typed_error(self):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b"[]"
        with patch.object(yandex_provider.urllib.request, "urlopen",
                          return_value=response):
            with self.assertRaises(yandex_provider.ProviderOAuthError):
                yandex_provider.login_for("token")

    def test_wordstat_oauth_row_refreshes_to_token_reauth(self):
        token_ref = "oauth-wordstat-test"
        store = SecretStore(token_ref, os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"])
        store.put("access_token", "old-access")
        store.put("refresh_token", "old-refresh")
        db.execute(
            "INSERT INTO connections(connection_id,source,owner,label,token_ref,"
            "auth_type,expires_at,oauth_client_id) VALUES(?,?,?,?,?,'oauth',?,?)",
            ("wordstat-oauth", "wordstat", OWNER, "Wordstat OAuth", token_ref,
             "2020-01-01T00:00:00Z", ""),
        )
        with self.assertRaises(ToolError) as caught:
            STORE.resolve("wordstat-oauth", OWNER, "wordstat")
        self.assertEqual(caught.exception.code, "reauth_required")
        self.assertIn("токен", caught.exception.message.lower())


    def test_refresh_failure_needs_reauth(self):
        cid = cabinet.add_oauth_connection(
            OWNER, "direct", OWNER, "old", "r1", "2020-01-01T00:00:00Z")
        with patch.object(yandex_provider, "refresh",
                          side_effect=yandex_provider.ProviderOAuthError("denied")):
            result = cabinet.verify_connection(OWNER, cid)
        self.assertEqual(result["state"], "reauth_required")
        self.assertIn("переподключите", result["message"].lower())

    def test_add_oauth_connection_rejects_non_oauth_source(self):
        with self.assertRaises(ValueError):
            cabinet.add_oauth_connection(OWNER, "wordstat", "client", "a", "r", "")

    def test_integrations_page_shows_oauth_buttons(self):
        page = self.client.get("/integrations").get_data(as_text=True)
        self.assertIn("/oauth/yandex-provider/code?source=direct", page)
        self.assertIn("/oauth/yandex-provider/start?source=metrica", page)
        self.assertNotIn("/oauth/yandex-provider/start?source=wordstat", page)
        self.assertNotIn("/oauth/yandex-provider/start?source=callibri", page)
        self.assertIn("Через токен", page)

    def test_integrations_page_hides_unconfigured_oauth_button(self):
        self._clear_provider_env()
        oauth_apps.save("metrica", client_id="cid", secret="s",
                        scopes="metrika:read login:info", enabled=False)
        page = self.client.get("/integrations").get_data(as_text=True)
        self.assertNotIn("/oauth/yandex-provider/start?source=direct", page)
        self.assertNotIn("/oauth/yandex-provider/start?source=metrica", page)
        self.assertIn("Через токен", page)


if __name__ == "__main__":
    unittest.main()
