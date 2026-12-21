"""P3: форма подключения и ``add_connection`` читают один манифест.

Тесты фиксируют данные, которые кабинет писал до перехода на ``auth``:
``account_ref``, имена секретов и ``shared_account_id``. Расхождение здесь
означало бы, что одно и то же подключение выглядит по-разному в зависимости
от того, через форму его создали или через API.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from auth.secrets import SecretStore, generate_key
from storage import cabinet, db
from webapp import create_app

OWNER = "demo-owner"


class ConnectionFormsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old = {k: os.environ.get(k) for k in (
            "MAIS_MCP_DB_PATH", "MAIS_MCP_TOKEN_ENCRYPTION_KEY",
            "MAIS_MCP_SKIP_LEGACY", "MAIS_MCP_OWNER", "MAIS_MCP_SECRET_KEY")}
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="mais-mcp-forms-")
        root = Path(cls._tmpdir.name)
        (root / ".secrets").mkdir(mode=0o700, exist_ok=True)
        cls._old_root = cabinet.ROOT
        cabinet.ROOT = root
        os.environ["MAIS_MCP_DB_PATH"] = str(root / "forms.sqlite3")
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
        os.environ["MAIS_MCP_OWNER"] = OWNER
        os.environ["MAIS_MCP_SECRET_KEY"] = "test-key"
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

    def test_accountless_source_can_be_connected_without_fields(self):
        page = self.client.get("/integrations").get_data(as_text=True)
        self.assertIn('data-source-pick="wordstat"', page)
        self.assertIn(">Добавить</button>", page)

    def _wordstat_card(self) -> str:
        page = self.client.get("/integrations").get_data(as_text=True)
        self.assertIn('data-source="wordstat"', page)
        return page.split('data-source="wordstat"', 1)[1].split("</article>", 1)[0]

    def test_accountless_source_has_card_without_connection(self):
        card = self._wordstat_card()
        self.assertIn("без подключения", card.lower())
        self.assertNotIn("data-verify-connection", card)
        self.assertNotIn("data-delete-connection", card)

    def test_accountless_card_stays_without_verify_after_connection(self):
        cabinet.add_connection(OWNER, "wordstat", "Wordstat", {})
        card = self._wordstat_card()
        self.assertIn("Wordstat", card)
        self.assertNotIn("data-verify-connection", card)

    def test_oauth_only_sources_have_no_manual_button(self):
        page = self.client.get("/integrations").get_data(as_text=True)
        self.assertNotIn('data-source-pick="disk"', page)
        self.assertNotIn('data-source-pick="audience"', page)

    # ------------------------------------------------------------------ helpers

    def _secret(self, token_ref: str) -> dict:
        store = SecretStore(token_ref, self.key)
        return {name: store.get(name) for name in
                ("access_token", "token", "user_email", "shared_account_id")}

    def _row(self, connection_id: str) -> dict:
        row = db.query_one(
            "SELECT c.*, m.shared_account_id FROM connections c"
            " LEFT JOIN account_meta m ON m.connection_id=c.connection_id"
            " WHERE c.connection_id=?", (connection_id,))
        return dict(row)

    # -------------------------------------------------------------------- direct

    def test_direct_matches_previous_behaviour(self):
        connection_id = cabinet.add_connection(OWNER, "direct", "Директ", {
            "login": " client-login ", "token": "direct-token",
            "shared_account_id": "123456",
        })

        row = self._row(connection_id)
        self.assertEqual(row["account_ref"], "client-login")
        self.assertEqual(row["source"], "direct")
        self.assertEqual(row["shared_account_id"], "123456")
        self.assertTrue(row["token_ref"].startswith("cab-"))
        secret = self._secret(row["token_ref"])
        self.assertEqual(secret["token"], "direct-token")
        self.assertIsNone(secret["access_token"])

    def test_direct_without_credentials_has_no_secret(self):
        connection_id = cabinet.add_connection(OWNER, "direct", "Пустой", {})
        row = self._row(connection_id)
        self.assertEqual(row["account_ref"], "")
        self.assertEqual(row["token_ref"], "")
        self.assertEqual(row["shared_account_id"], "")

    # ------------------------------------------------------------------- metrica

    def test_metrica_matches_previous_behaviour(self):
        connection_id = cabinet.add_connection(OWNER, "metrica", "Метрика", {
            "counter_id": " 12345678 ", "token": "metrica-token",
        })

        row = self._row(connection_id)
        self.assertEqual(row["account_ref"], "12345678")
        self.assertEqual(row["shared_account_id"], "")
        self.assertEqual(self._secret(row["token_ref"])["token"], "metrica-token")

    def test_metrica_ignores_fields_not_in_manifest(self):
        connection_id = cabinet.add_connection(OWNER, "metrica", "Метрика", {
            "login": "not-a-counter", "counter_id": "777", "shared_account_id": "999",
        })

        row = self._row(connection_id)
        self.assertEqual(row["account_ref"], "777")
        self.assertEqual(row["shared_account_id"], "")

    # ------------------------------------------------------------------ wordstat

    def test_wordstat_creates_accountless_connection(self):
        connection_id = cabinet.add_connection(OWNER, "wordstat", "Wordstat", {
            "token": "ignored", "login": "ignored",
        })

        row = self._row(connection_id)
        self.assertEqual(row["account_ref"], "")
        self.assertEqual(row["token_ref"], "")
        self.assertEqual(row["shared_account_id"], "")

    # ------------------------------------------------------------------ callibri

    def test_callibri_keeps_access_token_and_user_email(self):
        connection_id = cabinet.add_connection(OWNER, "callibri", "Callibri", {
            "user_email": "demo@example.com",
            "token": "real-callibri-token",
            "site_id": "999001",
        })

        row = self._row(connection_id)
        self.assertEqual(row["account_ref"], "demo@example.com")
        self.assertEqual(row["site_id"], 999001)
        secret = self._secret(row["token_ref"])
        self.assertEqual(secret["access_token"], "real-callibri-token")
        self.assertEqual(secret["user_email"], "demo@example.com")
        self.assertIsNone(secret["token"])

    def test_site_id_only_for_verify_then_select_flow(self):
        connection_id = cabinet.add_connection(OWNER, "direct", "Директ", {
            "login": "login", "token": "t", "site_id": "42",
        })
        self.assertIsNone(self._row(connection_id)["site_id"])


class ConnectionFormRenderingTest(unittest.TestCase):
    """HTML формы собирается из манифеста, а не из жёстких блоков по коду."""

    @classmethod
    def setUpClass(cls):
        from auth import users

        cls.old = {k: os.environ.get(k) for k in (
            "MAIS_MCP_DB_PATH", "MAIS_MCP_TOKEN_ENCRYPTION_KEY",
            "MAIS_MCP_SKIP_LEGACY", "MAIS_MCP_ADMIN_OWNERS", "MAIS_MCP_OWNER")}
        os.environ["MAIS_MCP_DB_PATH"] = "/tmp/opencode/test-connection-forms.sqlite3"
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
        os.environ["MAIS_MCP_ADMIN_OWNERS"] = OWNER
        os.environ["MAIS_MCP_OWNER"] = OWNER
        for suffix in ("", "-wal", "-shm"):
            Path("/tmp/opencode/test-connection-forms.sqlite3" + suffix).unlink(missing_ok=True)
        users.upsert(OWNER, "analytics@yandex.ru", "Analytics")
        cls.app = create_app()
        cls.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        cls.client = cls.app.test_client()
        with cls.client.session_transaction() as sess:
            sess["owner"] = OWNER

    @classmethod
    def tearDownClass(cls):
        for suffix in ("", "-wal", "-shm"):
            Path("/tmp/opencode/test-connection-forms.sqlite3" + suffix).unlink(missing_ok=True)
        for key, value in cls.old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _body(self) -> str:
        response = self.client.get("/integrations")
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def _form(self, body: str, code: str) -> str:
        marker = f'data-source-form="{code}"'
        start = body.index(marker)
        end = body.index("</form>", start)
        return body[start:end]

    def test_every_manifest_field_is_rendered(self):
        from integrations import registry

        body = self._body()
        for code in ("direct", "metrica", "callibri"):
            form = self._form(body, code)
            for spec in registry.get(code).auth.fields:
                self.assertIn(f'name="{spec.key}"', form, f"{code}.{spec.key}")

    def test_no_field_outside_manifest(self):
        from integrations import registry

        allowed = {
            code: {spec.key for spec in registry.get(code).auth.fields}
            for code in ("direct", "metrica", "wordstat", "callibri")
        }
        body = self._body()
        for code in ("direct", "metrica", "callibri"):
            form = self._form(body, code)
            names = set()
            for chunk in form.split('name="')[1:]:
                names.add(chunk.split('"', 1)[0])
            # ``site_id`` — не поле манифеста, а выбор из шага verify.
            extra = {"source", "label", "csrf_token"}
            if registry.get(code).auth.connect_flow == "verify_then_select":
                extra.add("site_id")
            self.assertLessEqual(names, allowed[code] | extra,
                                 f"{code}: {sorted(names - allowed[code])}")
        wordstat = self._form(body, "wordstat")
        names = {chunk.split('"', 1)[0] for chunk in wordstat.split('name="')[1:]}
        self.assertEqual(names, {"source", "label", "csrf_token"})

    def test_secret_values_are_not_rendered(self):
        from integrations import registry

        secret_keys = {
            spec.key for code in ("direct", "metrica", "callibri")
            for spec in registry.get(code).auth.fields if spec.secret
        }
        self.assertEqual(secret_keys, {"token"})
        body = self._body()
        for code in ("direct", "metrica", "callibri"):
            form = self._form(body, code)
            for key in secret_keys:
                for chunk in form.split('name="')[1:]:
                    if chunk.startswith(f'{key}"'):
                        self.assertIn('type="password"', chunk.split(">", 1)[0])

    def test_callibri_verify_flow_only_for_verify_then_select(self):
        body = self._body()
        callibri = self._form(body, "callibri")
        self.assertIn("data-callibri-form", callibri)
        self.assertIn("data-callibri-verify", callibri)
        self.assertIn("data-callibri-sites", callibri)
        for code in ("direct", "metrica", "wordstat"):
            form = self._form(body, code)
            self.assertNotIn("data-callibri-verify", form, code)
            self.assertIn('data-api="/api/integrations"', form, code)

    def test_manifest_drives_flow_and_fields(self):
        from integrations import registry

        for code in ("direct", "metrica", "wordstat", "callibri"):
            auth = registry.get(code).auth
            manifest_path = registry.MANIFESTS_DIR / f"{code}.json"
            if not manifest_path.is_file():
                manifest_path = Path(__file__).resolve().parents[1] / "integrations" / "plugins" / code / "manifest.json"
            data = json.loads(manifest_path.read_text(encoding="utf-8"))["auth"]
            self.assertEqual(auth.kind, data["kind"])
            self.assertEqual(auth.connect_flow, data["connect_flow"])
            self.assertEqual([f.key for f in auth.fields],
                             [f["key"] for f in data["fields"]])


if __name__ == "__main__":
    unittest.main()
