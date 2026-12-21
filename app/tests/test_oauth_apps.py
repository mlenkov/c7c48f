import os
import unittest
from pathlib import Path

from auth import oauth_apps
from auth.secrets import generate_key
from storage import db
from tests.db_isolation import TemporaryDatabaseTest


class RegistryTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        self._old = {k: os.environ.get(k) for k in (
            "MAIS_MCP_TOKEN_ENCRYPTION_KEY", "MAIS_MCP_PUBLIC_BASE",
            "YANDEX_PROVIDER_REDIRECT_URI", "YANDEX_DIRECT_CLIENT_ID",
            "YANDEX_DIRECT_CLIENT_SECRET", "YANDEX_METRICA_CLIENT_ID",
            "YANDEX_METRICA_CLIENT_SECRET", "YANDEX_DISK_CLIENT_ID",
            "YANDEX_DISK_CLIENT_SECRET", "YANDEX_AUDIENCE_CLIENT_ID",
            "YANDEX_AUDIENCE_CLIENT_SECRET", "YANDEX_PROVIDER_CLIENT_ID",
            "YANDEX_PROVIDER_CLIENT_SECRET", "YANDEX_DIRECT_SCOPES",
            "MAIS_MCP_OAUTH_WEB_REDIRECT")}
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        for key in self._old:
            if key != "MAIS_MCP_TOKEN_ENCRYPTION_KEY":
                os.environ.pop(key, None)
        super().setUp()

    def tearDown(self):
        try:
            from integrations import settings
            settings.clear_cache()
        except Exception:
            pass
        super().tearDown()
        for key, value in self._old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_registry_covers_four_sources(self):
        self.assertTrue({"direct", "metrica", "disk", "audience"}.issubset(set(oauth_apps.SOURCES)))
        self.assertGreaterEqual(len(oauth_apps.all_apps()), 4)

    def test_unconfigured_source(self):
        app = oauth_apps.get("direct")
        self.assertFalse(app["configured"])
        self.assertFalse(app["enabled"])
        self.assertEqual(app["origin"], "none")

    def test_saved_app_wins_and_secret_is_encrypted(self):
        oauth_apps.save("direct", client_id="cid", secret="super-secret",
                        scopes="direct:api login:info", updated_by="demo-owner")
        row = db.query_one("SELECT secret_enc FROM oauth_apps WHERE source='direct'")
        self.assertNotIn("super-secret", row["secret_enc"])
        app = oauth_apps.get("direct")
        self.assertEqual(app["client_id"], "cid")
        self.assertEqual(app["client_secret"], "super-secret")
        self.assertEqual(app["origin"], "db")

    def test_saved_app_shadows_env(self):
        oauth_apps.save("direct", client_id="db-id", secret="db-secret",
                        scopes="direct:api login:info")
        os.environ["YANDEX_DIRECT_CLIENT_ID"] = "env-id"
        os.environ["YANDEX_DIRECT_CLIENT_SECRET"] = "env-secret"
        app = oauth_apps.get("direct")
        self.assertEqual(app["origin"], "db")
        self.assertEqual(app["client_id"], "db-id")
        self.assertEqual(app["client_secret"], "db-secret")

    def test_broken_ciphertext_blocks_env_fallback(self):
        oauth_apps.save("direct", client_id="db-id", secret="db-secret",
                        scopes="direct:api login:info")
        db.execute("UPDATE oauth_apps SET secret_enc='not-a-fernet-token' WHERE source='direct'")
        os.environ["YANDEX_DIRECT_CLIENT_ID"] = "env-id"
        os.environ["YANDEX_DIRECT_CLIENT_SECRET"] = "env-secret"
        app = oauth_apps.get("direct")
        self.assertEqual(app["origin"], "db")
        self.assertFalse(app["configured"])
        self.assertEqual(app["client_secret"], "")
        self.assertEqual(app["client_id"], "db-id")

    def test_missing_secret_blocks_env_fallback(self):
        oauth_apps.save("direct", client_id="db-id", secret="db-secret",
                        scopes="direct:api login:info")
        db.execute("UPDATE oauth_apps SET secret_enc='' WHERE source='direct'")
        os.environ["YANDEX_DIRECT_CLIENT_ID"] = "env-id"
        os.environ["YANDEX_DIRECT_CLIENT_SECRET"] = "env-secret"
        app = oauth_apps.get("direct")
        self.assertEqual(app["origin"], "db")
        self.assertFalse(app["configured"])

    def test_direct_default_scope_is_api_and_login_is_allowed(self):
        # API-приложение без Web-callback: по умолчанию только direct:api.
        app = oauth_apps.get("direct")
        self.assertEqual(app["scopes"], "direct:api")
        self.assertEqual(set(oauth_apps.allowed_scopes("direct")),
                         {"direct:api", "login:info"})

    def test_env_scope_override(self):
        os.environ["YANDEX_DIRECT_CLIENT_ID"] = "env-id"
        os.environ["YANDEX_DIRECT_CLIENT_SECRET"] = "env-secret"
        os.environ["YANDEX_DIRECT_SCOPES"] = "direct:api login:info"
        self.assertEqual(oauth_apps.get("direct")["scopes"], "direct:api login:info")

    def test_web_redirect_env_override(self):
        self.assertFalse(oauth_apps.web_redirect("direct"))
        os.environ["MAIS_MCP_OAUTH_WEB_REDIRECT"] = "direct,metrica"
        try:
            self.assertTrue(oauth_apps.web_redirect("direct"))
        finally:
            os.environ.pop("MAIS_MCP_OAUTH_WEB_REDIRECT", None)
        self.assertFalse(oauth_apps.web_redirect("direct"))


    def test_disabled_blocks_env_fallback(self):
        oauth_apps.save("direct", client_id="cid", secret="s", scopes="direct:api", enabled=False)
        os.environ["YANDEX_DIRECT_CLIENT_ID"] = "env-id"
        os.environ["YANDEX_DIRECT_CLIENT_SECRET"] = "env-secret"
        app = oauth_apps.get("direct")
        self.assertFalse(app["configured"])
        self.assertEqual(app["origin"], "disabled")

    def test_save_without_secret_keeps_old_one(self):
        oauth_apps.save("metrica", client_id="cid", secret="old",
                        scopes="metrika:read login:info")
        result = oauth_apps.save("metrica", client_id="cid", secret=None,
                                 scopes="metrika:read login:info")
        self.assertEqual(oauth_apps.get("metrica")["client_secret"], "old")
        # save() отдаёт безопасное представление, не расшифрованный секрет.
        self.assertNotIn("client_secret", result)
        self.assertTrue(result["configured"])

    def test_client_id_change_without_secret_is_rejected(self):
        oauth_apps.save("metrica", client_id="cid", secret="old",
                        scopes="metrika:read login:info")
        with self.assertRaises(ValueError) as caught:
            oauth_apps.save("metrica", client_id="cid2", secret=None,
                            scopes="metrika:read login:info")
        self.assertIn("client_id changed", str(caught.exception))
        self.assertEqual(oauth_apps.get("metrica")["client_id"], "cid")

    def test_web_source_save_requires_login_info(self):
        with self.assertRaises(ValueError) as caught:
            oauth_apps.save("metrica", client_id="cid", secret="s",
                            scopes="metrika:read")
        self.assertIn("login:info", str(caught.exception))
        self.assertIsNone(db.query_one("SELECT * FROM oauth_apps WHERE source='metrica'"))

    def test_direct_save_does_not_require_login_info(self):
        # Direct использует API-приложение без Web-callback (поток кода):
        # группа login ему недоступна и не нужна.
        app = oauth_apps.save("direct", client_id="cid", secret="s", scopes="direct:api")
        self.assertTrue(app["configured"])

    def test_audience_save_also_requires_login_info(self):
        with self.assertRaises(ValueError):
            oauth_apps.save("audience", client_id="cid", secret="s",
                            scopes="audience:read")
        self.assertIsNone(db.query_one("SELECT * FROM oauth_apps WHERE source='audience'"))

    def test_enabled_save_without_secret_raises(self):
        for secret in (None, ""):
            with self.assertRaises(ValueError):
                oauth_apps.save("direct", client_id="cid", secret=secret,
                                scopes="direct:api login:info")
        self.assertIsNone(db.query_one("SELECT * FROM oauth_apps WHERE source='direct'"))

    def test_enabled_save_with_broken_stored_secret_raises(self):
        oauth_apps.save("direct", client_id="cid", secret="old",
                        scopes="direct:api login:info")
        db.execute("UPDATE oauth_apps SET secret_enc='not-a-fernet-token' WHERE source='direct'")
        with self.assertRaises(ValueError):
            oauth_apps.save("direct", client_id="cid", secret=None,
                            scopes="direct:api login:info")
        self.assertEqual(
            db.query_one("SELECT secret_enc FROM oauth_apps WHERE source='direct'")["secret_enc"],
            "not-a-fernet-token",
        )

    def test_unknown_scope_is_rejected(self):
        with self.assertRaises(ValueError):
            oauth_apps.save("direct", client_id="cid", secret="s", scopes="metrika:read")

    def test_scopes_accept_list_and_dedupe(self):
        oauth_apps.save("direct", client_id="cid", secret="s",
                        scopes=["direct:api", "login:info", "direct:api"])
        self.assertEqual(oauth_apps.get("direct")["scopes"], "direct:api login:info")

    def test_unknown_source_is_rejected(self):
        with self.assertRaises(ValueError):
            oauth_apps.get("wordstat")
        with self.assertRaises(ValueError):
            oauth_apps.save("wordstat", client_id="cid", secret="s", scopes="x")

    def test_all_apps_hides_secret(self):
        oauth_apps.save("direct", client_id="cid", secret="s",
                        scopes="direct:api login:info")
        self.assertNotIn("client_secret", oauth_apps.all_apps()[0])

    def test_callback_url_is_shared(self):
        self.assertEqual(
            oauth_apps.callback_url(),
            "http://100.75.118.96:18773/oauth/yandex-provider/callback",
        )

    def test_callback_url_honours_env(self):
        os.environ["MAIS_MCP_PUBLIC_BASE"] = "https://mais.test/"
        self.assertEqual(
            oauth_apps.callback_url(),
            "https://mais.test/oauth/yandex-provider/callback",
        )
        os.environ["YANDEX_PROVIDER_REDIRECT_URI"] = "https://override.test/cb"
        self.assertEqual(oauth_apps.callback_url(), "https://override.test/cb")


class UnifiedSettingsSourceOfTruthTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        self._old = {k: os.environ.get(k) for k in (
            "MAIS_MCP_TOKEN_ENCRYPTION_KEY", "MAIS_MCP_PUBLIC_BASE",
            "YANDEX_PROVIDER_REDIRECT_URI", "YANDEX_DIRECT_CLIENT_ID",
            "YANDEX_DIRECT_CLIENT_SECRET", "YANDEX_METRICA_CLIENT_ID",
            "YANDEX_METRICA_CLIENT_SECRET", "YANDEX_DISK_CLIENT_ID",
            "YANDEX_DISK_CLIENT_SECRET", "YANDEX_AUDIENCE_CLIENT_ID",
            "YANDEX_AUDIENCE_CLIENT_SECRET", "YANDEX_DIRECT_SCOPES",
            "MAIS_MCP_OAUTH_WEB_REDIRECT")}
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        for key in self._old:
            if key != "MAIS_MCP_TOKEN_ENCRYPTION_KEY":
                os.environ.pop(key, None)
        super().setUp()

    def tearDown(self):
        try:
            from integrations import settings
            settings.clear_cache()
        except Exception:
            pass
        super().tearDown()
        for key, value in self._old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_save_writes_nonsecret_to_integration_settings(self):
        from integrations import settings

        oauth_apps.save("direct", client_id="cid-1", secret="s1", scopes="direct:api", enabled=True)
        self.assertEqual(settings.get("direct", "client_id"), "cid-1")
        self.assertEqual(settings.get("direct", "scopes"), "direct:api")
        self.assertEqual(settings.get("direct", "enabled"), True)
        # Secret must never be stored in integration_settings.
        rows = db.query(
            "SELECT key, value FROM integration_settings WHERE plugin_code=?",
            ("direct",),
        )
        keys = {r["key"] for r in rows}
        self.assertNotIn("client_secret", keys)
        self.assertNotIn("secret", keys)
        self.assertNotIn("secret_enc", keys)
        dumped = " ".join(str(r["value"]) for r in rows)
        self.assertNotIn("s1", dumped)

    def test_get_prefers_integration_settings_over_legacy_row(self):
        from integrations import settings

        # Legacy row (as old versions wrote).
        db.execute(
            "INSERT INTO oauth_apps(source,client_id,secret_enc,scopes,enabled,updated_at,updated_by)"
            " VALUES(?,?,?,?,?,?,?)",
            ("metrica", "old-id", "", "metrika:read login:info", 1, "t", "u"),
        )
        # SoT in integration_settings overrides non-secret fields.
        settings.set_setting("metrica", "client_id", "new-id", updated_by="admin")
        settings.set_setting("metrica", "scopes", "metrika:read login:info", updated_by="admin")
        settings.set_setting("metrica", "enabled", False, updated_by="admin")

        app = oauth_apps.get("metrica")
        self.assertEqual(app["client_id"], "new-id")
        self.assertFalse(app["enabled"])
        self.assertEqual(app["origin"], "disabled")

    def test_legacy_row_without_integration_settings_still_works(self):
        # Simulate pre-migration DB: only oauth_apps row exists.
        oauth_apps.save("direct", client_id="cid", secret="sec", scopes="direct:api")
        # Remove integration_settings rows to emulate legacy state.
        db.execute("DELETE FROM integration_settings WHERE plugin_code=?", ("direct",))
        from integrations import settings
        settings.clear_cache()

        app = oauth_apps.get("direct")
        self.assertTrue(app["configured"])
        self.assertEqual(app["client_id"], "cid")
        self.assertEqual(app["client_secret"], "sec")
        self.assertEqual(app["scopes"], "direct:api")
        self.assertEqual(app["origin"], "db")

    def test_disabled_in_integration_settings_blocks_env_fallback(self):
        from integrations import settings

        settings.set_setting("direct", "enabled", False, updated_by="admin")
        settings.set_setting("direct", "client_id", "cid", updated_by="admin")
        os.environ["YANDEX_DIRECT_CLIENT_ID"] = "env-id"
        os.environ["YANDEX_DIRECT_CLIENT_SECRET"] = "env-secret"
        app = oauth_apps.get("direct")
        self.assertFalse(app["configured"])
        self.assertEqual(app["origin"], "disabled")

    def test_secret_stays_only_in_oauth_apps_table(self):
        oauth_apps.save("metrica", client_id="cid", secret="super-secret",
                        scopes="metrika:read login:info")
        row = db.query_one("SELECT secret_enc FROM oauth_apps WHERE source='metrica'")
        self.assertTrue(row["secret_enc"])
        self.assertNotIn("super-secret", row["secret_enc"])
        # no secret in integration_settings
        rows = db.query("SELECT key, value FROM integration_settings WHERE plugin_code='metrica'")
        self.assertTrue(any(r["key"] == "client_id" for r in rows))
        self.assertFalse(any("secret" in r["key"].lower() for r in rows))
        self.assertFalse(any("super-secret" in str(r["value"]) for r in rows))

    def test_integration_settings_cannot_store_secret_keys(self):
        from integrations import settings

        with self.assertRaises(ValueError):
            settings.set_setting("direct", "client_secret", "x")
        with self.assertRaises(ValueError):
            settings.set_setting("direct", "secret_enc", "x")
