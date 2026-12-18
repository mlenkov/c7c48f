"""Изоляция OAuth: подключение привязывается к владельцу сессии.

Callback не должен создавать (или переподключать) источник на чужой
Яндекс-аккаунт: согласие сверяется с реальным логином из сессии, а при его
отсутствии — с owner. Дополнительно фиксируется граница ``STORE.resolve``:
connection_id чужого владельца запрещён и в веб-слое, и в MCP-обработчике.
"""

from __future__ import annotations

import os
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from auth import oauth_apps, yandex_provider
from auth.secrets import generate_key
from auth.store import STORE
from mais_mcp import protocol
from mais_mcp.errors import ToolError
from storage import cabinet, db
from tests.db_isolation import TemporaryDatabaseTest
from webapp import create_app

OWNER = "demo-owner"
OTHER_OWNER = "other.owner"
_YANDEX_ENV = tuple(
    f"YANDEX_{source.upper()}_{suffix}"
    for source in ("direct", "metrica", "disk", "audience")
    for suffix in ("CLIENT_ID", "CLIENT_SECRET")
)


class OAuthIsolationTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self._old = {k: os.environ.get(k) for k in (
            "MAIS_MCP_TOKEN_ENCRYPTION_KEY", "MAIS_MCP_SECRET_KEY",
            "MAIS_MCP_OWNER", "MAIS_MCP_ADMIN_OWNERS", "MAIS_MCP_SKIP_LEGACY",
            "MAIS_MCP_PROVIDER_BACKEND", "YANDEX_PROVIDER_CLIENT_ID",
            "YANDEX_PROVIDER_CLIENT_SECRET", "YANDEX_PROVIDER_REDIRECT_URI",
            *_YANDEX_ENV)}
        root = Path(self._temp_db_dir.name)
        (root / ".secrets").mkdir(mode=0o700, exist_ok=True)
        self._old_root = cabinet.ROOT
        cabinet.ROOT = root
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        os.environ["MAIS_MCP_SECRET_KEY"] = "test-key"
        os.environ["MAIS_MCP_OWNER"] = OWNER
        os.environ["MAIS_MCP_ADMIN_OWNERS"] = OWNER
        os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
        os.environ["MAIS_MCP_PROVIDER_BACKEND"] = "fixture"
        for key in _YANDEX_ENV:
            os.environ.pop(key, None)
        os.environ["YANDEX_PROVIDER_CLIENT_ID"] = "test-client"
        os.environ["YANDEX_PROVIDER_CLIENT_SECRET"] = "test-secret"
        os.environ["YANDEX_PROVIDER_REDIRECT_URI"] = \
            "https://example.test/oauth/yandex-provider/callback"
        self.app = create_app()
        self.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess["owner"] = OWNER

    def tearDown(self):
        cabinet.ROOT = self._old_root
        super().tearDown()
        for key, value in self._old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _callback(self, state: str, login: str):
        with patch.object(yandex_provider, "exchange",
                          return_value={"access_token": "access-token",
                                        "refresh_token": "refresh-token",
                                        "expires_in": 3600}), \
             patch.object(yandex_provider, "login_for", return_value=login):
            return self.client.get(
                f"/oauth/yandex-provider/callback?code=abc&state={state}")

    @staticmethod
    def _direct(owner: str = OWNER) -> list[dict]:
        return [c for c in cabinet.connections(owner) if c["source"] == "direct"]

    def test_callback_rejects_foreign_yandex_account(self):
        state = cabinet.create_oauth_state(OWNER, "direct", None)
        response = self._callback(state, "someone-else")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self._direct(), [])

    def test_callback_unknown_login_is_502(self):
        state = cabinet.create_oauth_state(OWNER, "direct", None)
        response = self._callback(state, "unknown")
        self.assertEqual(response.status_code, 502)
        self.assertEqual(self._direct(), [])

    def test_callback_login_for_typed_error_is_502(self):
        state = cabinet.create_oauth_state(OWNER, "direct", None)
        with patch.object(yandex_provider, "exchange",
                          return_value={"access_token": "access-token",
                                        "refresh_token": "refresh-token",
                                        "expires_in": 3600}), \
             patch.object(yandex_provider, "login_for",
                          side_effect=yandex_provider.ProviderOAuthError("bad /info")):
            response = self.client.get(
                f"/oauth/yandex-provider/callback?code=abc&state={state}")
        self.assertEqual(response.status_code, 502)
        self.assertEqual(self._direct(), [])

    def test_callback_matching_login_creates_connection(self):
        state = cabinet.create_oauth_state(OWNER, "direct", None)
        response = self._callback(state, OWNER)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["Location"], "/integrations?connected=direct")
        connections = self._direct()
        self.assertEqual(len(connections), 1)
        self.assertEqual(connections[0]["account_ref"], OWNER)

    def test_callback_normalizes_uppercase_consent_login(self):
        with self.client.session_transaction() as sess:
            sess["yandex_login"] = OWNER
        response = self._callback(
            cabinet.create_oauth_state(OWNER, "direct", None), OWNER.upper())
        self.assertEqual(response.status_code, 303)
        connections = self._direct()
        self.assertEqual(len(connections), 1)
        self.assertEqual(connections[0]["account_ref"], OWNER)
        self.assertIn(f"({OWNER})", connections[0]["label"])
        self.assertNotIn(OWNER.upper(), connections[0]["label"])

    def test_callback_normalizes_padded_consent_login(self):
        with self.client.session_transaction() as sess:
            sess["yandex_login"] = OWNER
        response = self._callback(
            cabinet.create_oauth_state(OWNER, "direct", None), f"  {OWNER}  ")
        self.assertEqual(response.status_code, 303)
        connections = self._direct()
        self.assertEqual(len(connections), 1)
        self.assertEqual(connections[0]["account_ref"], OWNER)
        self.assertIn(f"({OWNER})", connections[0]["label"])

    def test_non_login_consent_is_rejected_and_audited(self):
        state = cabinet.create_oauth_state(OWNER, "direct", None)
        response = self._callback(state, "user@example.com")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self._direct(), [])
        row = db.query_one(
            "SELECT * FROM audit_events WHERE event='oauth_reject'"
            " ORDER BY id DESC LIMIT 1")
        self.assertIsNotNone(row)
        self.assertTrue(row["outcome"].endswith(":owner_mismatch"))
        record = " ".join(str(value) for value in dict(row).values())
        for sensitive in ("user@example.com", "abc", "access-token"):
            self.assertNotIn(sensitive, record)

    def test_callback_uses_session_yandex_login_over_owner(self):
        with self.client.session_transaction() as sess:
            sess["yandex_login"] = "mllenkov"

        foreign = self._callback(cabinet.create_oauth_state(OWNER, "direct", None), OWNER)
        self.assertEqual(foreign.status_code, 403)
        self.assertEqual(self._direct(), [])

        own = self._callback(cabinet.create_oauth_state(OWNER, "direct", None), "mllenkov")
        self.assertEqual(own.status_code, 303)
        self.assertEqual(len(self._direct()), 1)

    def test_rejected_callback_still_consumes_state(self):
        # State расходуется до обмена кода: повтор не должен стать обходом.
        state = cabinet.create_oauth_state(OWNER, "direct", None)
        self.assertEqual(self._callback(state, "someone-else").status_code, 403)
        replay = self._callback(state, OWNER)
        self.assertEqual(replay.status_code, 400)
        self.assertEqual(self._direct(), [])

    def test_reconnect_foreign_login_keeps_existing_tokens(self):
        cid = cabinet.add_oauth_connection(
            OWNER, "direct", OWNER, "old-access", "old-refresh",
            "2030-01-01T00:00:00Z")
        state = cabinet.create_oauth_state(OWNER, "direct", cid)
        response = self._callback(state, "someone-else")
        self.assertEqual(response.status_code, 403)
        tokens = cabinet.oauth_tokens(cid)
        self.assertEqual(tokens["access_token"], "old-access")
        self.assertEqual(tokens["refresh_token"], "old-refresh")

    def test_reconnect_unknown_login_keeps_existing_tokens(self):
        cid = cabinet.add_oauth_connection(
            OWNER, "direct", OWNER, "old-access", "old-refresh",
            "2030-01-01T00:00:00Z")
        state = cabinet.create_oauth_state(OWNER, "direct", cid)
        response = self._callback(state, "unknown")
        self.assertEqual(response.status_code, 502)
        tokens = cabinet.oauth_tokens(cid)
        self.assertEqual(tokens["access_token"], "old-access")
        self.assertEqual(tokens["refresh_token"], "old-refresh")

    def test_other_owner_connection_is_forbidden(self):
        cid = cabinet.add_oauth_connection(
            OTHER_OWNER, "direct", OTHER_OWNER, "a", "r", "2030-01-01T00:00:00Z")
        with self.assertRaises(ToolError) as caught:
            STORE.resolve(cid, OWNER, "direct")
        self.assertEqual(caught.exception.code, "forbidden")

    def test_list_integrations_excludes_another_owner_connection(self):
        own = cabinet.add_oauth_connection(
            OWNER, "direct", OWNER, "a", "r", "2030-01-01T00:00:00Z")
        foreign = cabinet.add_oauth_connection(
            OTHER_OWNER, "direct", OTHER_OWNER, "b", "r", "2030-01-01T00:00:00Z")
        out = self._call("list_integrations", {})
        ids = [
            connection["connection_id"]
            for integration in out["integrations"]
            for connection in integration["connections"]
        ]
        self.assertIn(own, ids)
        self.assertNotIn(foreign, ids)

    def test_owner_connection_resolves(self):
        cid = cabinet.add_oauth_connection(
            OWNER, "direct", OWNER, "a", "r", "2030-01-01T00:00:00Z")
        row = STORE.resolve(cid, OWNER, "direct")
        self.assertEqual(row["connection_id"], cid)
        self.assertEqual(row["owner"], OWNER)

    @staticmethod
    def _call(name: str, arguments: dict) -> dict:
        response = protocol.dispatch(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        return response["result"]["structuredContent"]

    def test_foreign_connection_is_forbidden_in_mcp_handler(self):
        foreign = str(uuid.uuid4())
        db.execute(
            "INSERT INTO connections(connection_id,source,owner,label,account_ref,site_id,"
            "token_ref,full_access) VALUES(?,?,?,?,?,?,?,0)",
            (foreign, "direct", OTHER_OWNER, "Foreign", "login", None, "token-foreign"),
        )
        self._call("get_action_knowledge", {"action_id": "direct.campaigns.list"})
        with patch("mais_mcp.handlers.call_provider") as provider:
            out = self._call(
                "execute_action",
                {"action_id": "direct.campaigns.list", "connection_id": foreign,
                 "mode": "read", "input": {"FieldNames": ["Id", "Name"]}},
            )
        provider.assert_not_called()
        self.assertEqual(out["error"]["code"], "forbidden")
        self.assertIn("current owner", out["error"]["message"])


if __name__ == "__main__":
    unittest.main()
