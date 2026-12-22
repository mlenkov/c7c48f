import os
import unittest

from auth import oauth_apps
from auth.secrets import generate_key
from storage import db
from tests.db_isolation import TemporaryDatabaseTest


class IntegrationSettingsTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from integrations import settings
        settings.clear_cache()

    def tearDown(self):
        from integrations import settings
        settings.clear_cache()
        super().tearDown()



    def test_allowed_keys_works_even_if_module_name_set_is_shadowed(self):
        # Regression: module exposes `set()` function; allowed_keys() must not
        # accidentally call it when building the allowed-values map.
        from integrations import settings

        allowed = settings.allowed_keys()
        self.assertIn("oauth_flow", allowed)
        self.assertEqual(allowed["oauth_flow"], {"code_flow", "web_redirect"})
    def test_set_get_list_roundtrip(self):
        from integrations import settings

        self.assertIsNone(settings.get("direct", "oauth_flow"))
        settings.set("direct", "oauth_flow", "web_redirect", updated_by="admin1")
        self.assertEqual(settings.get("direct", "oauth_flow"), "web_redirect")

        rows = settings.list_settings("direct")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["plugin_code"], "direct")
        self.assertEqual(rows[0]["key"], "oauth_flow")
        self.assertEqual(rows[0]["value"], "web_redirect")
        self.assertEqual(rows[0]["updated_by"], "admin1")
        self.assertTrue(rows[0]["updated_at"])

        # upsert
        settings.set("direct", "oauth_flow", "code_flow", updated_by="admin2")
        self.assertEqual(settings.get("direct", "oauth_flow"), "code_flow")
        rows = settings.list_settings("direct")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["updated_by"], "admin2")

    def test_unknown_or_bad_values_are_rejected(self):
        from integrations import settings

        with self.assertRaises(ValueError):
            settings.set("direct", "oauth_flow", "magic")
        with self.assertRaises(ValueError):
            settings.set("direct", "unknown_key", "x")

    def test_no_secrets_table_is_plain_json_not_secret_store(self):
        from integrations import settings

        settings.set("direct", "oauth_flow", "web_redirect", updated_by="admin")
        row = db.query_one(
            "SELECT value FROM integration_settings WHERE plugin_code=? AND key=?",
            ("direct", "oauth_flow"),
        )
        # stored as plain JSON string, not encrypted blob
        self.assertEqual(row["value"], '"web_redirect"')

    def test_reset_setting_removes_db_override(self):
        from integrations import settings

        settings.set_setting("direct", "oauth_flow", "web_redirect", updated_by="admin")
        self.assertEqual(settings.get("direct", "oauth_flow"), "web_redirect")
        settings.reset_setting("direct", "oauth_flow")
        self.assertIsNone(settings.get("direct", "oauth_flow"))
        self.assertEqual(settings.list_settings("direct"), [])

    def test_cache_is_used_and_clear_cache_invalidates(self):
        from integrations import settings

        settings.set("metrica", "oauth_flow", "code_flow", updated_by="admin")
        self.assertEqual(settings.get("metrica", "oauth_flow"), "code_flow")

        # Change DB underneath; cached value should still be returned.
        db.execute(
            "UPDATE integration_settings SET value=? WHERE plugin_code=? AND key=?",
            ('"web_redirect"', "metrica", "oauth_flow"),
        )
        self.assertEqual(settings.get("metrica", "oauth_flow"), "code_flow")

        settings.clear_cache()
        self.assertEqual(settings.get("metrica", "oauth_flow"), "web_redirect")

    def test_cache_ttl_expires(self):
        from integrations import settings

        settings.set("metrica", "oauth_flow", "code_flow", updated_by="admin")
        self.assertEqual(settings.get("metrica", "oauth_flow"), "code_flow")

        db.execute(
            "UPDATE integration_settings SET value=? WHERE plugin_code=? AND key=?",
            ('"web_redirect"', "metrica", "oauth_flow"),
        )
        # Force expiry without sleeping.
        key = ("metrica", "oauth_flow")
        ts, value = settings._cache[key]
        settings._cache[key] = (ts - settings._CACHE_TTL_SECONDS - 1, value)

        self.assertEqual(settings.get("metrica", "oauth_flow"), "web_redirect")


class EffectiveOauthFlowTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        self._old = {k: os.environ.get(k) for k in (
            "MAIS_MCP_TOKEN_ENCRYPTION_KEY",
            "MAIS_MCP_OAUTH_WEB_REDIRECT",
        )}
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        os.environ.pop("MAIS_MCP_OAUTH_WEB_REDIRECT", None)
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

    def test_defaults_match_current_behavior(self):
        from integrations import settings

        self.assertEqual(settings.effective_oauth_flow("direct")["value"], "code_flow")
        self.assertEqual(settings.effective_oauth_flow("direct")["source"], "default")
        self.assertFalse(oauth_apps.web_redirect("direct"))

        self.assertEqual(settings.effective_oauth_flow("metrica")["value"], "web_redirect")
        self.assertEqual(settings.effective_oauth_flow("metrica")["source"], "default")
        self.assertTrue(oauth_apps.web_redirect("metrica"))

        self.assertTrue(oauth_apps.web_redirect("disk"))
        self.assertTrue(oauth_apps.web_redirect("audience"))

    def test_db_setting_overrides_default(self):
        from integrations import settings

        settings.set("direct", "oauth_flow", "web_redirect", updated_by="admin")
        eff = settings.effective_oauth_flow("direct")
        self.assertEqual(eff["value"], "web_redirect")
        self.assertEqual(eff["source"], "db")
        self.assertTrue(oauth_apps.web_redirect("direct"))

        # can also force metrica to code_flow from DB
        settings.set("metrica", "oauth_flow", "code_flow", updated_by="admin")
        self.assertFalse(oauth_apps.web_redirect("metrica"))

    def test_env_override_is_highest_priority(self):
        from integrations import settings

        settings.set("direct", "oauth_flow", "web_redirect", updated_by="admin")
        os.environ["MAIS_MCP_OAUTH_WEB_REDIRECT"] = "metrica"
        # env wins: direct was DB-enabled but env says only metrica
        self.assertFalse(oauth_apps.web_redirect("direct"))
        eff = settings.effective_oauth_flow("direct")
        self.assertEqual(eff["source"], "env")
        self.assertEqual(eff["value"], "code_flow")

        self.assertTrue(oauth_apps.web_redirect("metrica"))
        effm = settings.effective_oauth_flow("metrica")
        self.assertEqual(effm["source"], "env")

    def test_empty_env_override_means_none(self):
        # explicit empty env means "no web redirect sources" (compat with old behavior)
        os.environ["MAIS_MCP_OAUTH_WEB_REDIRECT"] = ""
        self.assertFalse(oauth_apps.web_redirect("metrica"))

    def test_effective_config_for_ui_exposes_source_default_options_and_reset(self):
        from integrations import settings

        rows = settings.effective_config_for_ui("metrica")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["key"], "oauth_flow")
        self.assertEqual(row["value"], "web_redirect")
        self.assertEqual(row["source"], "default")
        self.assertEqual(row["default"], "web_redirect")
        self.assertEqual(row["options"], ["code_flow", "web_redirect"])

        settings.set_setting("metrica", "oauth_flow", "code_flow", updated_by="admin")
        rows2 = settings.effective_config_for_ui("metrica")
        self.assertEqual(rows2[0]["value"], "code_flow")
        self.assertEqual(rows2[0]["source"], "db")

        settings.reset_setting("metrica", "oauth_flow")
        rows3 = settings.effective_config_for_ui("metrica")
        self.assertEqual(rows3[0]["value"], "web_redirect")
        self.assertEqual(rows3[0]["source"], "default")

    def test_effective_config_for_ui_empty_for_non_oauth_plugin(self):
        from integrations import settings

        self.assertEqual(settings.effective_config_for_ui("max"), [])
