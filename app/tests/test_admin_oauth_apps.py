"""Task 3: админ-редактор OAuth-приложений по источникам."""

from __future__ import annotations

import os
import re
import unittest
from pathlib import Path

from auth import oauth_apps
from auth.secrets import SecretStore, generate_key
from storage import db
from tests.db_isolation import TemporaryDatabaseTest
from webapp import create_app

_ISOLATED_ENV = (
    "MAIS_MCP_TOKEN_ENCRYPTION_KEY",
    "MAIS_MCP_PUBLIC_BASE",
    "YANDEX_PROVIDER_REDIRECT_URI",
    "YANDEX_DIRECT_CLIENT_ID",
    "YANDEX_DIRECT_CLIENT_SECRET",
    "YANDEX_METRICA_CLIENT_ID",
    "YANDEX_METRICA_CLIENT_SECRET",
    "YANDEX_DISK_CLIENT_ID",
    "YANDEX_DISK_CLIENT_SECRET",
    "YANDEX_AUDIENCE_CLIENT_ID",
    "YANDEX_AUDIENCE_CLIENT_SECRET",
    "YANDEX_PROVIDER_CLIENT_ID",
    "YANDEX_PROVIDER_CLIENT_SECRET",
)


class AdminOauthAppsTest(TemporaryDatabaseTest, unittest.TestCase):
    ADMIN = "oauth-admin"
    PLAIN = "plain.user"

    def setUp(self):
        super().setUp()
        self._old_env = {key: os.environ.get(key) for key in _ISOLATED_ENV}
        self._old_admin_owners = os.environ.get("MAIS_MCP_ADMIN_OWNERS")
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        for key in _ISOLATED_ENV:
            if key != "MAIS_MCP_TOKEN_ENCRYPTION_KEY":
                os.environ.pop(key, None)
        os.environ["MAIS_MCP_ADMIN_OWNERS"] = self.ADMIN

        self.app = create_app()
        self.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        self.guest = self.app.test_client()
        self.admin = self.app.test_client()
        with self.admin.session_transaction() as sess:
            sess["owner"] = self.ADMIN
            sess.permanent = True

    def tearDown(self):
        try:
            from integrations import settings as integration_settings
            integration_settings.clear_cache()
        except Exception:
            pass
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        if self._old_admin_owners is None:
            os.environ.pop("MAIS_MCP_ADMIN_OWNERS", None)
        else:
            os.environ["MAIS_MCP_ADMIN_OWNERS"] = self._old_admin_owners
        super().tearDown()

    def _plain_client(self):
        client = self.app.test_client()
        with client.session_transaction() as sess:
            sess["owner"] = self.PLAIN
            sess.permanent = True
        return client

    def _save_direct(self, *, secret="top-secret", enabled="1", scopes=("direct:api",)):
        return self.admin.post(
            "/admin/oauth-apps/direct",
            data={
                "client_id": "cid",
                "secret": secret,
                "scopes": list(scopes),
                "enabled": enabled,
            },
            follow_redirects=True,
        )

    def _app_card(self, page: str, source: str) -> str:
        match = re.search(
            rf'<section class="[^"]*" data-oauth-source="{source}">(.*?)</section>',
            page, re.S,
        )
        self.assertIsNotNone(match, f"нет карточки источника {source}")
        return match.group(1)

    def _page(self) -> str:
        response = self.admin.get("/admin/oauth-apps")
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def test_admin_sees_page(self):
        page = self._page()
        self.assertIn("Яндекс Директ", page)
        self.assertIn("Яндекс Метрика", page)
        self.assertIn("Яндекс Диск", page)
        self.assertIn("Яндекс Аудитории", page)
        self.assertIn("/oauth/yandex-provider/callback", page)

    def test_none_state_has_neutral_badge(self):
        card = self._app_card(self._page(), "direct")
        self.assertIn('badge-neutral', card)
        self.assertIn('data-tone="neutral"', card)
        self.assertIn('>не настроено</span>', card)

    def test_non_admin_is_forbidden(self):
        self.assertEqual(self._plain_client().get("/admin/oauth-apps").status_code, 403)

    def test_guest_is_redirected(self):
        response = self.guest.get("/admin/oauth-apps")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].startswith("/login?next="))

    def test_save_stores_secret_but_never_renders_it(self):
        response = self._save_direct()
        page = response.get_data(as_text=True)
        self.assertNotIn("top-secret", page)
        self.assertTrue(oauth_apps.configured("direct"))
        row = db.query_one("SELECT secret_enc FROM oauth_apps WHERE source='direct'")
        self.assertNotIn("top-secret", row["secret_enc"])
        card = self._app_card(page, "direct")
        self.assertIn('badge-success', card)
        self.assertIn('data-tone="success"', card)
        self.assertIn('>настроено</span>', card)

    def test_post_by_non_admin_is_forbidden_and_not_saved(self):
        response = self._plain_client().post(
            "/admin/oauth-apps/direct",
            data={"client_id": "cid", "secret": "s", "scopes": ["direct:api"],
                  "enabled": "1"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(oauth_apps.configured("direct"))

    def test_bad_scope_does_not_save(self):
        response = self.admin.post(
            "/admin/oauth-apps/direct",
            data={"client_id": "cid", "secret": "s", "scopes": ["metrika:read"],
                  "enabled": "1"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Недопустимый scope", response.get_data(as_text=True))
        self.assertFalse(oauth_apps.configured("direct"))
        self.assertIsNone(db.query_one("SELECT * FROM oauth_apps WHERE source='direct'"))
        self.assertIsNone(
            db.query_one("SELECT * FROM audit_events WHERE event='oauth_app_updated'")
        )

    def test_enabled_save_without_secret_is_rejected(self):
        response = self.admin.post(
            "/admin/oauth-apps/direct",
            data={"client_id": "cid", "scopes": ["direct:api", "login:info"],
                  "enabled": "1"},
            follow_redirects=True,
        )
        self.assertIn("Укажите секрет", response.get_data(as_text=True))
        self.assertFalse(oauth_apps.configured("direct"))
        self.assertIsNone(db.query_one("SELECT * FROM oauth_apps WHERE source='direct'"))

    def test_enabled_save_without_login_info_is_rejected_for_web_source(self):
        response = self.admin.post(
            "/admin/oauth-apps/metrica",
            data={"client_id": "cid", "secret": "s", "scopes": ["metrika:read"],
                  "enabled": "1"},
            follow_redirects=True,
        )
        self.assertIn("login:info", response.get_data(as_text=True))
        self.assertFalse(oauth_apps.configured("metrica"))
        self.assertIsNone(db.query_one("SELECT * FROM oauth_apps WHERE source='metrica'"))

    def test_blank_secret_keeps_previous_one(self):
        self._save_direct(secret="первый-секрет")
        response = self.admin.post(
            "/admin/oauth-apps/direct",
            data={"client_id": "cid", "secret": "",
                  "scopes": ["direct:api", "login:info"], "enabled": "1"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("первый-секрет", response.get_data(as_text=True))
        self.assertEqual(oauth_apps.get("direct")["client_secret"], "первый-секрет")
        self.assertEqual(oauth_apps.get("direct")["client_id"], "cid")

    def test_client_id_change_with_blank_secret_is_rejected(self):
        self._save_direct(secret="старый-секрет")
        response = self.admin.post(
            "/admin/oauth-apps/direct",
            data={"client_id": "cid-2", "secret": "",
                  "scopes": ["direct:api", "login:info"], "enabled": "1"},
            follow_redirects=True,
        )
        page = response.get_data(as_text=True)
        self.assertIn("введите секрет нового приложения", page.lower())
        self.assertNotIn("старый-секрет", page)
        self.assertEqual(oauth_apps.get("direct")["client_id"], "cid")
        self.assertEqual(oauth_apps.get("direct")["client_secret"], "старый-секрет")

    def test_whitespace_secret_is_treated_as_blank_and_kept(self):
        self._save_direct(secret="первый-секрет")
        response = self.admin.post(
            "/admin/oauth-apps/direct",
            data={"client_id": "cid", "secret": "   ",
                  "scopes": ["direct:api", "login:info"], "enabled": "1"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(oauth_apps.get("direct")["client_secret"], "первый-секрет")

    def test_whitespace_only_secret_cannot_enable_new_app(self):
        response = self.admin.post(
            "/admin/oauth-apps/direct",
            data={"client_id": "cid", "secret": "   ",
                  "scopes": ["direct:api", "login:info"], "enabled": "1"},
            follow_redirects=True,
        )
        self.assertIn("Укажите секрет", response.get_data(as_text=True))
        self.assertIsNone(db.query_one("SELECT * FROM oauth_apps WHERE source='direct'"))

    def test_extra_scopes_are_ignored_for_known_scope_sources(self):
        response = self.admin.post(
            "/admin/oauth-apps/direct",
            data={"client_id": "cid", "secret": "s",
                  "scopes": ["direct:api", "login:info"],
                  "extra_scopes": "metrika:read", "enabled": "1"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(oauth_apps.get("direct")["scopes"], "direct:api login:info")

    def test_enabled_without_scopes_is_rejected(self):
        response = self.admin.post(
            "/admin/oauth-apps/direct",
            data={"client_id": "cid", "secret": "s", "enabled": "1"},
            follow_redirects=True,
        )
        self.assertIn("хотя бы один scope", response.get_data(as_text=True))
        self.assertIsNone(db.query_one("SELECT * FROM oauth_apps WHERE source='direct'"))

    def test_page_disables_caching(self):
        response = self.admin.get("/admin/oauth-apps")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("Cache-Control"), "no-store")

    def test_csrf_token_rendered_and_post_without_token_rejected(self):
        csrf_app = create_app()
        csrf_app.config.update(TESTING=True)
        client = csrf_app.test_client()
        with client.session_transaction() as sess:
            sess["owner"] = self.ADMIN
            sess.permanent = True
        page = client.get("/admin/oauth-apps").get_data(as_text=True)
        self.assertIn('name="csrf_token"', page)
        response = client.post(
            "/admin/oauth-apps/direct",
            data={"client_id": "cid", "secret": "s", "scopes": ["direct:api"],
                  "enabled": "1"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(oauth_apps.configured("direct"))
        self.assertIsNone(db.query_one("SELECT * FROM oauth_apps WHERE source='direct'"))

    def test_disabled_state_is_shown(self):
        self._save_direct()
        response = self.admin.post(
            "/admin/oauth-apps/direct",
            data={"client_id": "cid", "secret": "", "scopes": ["direct:api"]},
            follow_redirects=True,
        )
        page = response.get_data(as_text=True)
        self.assertFalse(oauth_apps.configured("direct"))
        card = self._app_card(page, "direct")
        self.assertIn('badge-warning', card)
        self.assertIn('>выключено</span>', card)

    def test_env_state_has_neutral_badge(self):
        os.environ["YANDEX_METRICA_CLIENT_ID"] = "env-id"
        os.environ["YANDEX_METRICA_CLIENT_SECRET"] = "env-secret"
        card = self._app_card(self._page(), "metrica")
        self.assertIn('badge-neutral', card)
        self.assertIn('>из env</span>', card)


    def test_unreadable_secret_is_not_reported_as_configured(self):
        self._save_direct()
        db.execute(
            "UPDATE oauth_apps SET secret_enc='not-a-fernet-token' WHERE source='direct'"
        )
        self.assertFalse(oauth_apps.configured("direct"))
        card = self._app_card(self._page(), "direct")
        self.assertIn('badge-warning', card)
        self.assertIn('>секрет не читается</span>', card)
        self.assertNotIn("badge-success", card)

    def test_audit_event_has_source_and_no_secret(self):
        self._save_direct(secret="never-in-audit")
        events = db.query("SELECT * FROM audit_events WHERE event='oauth_app_updated'")
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event["owner"], self.ADMIN)
        self.assertEqual(event["tool"], "admin")
        self.assertEqual(event["outcome"],
                         "direct:client_id,secret=set,enabled=0->1")
        self.assertNotIn("never-in-audit", repr(dict(event)))
        self.assertNotIn("cid", repr(dict(event)))

    def test_audit_outcome_lists_changed_fields_without_values(self):
        self._save_direct(secret="старый-секрет")
        response = self.admin.post(
            "/admin/oauth-apps/direct",
            data={"client_id": "cid", "secret": "",
                  "scopes": ["direct:api", "login:info"], "enabled": "0"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        events = db.query(
            "SELECT outcome FROM audit_events WHERE event='oauth_app_updated' ORDER BY id"
        )
        self.assertEqual(events[-1]["outcome"], "direct:enabled=1->0,scopes")
        record = " ".join(row["outcome"] for row in events)
        for sensitive in ("старый-секрет", "cid", "direct:api login:info", "direct:api"):
            self.assertNotIn(sensitive, record)

    def test_audit_outcome_secret_change_without_values(self):
        self._save_direct(secret="старый-секрет")
        self._save_direct(secret="новый-секрет")
        events = db.query(
            "SELECT outcome FROM audit_events WHERE event='oauth_app_updated' ORDER BY id"
        )
        self.assertEqual(events[-1]["outcome"], "direct:secret=set")
        self.assertNotIn("секрет", events[-1]["outcome"])

    def test_audience_accepts_free_form_scopes(self):
        response = self.admin.post(
            "/admin/oauth-apps/audience",
            data={"client_id": "aud-cid", "secret": "aud-secret",
                  "extra_scopes": "audience:read\nlogin:info  custom:one",
                  "enabled": "1"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            oauth_apps.get("audience")["scopes"],
            "audience:read login:info custom:one",
        )
        self.assertNotIn("aud-secret", response.get_data(as_text=True))

    def test_unknown_source_is_not_found(self):
        response = self.admin.post(
            "/admin/oauth-apps/wordstat",
            data={"client_id": "cid", "secret": "s", "scopes": ["x"], "enabled": "1"},
        )
        self.assertEqual(response.status_code, 404)

    def test_links_from_users_and_system(self):
        for path in ("/admin/users", "/admin/system"):
            body = self.admin.get(path).get_data(as_text=True)
            self.assertIn('href="/admin/oauth-apps"', body, path)

    def test_admin_plugins_page_shows_effective_config_and_reset(self):
        from integrations import settings as integration_settings

        integration_settings.set_setting("metrica", "oauth_flow", "code_flow", updated_by=self.ADMIN)
        page = self.admin.get("/admin/plugins")
        self.assertEqual(page.status_code, 200)
        body = page.get_data(as_text=True)
        self.assertIn("Плагины", body)
        self.assertIn("oauth_flow", body)
        self.assertIn("code_flow", body)
        self.assertIn("источник: db", body)
        self.assertIn("default: web_redirect", body)
        self.assertIn("options: code_flow, web_redirect", body)
        self.assertIn("/admin/plugins/metrica/settings/oauth_flow/reset", body)

        reset = self.admin.post(
            "/admin/plugins/metrica/settings/oauth_flow/reset",
            follow_redirects=True,
        )
        self.assertEqual(reset.status_code, 200)
        reset_body = reset.get_data(as_text=True)
        self.assertIn("источник: default", reset_body)
        self.assertEqual(integration_settings.effective_oauth_flow("metrica")["source"], "default")

        event = db.query_one("SELECT * FROM audit_events WHERE event='integration_setting_reset'")
        self.assertIsNotNone(event)
        self.assertEqual(event["outcome"], "metrica:oauth_flow")


if __name__ == "__main__":
    unittest.main()
