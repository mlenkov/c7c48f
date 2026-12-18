"""Сквозной функциональный e2e: веб-кабинет, MCP и изоляция владельцев.

Сценарий целиком проходит через публичные границы:

* вход пользователя по API-токену (``POST /login/token``);
* добавление/удаление интеграций через веб-сессию (``/api/integrations``);
* работа MCP в отдельном HTTP-клиенте с ``Authorization: Bearer``;
* изоляция подключений другого владельца;
* выпуск и отзыв API-токенов;
* OAuth-подключение провайдера с замоканным обменом кода;
* админские страницы и проверки доступа;
* локальная квота запросов.

Все данные — во временном каталоге (SQLite + ``.secrets``). Реальная сеть
запрещена: ``urllib.request.urlopen`` в тестах падает, если его не замокали.
"""

from __future__ import annotations

import os
import tempfile
import unittest
import urllib.parse
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

from auth import api_tokens, oauth_apps
from auth import users as user_store
from auth import yandex_provider
from auth.secrets import SecretStore, generate_key
from mais_mcp import protocol
from mais_mcp.ratelimit import LIMITER
from storage import cabinet, db
from webapp import create_app
from webapp.config import Config
from webapp.views import mcp as mcp_view

USER = "e2e-user"
OTHER = "e2e-other"
ADMIN = "e2e-admin"
DIRECT_ACTION = "direct.campaigns.list"
WORDSTAT_ACTION = "wordstat.regions.tree.get"

DIRECT_TOKEN = "e2e-direct-plaintext-token"
METRICA_TOKEN = "e2e-metrica-plaintext-token"
CALLIBRI_TOKEN = "e2e-callibri-plaintext-token"

_ENV_KEYS = (
    "MAIS_MCP_DB_PATH",
    "MAIS_MCP_TOKEN_ENCRYPTION_KEY",
    "MAIS_MCP_SECRET_KEY",
    "MAIS_MCP_SKIP_LEGACY",
    "MAIS_MCP_PROVIDER_BACKEND",
    "MAIS_MCP_LIVE_SOURCES",
    "MAIS_MCP_ADMIN_OWNERS",
    "MAIS_MCP_OWNER",
    "MAIS_MCP_BILLING_ENABLED",
    "MAIS_MCP_WRITE_ENABLED",
    "MAIS_MCP_DAILY_REQUESTS",
    "MAIS_MCP_WEEKLY_REQUESTS",
    "MAIS_MCP_MONTHLY_REQUESTS",
    "MAIS_MCP_DAILY_UNITS_WORDSTAT",
    "MAIS_MCP_DAILY_COST_RUB",
    "MAIS_MCP_TELEMETRY_ASYNC",
    "MAIS_MCP_API_TOKEN",
    "MAIS_MCP_PUBLIC_BASE",
    "YANDEX_PROVIDER_CLIENT_ID",
    "YANDEX_PROVIDER_CLIENT_SECRET",
    "YANDEX_PROVIDER_REDIRECT_URI",
    "YANDEX_FOLDER_ID",
    "YANDEX_DIRECT_CLIENT_ID",
    "YANDEX_DIRECT_CLIENT_SECRET",
    "YANDEX_METRICA_CLIENT_ID",
    "YANDEX_METRICA_CLIENT_SECRET",
    "YANDEX_DISK_CLIENT_ID",
    "YANDEX_DISK_CLIENT_SECRET",
    "YANDEX_AUDIENCE_CLIENT_ID",
    "YANDEX_AUDIENCE_CLIENT_SECRET",
)

_CLEAN_TABLES = (
    "account_meta",
    "connections",
    "agent_tokens",
    "api_tokens",
    "users",
    "oauth_states",
    "oauth_apps",
    "knowledge_grants",
    "pending_callibri",
    "usage_events",
    "usage_rollups",
    "audit_events",
    "projects",
    "admins",
    "user_settings",
    "feedback",
    "notifications",
    "subscriptions",
    "billing_accounts",
    "payments",
    "billing_meta",
)


class _E2EConfig(Config):
    """Тестовая конфигурация: не читает реальный секрет Flask и CSRF."""

    TESTING = True
    WTF_CSRF_ENABLED = False
    SECRET_KEY = "e2e-functional-secret-key"
    SESSION_COOKIE_SECURE = False


class E2EFunctionalTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._old_env = {key: os.environ.get(key) for key in _ENV_KEYS}
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="mais-mcp-e2e-")
        cls.root = Path(cls._tmpdir.name)
        (cls.root / ".secrets").mkdir(mode=0o700, exist_ok=True)
        cls._old_root = cabinet.ROOT
        cabinet.ROOT = cls.root
        cls.db_path = str(cls.root / "e2e.sqlite3")
        cls.key = generate_key()

        for key in _ENV_KEYS:
            if key.startswith("YANDEX_"):
                os.environ.pop(key, None)
        os.environ.update({
            "MAIS_MCP_DB_PATH": cls.db_path,
            "MAIS_MCP_TOKEN_ENCRYPTION_KEY": cls.key,
            "MAIS_MCP_SECRET_KEY": "e2e-functional-secret-key",
            "MAIS_MCP_SKIP_LEGACY": "1",
            "MAIS_MCP_PROVIDER_BACKEND": "fixture",
            "MAIS_MCP_LIVE_SOURCES": "",
            "MAIS_MCP_ADMIN_OWNERS": ADMIN,
            "MAIS_MCP_OWNER": USER,
            "MAIS_MCP_BILLING_ENABLED": "false",
            "MAIS_MCP_WRITE_ENABLED": "false",
            "MAIS_MCP_DAILY_REQUESTS": "1000",
            "MAIS_MCP_WEEKLY_REQUESTS": "5000",
            "MAIS_MCP_MONTHLY_REQUESTS": "15000",
            "MAIS_MCP_DAILY_UNITS_WORDSTAT": "20",
            "MAIS_MCP_DAILY_COST_RUB": "0",
            "MAIS_MCP_TELEMETRY_ASYNC": "0",
            "MAIS_MCP_API_TOKEN": "",
            "MAIS_MCP_PUBLIC_BASE": "",
            "YANDEX_PROVIDER_REDIRECT_URI":
                "https://example.test/oauth/yandex-provider/callback",
        })
        cls.app = create_app(_E2EConfig)
        cls.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)

    @classmethod
    def tearDownClass(cls):
        cabinet.ROOT = cls._old_root
        cls._tmpdir.cleanup()
        for key, value in cls._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def setUp(self):
        LIMITER.reset()
        api_tokens.reset_last_used_cache()
        for path in (self.root / ".secrets").glob("*.enc"):
            path.unlink(missing_ok=True)
        for table in _CLEAN_TABLES:
            db.execute(f"DELETE FROM {table}")
        user_store.upsert(USER)
        user_store.upsert(OTHER)
        user_store.upsert(ADMIN)
        self.token = api_tokens.create(USER, "e2e-web")
        self.web = self._session(USER)
        self.other_web = self._session(OTHER)
        self.guest = self.app.test_client()
        self._network = patch(
            "urllib.request.urlopen",
            side_effect=AssertionError("network is disabled in e2e tests"),
        )
        self._network.start()

    def tearDown(self):
        self._network.stop()

    # ------------------------------------------------------------------ helpers

    def _session(self, owner: str):
        client = self.app.test_client()
        with client.session_transaction() as sess:
            sess["owner"] = owner
            sess.permanent = True
        return client

    def _login_by_token(self, token: str):
        client = self.app.test_client()
        response = client.post("/login/token", data={"token": token})
        return client, response

    def _add(self, client, **payload) -> str:
        response = client.post("/api/integrations", json=payload)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        return response.get_json()["id"]

    def _add_direct(self, client, label: str = "Direct e2e", login: str = "e2e-direct"):
        return self._add(
            client,
            source="direct",
            label=label,
            login=login,
            token=DIRECT_TOKEN,
            shared_account_id="987654",
        )

    def _connection_row(self, connection_id: str) -> dict | None:
        row = db.query_one(
            "SELECT * FROM connections WHERE connection_id=?", (connection_id,)
        )
        return dict(row) if row else None

    def _secret_path(self, token_ref: str) -> Path:
        return self.root / ".secrets" / f"{token_ref}.enc"

    def _assert_no_secret(self, text, secret: str, where: str) -> None:
        """Проверить отсутствие значения, не печатая само значение при ошибке."""
        raw = secret.encode("utf-8") if isinstance(text, (bytes, bytearray)) else secret
        if raw in text:
            self.fail(f"secret value leaked into {where}")

    def _db_blob(self) -> bytes:
        blob = b""
        for suffix in ("", "-wal", "-shm"):
            path = Path(f"{self.db_path}{suffix}")
            if path.exists():
                blob += path.read_bytes()
        return blob

    def _mcp_result(self, tool: str, arguments: dict | None = None, *,
                    token: str | None = None, client=None, request_id: int = 1) -> dict:
        client = client or self.app.test_client()
        response = client.post(
            "/mcp",
            headers={
                "Authorization": f"Bearer {token or self.token}",
                "Accept": "application/json",
            },
            json={
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "tools/call",
                "params": {"name": tool, "arguments": arguments or {}},
            },
        )
        self.assertEqual(response.status_code, 200, "MCP transport rejected the call")
        payload = response.get_json()
        self.assertIn("result", payload, payload.get("error"))
        return payload["result"]

    def _tool(self, tool: str, arguments: dict | None = None, *,
              token: str | None = None) -> dict:
        return self._mcp_result(tool, arguments, token=token)["structuredContent"]

    def _knowledge(self, action_id: str, *, token: str | None = None) -> dict:
        card = self._tool("get_action_knowledge", {"action_id": action_id}, token=token)
        self.assertEqual(card["action_id"], action_id)
        self.assertIsInstance(card["input_schema"], dict)
        return card

    def _execute(self, action_id: str, connection_id, input_data: dict, *,
                 token: str | None = None) -> dict:
        return self._tool(
            "execute_action",
            {
                "action_id": action_id,
                "mode": "read",
                "connection_id": connection_id,
                "input": input_data,
            },
            token=token,
        )

    def _list_connections(self, *, token: str | None = None) -> tuple[dict, set[str]]:
        listed = self._tool("list_integrations", {}, token=token)
        ids = {
            connection["connection_id"]
            for integration in listed["integrations"]
            for connection in integration["connections"]
        }
        return listed, ids

    @staticmethod
    def _error_code(result: dict) -> str | None:
        return (result.get("error") or {}).get("code")

    # --------------------------------------------------------------- 1. login

    def test_user_logs_in_with_api_token_and_gets_web_session(self):
        client, response = self._login_by_token(self.token)

        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["Location"], "/integrations")
        self.assertEqual(client.get("/integrations").status_code, 200)
        api = client.get("/api/integrations")
        self.assertEqual(api.status_code, 200)
        self.assertEqual(api.get_json()["integrations"], [])
        # Чужой токен не должен открыть сессию USER.
        bad_client, bad = self._login_by_token("not-a-real-token")
        self.assertEqual(bad.status_code, 401)
        self.assertEqual(bad_client.get("/integrations").status_code, 302)

    # ------------------------------------------------ 2. web adds integrations

    def test_web_session_adds_four_sources_and_encrypts_secrets(self):
        direct_id = self._add_direct(self.web)
        metrica_id = self._add(
            self.web,
            source="metrica",
            label="Metrica e2e",
            counter_id="12345678",
            token=METRICA_TOKEN,
        )
        callibri_id = self._add(
            self.web,
            source="callibri",
            label="Callibri e2e",
            user_email="e2e-callibri@example.com",
            token=CALLIBRI_TOKEN,
            site_id="100001",
        )
        wordstat_id = self._add(
            self.web, source="wordstat", label="Wordstat e2e"
        )

        rows = {
            row["connection_id"]: dict(row)
            for row in db.query("SELECT * FROM connections WHERE owner=?", (USER,))
        }
        self.assertEqual(set(rows), {direct_id, metrica_id, callibri_id, wordstat_id})
        self.assertEqual(rows[direct_id]["source"], "direct")
        self.assertEqual(rows[direct_id]["account_ref"], "e2e-direct")
        self.assertEqual(rows[metrica_id]["account_ref"], "12345678")
        self.assertEqual(rows[callibri_id]["account_ref"], "e2e-callibri@example.com")
        self.assertEqual(rows[callibri_id]["site_id"], 100001)
        self.assertEqual(rows[wordstat_id]["token_ref"], "")
        secret_rows = db.query("SELECT ref, payload_enc FROM secrets WHERE ref IN (?,?,?)",
                                (rows[direct_id]["token_ref"], rows[metrica_id]["token_ref"], rows[callibri_id]["token_ref"]))
        self.assertEqual(len(secret_rows), 3)
        self.assertTrue(rows[direct_id]["token_ref"].startswith("cab-"))
        self.assertTrue(rows[metrica_id]["token_ref"].startswith("cab-"))
        self.assertTrue(rows[callibri_id]["token_ref"].startswith("cab-"))

        shared = db.query_one(
            "SELECT shared_account_id FROM account_meta WHERE connection_id=?",
            (direct_id,),
        )
        self.assertEqual(shared["shared_account_id"], "987654")

        for connection_id, key_name, plaintext in (
            (direct_id, "token", DIRECT_TOKEN),
            (metrica_id, "token", METRICA_TOKEN),
            (callibri_id, "access_token", CALLIBRI_TOKEN),
        ):
            ref = rows[connection_id]["token_ref"]
            row_secret = db.query_one("SELECT payload_enc FROM secrets WHERE ref=?", (ref,))
            self.assertIsNotNone(row_secret, f"encrypted secret missing for {key_name}")
            text = row_secret["payload_enc"]
            self._assert_no_secret(text, plaintext, f"secret record for {key_name}")
            store = SecretStore(ref, self.key)
            self.assertTrue(
                store.get(key_name) == plaintext,
                f"secret round-trip failed for {key_name}",
            )

        callibri_secret = SecretStore(rows[callibri_id]["token_ref"], self.key)
        self.assertTrue(
            callibri_secret.get("user_email") == "e2e-callibri@example.com",
            "Callibri identity field was not stored",
        )

        blob = self._db_blob()
        for plaintext in (DIRECT_TOKEN, METRICA_TOKEN, CALLIBRI_TOKEN):
            self._assert_no_secret(blob, plaintext, "SQLite database")
        for row in rows.values():
            self._assert_no_secret(
                " ".join(str(value) for value in row.values()),
                DIRECT_TOKEN,
                "connections row",
            )

    # ------------------------------------------------- 3. MCP separate client

    def test_mcp_lists_only_owner_connections_and_reads_direct(self):
        direct_id = self._add_direct(self.web)
        metrica_id = self._add(
            self.web,
            source="metrica",
            label="Metrica e2e",
            counter_id="12345678",
            token=METRICA_TOKEN,
        )
        callibri_id = self._add(
            self.web,
            source="callibri",
            label="Callibri e2e",
            user_email="e2e-callibri@example.com",
            token=CALLIBRI_TOKEN,
            site_id="100001",
        )
        self._add(self.web, source="wordstat", label="Wordstat e2e")
        other_id = self._add_direct(self.other_web, "Other direct", "e2e-other-login")

        listed, ids = self._list_connections()
        self.assertEqual(ids, {direct_id, metrica_id, callibri_id})
        self.assertNotIn(other_id, ids)
        wordstat = next(
            item for item in listed["integrations"]
            if item["integration_id"] == "wordstat"
        )
        self.assertIsNone(wordstat["connection_id"])
        self.assertEqual(wordstat["connections"], [])
        self.assertFalse(wordstat["requires_connection"])
        self.assertIn("evidence", listed)

        search = self._tool("search_actions", {"query": "campaigns"})
        self.assertIn(
            DIRECT_ACTION, {action["action_id"] for action in search["actions"]}
        )

        card = self._knowledge(DIRECT_ACTION)
        self.assertEqual(card["integration_id"], "direct")
        self.assertEqual(card["input_schema"].get("type"), "object")
        self.assertIn("required", card["input_schema"])

        result = self._execute(
            DIRECT_ACTION,
            direct_id,
            {"FieldNames": ["Id", "Name"], "Page": {"Limit": 1}},
        )
        self.assertIsNone(self._error_code(result), result.get("error"))
        self.assertEqual(result["action_id"], DIRECT_ACTION)
        self.assertEqual(result["mode"], "read")
        self.assertIsInstance(result["result"].get("items"), list)
        evidence = result["evidence"]
        for key in (
            "source",
            "retrieved_at",
            "authority",
            "confidence",
            "limitations",
            "locator",
        ):
            self.assertIn(key, evidence)
        self.assertEqual(evidence["authority"], "local-fixture")

        # Wordstat работает без аккаунта: connection_id=null.
        self._knowledge(WORDSTAT_ACTION)
        accountless = self._execute(WORDSTAT_ACTION, None, {})
        self.assertIsNone(self._error_code(accountless), accountless.get("error"))
        self.assertIn("result", accountless)
        self.assertIn("evidence", accountless)

    # ------------------------------------------------------ 4. owner isolation

    def test_foreign_connection_id_is_forbidden_and_provider_not_called(self):
        own_id = self._add_direct(self.web, "Own direct", "e2e-own")
        other_id = self._add_direct(self.other_web, "Other direct", "e2e-foreign")

        _, ids = self._list_connections()
        self.assertIn(own_id, ids)
        self.assertNotIn(other_id, ids)
        self._knowledge(DIRECT_ACTION)

        provider = MagicMock(side_effect=AssertionError("provider must not be called"))
        with patch.dict("mais_mcp.handlers.METHODS", {"campaigns_list": provider}):
            result = self._execute(DIRECT_ACTION, other_id, {"FieldNames": ["Id"]})

        self.assertEqual(self._error_code(result), "forbidden")
        self.assertEqual(result["error"]["details"]["requestState"], "not_sent")
        provider.assert_not_called()
        row = self._connection_row(other_id)
        self.assertEqual(row["owner"], OTHER)

    # ------------------------------------- 4b. owner from Bearer, not from env

    def test_mcp_owner_comes_from_bearer_token_not_env(self):
        user_id = self._add_direct(self.web, "User direct", "e2e-user-login")
        other_id = self._add_direct(self.other_web, "Other direct", "e2e-other-login")
        user_token = cabinet.create_token(USER, "e2e-user-agent")["token"]
        other_token = cabinet.create_token(OTHER, "e2e-other-agent")["token"]

        # env-владелец намеренно не совпадает ни с одним из токенов: если
        # контекст MCP возьмёт owner из окружения, оба списка станут пустыми.
        with patch.dict(os.environ, {"MAIS_MCP_OWNER": "e2e-env-owner"}):
            with self.app.test_request_context(
                "/mcp", headers={"Authorization": f"Bearer {user_token}"}
            ):
                self.assertEqual(mcp_view._owner(), USER)
            with self.app.test_request_context(
                "/mcp", headers={"Authorization": f"Bearer {other_token}"}
            ):
                self.assertEqual(mcp_view._owner(), OTHER)

                _, user_ids = self._list_connections(token=user_token)
                _, other_ids = self._list_connections(token=other_token)

                self.assertEqual(user_ids, {user_id})
                self.assertEqual(other_ids, {other_id})
                self.assertNotIn(other_id, user_ids)
                self.assertNotIn(user_id, other_ids)

                self._knowledge(DIRECT_ACTION, token=other_token)
                provider = MagicMock(
                    side_effect=AssertionError("provider must not be called")
                )
                with patch.dict("mais_mcp.handlers.METHODS",
                                {"campaigns_list": provider}):
                    forbidden = self._execute(
                        DIRECT_ACTION,
                        user_id,
                        {"FieldNames": ["Id"]},
                        token=other_token,
                    )

        self.assertEqual(self._error_code(forbidden), "forbidden")
        provider.assert_not_called()

    # ------------------------------------------------------------- 5. deletion

    def test_delete_connection_removes_row_secret_and_listing(self):
        connection_id = self._add_direct(self.web)
        row = self._connection_row(connection_id)
        ref = row["token_ref"]
        self.assertIsNotNone(db.query_one("SELECT 1 FROM secrets WHERE ref=?", (ref,)))
        _, before = self._list_connections()
        self.assertIn(connection_id, before)

        response = self.web.delete(f"/api/integrations/{connection_id}")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(self._connection_row(connection_id))
        self.assertIsNone(db.query_one("SELECT 1 FROM secrets WHERE ref=?", (ref,)))
        _, after = self._list_connections()
        self.assertNotIn(connection_id, after)

        repeated = self.web.delete(f"/api/integrations/{connection_id}")
        self.assertEqual(repeated.status_code, 400)
        self._assert_no_secret(
            repeated.get_data(as_text=True), DIRECT_TOKEN, "delete error response"
        )

    # --------------------------------------------------------------- 6. tokens

    def test_second_token_is_created_and_revoked(self):
        created = self.web.post("/api/tokens", json={"name": "agent-two"})
        self.assertEqual(created.status_code, 200)
        payload = created.get_json()
        second = payload["token"]
        self.assertTrue(second.startswith("mais-mcp-"))

        alive = self.app.test_client().post(
            "/mcp",
            headers={"Authorization": f"Bearer {second}", "Accept": "application/json"},
            json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
        )
        self.assertEqual(alive.status_code, 200)
        self.assertEqual(alive.get_json()["result"], {})

        revoked = self.web.delete(f"/api/tokens/{payload['token_id']}")
        self.assertEqual(revoked.status_code, 200)
        dead = self.app.test_client().post(
            "/mcp",
            headers={"Authorization": f"Bearer {second}", "Accept": "application/json"},
            json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
        )
        self.assertEqual(dead.status_code, 401)
        listed = self.web.get("/api/tokens").get_json()["tokens"]
        self.assertNotIn(payload["token_id"], {row["token_id"] for row in listed})
        # Первый токен веб-сессии не затронут отзывом второго.
        self.assertIsNotNone(api_tokens.verify(self.token))

    # ----------------------------------------------------------- 7. OAuth add

    def test_oauth_start_and_callback_create_connection_for_owner(self):
        oauth_apps.save(
            "metrica",
            client_id="e2e-metrica-app",
            secret="e2e-metrica-app-secret",
            scopes=["metrika:read", "login:info"],
            enabled=True,
            updated_by=ADMIN,
        )

        start = self.web.get("/oauth/yandex-provider/start?source=metrica")
        self.assertEqual(start.status_code, 302)
        location = urllib.parse.urlparse(start.headers["Location"])
        self.assertEqual(location.scheme, "https")
        self.assertEqual(location.netloc, "oauth.yandex.ru")
        state = urllib.parse.parse_qs(location.query)["state"][0]

        oauth_data = {
            "access_token": "e2e-oauth-access-token",
            "refresh_token": "e2e-oauth-refresh-token",
            "expires_in": 3600,
        }
        with patch.object(yandex_provider, "exchange", return_value=dict(oauth_data)) as exchange, \
                patch.object(yandex_provider, "login_for", return_value=USER) as login_for:
            callback = self.web.get(
                f"/oauth/yandex-provider/callback?code=e2e-code&state={state}"
            )
        exchange.assert_called_once_with("e2e-code", "metrica")
        login_for.assert_called_once_with(oauth_data["access_token"])
        self.assertEqual(callback.status_code, 303)
        self.assertEqual(callback.headers["Location"], "/integrations?connected=metrica")

        rows = [dict(row) for row in db.query(
            "SELECT * FROM connections WHERE owner=? AND source='metrica'", (USER,)
        )]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["auth_type"], "oauth")
        self.assertEqual(row["account_ref"], USER)
        self.assertIn(USER, row["label"])
        secret_row = db.query_one("SELECT payload_enc FROM secrets WHERE ref=?", (row["token_ref"],))
        self.assertIsNotNone(secret_row)
        self._assert_no_secret(
            secret_row["payload_enc"], oauth_data["access_token"], "OAuth secret record"
        )
        self.assertTrue(
            cabinet.oauth_tokens(row["connection_id"])["access_token"]
            == oauth_data["access_token"],
            "OAuth access token was not persisted",
        )
        self._assert_no_secret(
            self._db_blob(), oauth_data["access_token"], "SQLite database"
        )
        self._assert_no_secret(
            self._db_blob(), "e2e-metrica-app-secret", "SQLite database"
        )

        # Чужой Яндекс-логин не создаёт подключение даже при валидном state.
        foreign_start = self._session(USER).get(
            "/oauth/yandex-provider/start?source=metrica"
        )
        foreign_state = urllib.parse.parse_qs(
            urllib.parse.urlparse(foreign_start.headers["Location"]).query
        )["state"][0]
        count_before = db.query_one(
            "SELECT COUNT(*) AS n FROM connections WHERE owner=?", (USER,)
        )["n"]
        with patch.object(yandex_provider, "exchange", return_value=dict(oauth_data)), \
                patch.object(yandex_provider, "login_for", return_value="foreign-account"):
            foreign = self._session(USER).get(
                f"/oauth/yandex-provider/callback?code=e2e-code&state={foreign_state}"
            )
        self.assertEqual(foreign.status_code, 403)
        count_after = db.query_one(
            "SELECT COUNT(*) AS n FROM connections WHERE owner=?", (USER,)
        )["n"]
        self.assertEqual(count_after, count_before)
        self.assertIsNone(db.query_one(
            "SELECT connection_id FROM connections WHERE owner=? AND account_ref=?",
            (USER, "foreign-account"),
        ))

    # --------------------------------------------------------------- 8. admin

    def test_admin_sees_user_pages_without_tokens_or_connection_ids(self):
        connection_id = self._add_direct(self.web)
        token_ref = self._connection_row(connection_id)["token_ref"]
        admin = self._session(ADMIN)

        users_page = admin.get("/admin/users")
        self.assertEqual(users_page.status_code, 200)
        users_body = users_page.get_data(as_text=True)
        self.assertIn(USER, users_body)
        self._assert_no_secret(users_body, self.token, "admin users page")

        detail = admin.get(f"/admin/users/{USER}")
        self.assertEqual(detail.status_code, 200)
        body = detail.get_data(as_text=True)
        self.assertIn(USER, body)
        self.assertNotIn(connection_id, body)
        self.assertNotIn(token_ref, body)
        self._assert_no_secret(body, self.token, "admin user detail")
        self._assert_no_secret(body, DIRECT_TOKEN, "admin user detail")

        self.assertEqual(self.web.get("/admin/users").status_code, 403)
        self.assertEqual(self.web.get(f"/admin/users/{USER}").status_code, 403)

    # -------------------------------------------------------- 9. CSRF/access

    def test_anonymous_access_is_rejected(self):
        mcp = self.guest.post(
            "/mcp",
            headers={"Accept": "application/json"},
            json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
        )
        self.assertEqual(mcp.status_code, 401)
        self.assertEqual(mcp.headers.get("WWW-Authenticate"), "Bearer")
        self.assertEqual(self.guest.get("/billing").status_code, 302)
        self.assertTrue(
            self.guest.get("/billing").headers["Location"].startswith("/login?next=")
        )
        self.assertEqual(self.guest.get("/api/integrations").status_code, 401)
        self.assertEqual(self.guest.post(
            "/api/integrations", json={"source": "direct"}
        ).status_code, 401)

    # --------------------------------------------------------------- 10. quota

    def test_daily_request_quota_blocks_second_read(self):
        connection_id = self._add_direct(self.web)
        self._knowledge(DIRECT_ACTION)
        arguments = {"FieldNames": ["Id"], "Page": {"Limit": 1}}

        with patch.dict(os.environ, {"MAIS_MCP_DAILY_REQUESTS": "1"}):
            first = self._execute(DIRECT_ACTION, connection_id, arguments)
            self.assertIsNone(self._error_code(first), first.get("error"))
            self.assertIn("evidence", first)

            second = self._execute(DIRECT_ACTION, connection_id, arguments)

        self.assertEqual(self._error_code(second), "quota_exceeded")
        details = second["error"]["details"]
        self.assertEqual(details["window"], "daily")
        self.assertEqual(details["limit"], 1)
        self.assertEqual(details["used"], 1)
        self.assertTrue(details.get("retry_after") or details.get("reset_at"))
        self.assertNotIn(DIRECT_TOKEN, str(second))


if __name__ == "__main__":
    unittest.main()
