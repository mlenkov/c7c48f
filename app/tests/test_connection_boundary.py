"""Граница аккаунта: действие аккаунтного источника требует connection_id.

До фикса ``connection_id: null`` обходил проверку владельца: ``call_provider``
оставлял ``ACTIVE_TOKEN_REF`` на значении по умолчанию, и в live-режиме любой
владелец читал аккаунт по умолчанию. Эти тесты фиксируют отказ до любого
обращения к провайдеру.
"""

from __future__ import annotations

import os
import unittest
import uuid
from unittest.mock import patch

from mais_mcp import protocol
from mais_mcp.errors import ToolError
from mais_mcp.handlers import call_provider
from providers.base import ConnectionContext
from providers.yandex.live import ACTIVE_TOKEN_REF
from storage import db
from tests.db_isolation import TemporaryDatabaseTest

OWNER = "boundary.owner"
OTHER_OWNER = "boundary.other"
DIRECT_CONNECTION_ID = "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071"
METRICA_CONNECTION_ID = "a1b2c3d4-e5f6-4789-8abc-1234567890de"
CALLIBRI_CONNECTION_ID = "d4e5f6a7-b8c9-4d0e-9f1a-2b3c4d5e6f70"

# Аккаунтные действия и их вход, прошедший схему каталога.
ACCOUNT_ACTIONS = {
    "direct.campaigns.list": {"FieldNames": ["Id", "Name"]},
    "metrica.counters.list": {},
    "callibri.calls.list": {"date_from": "2026-11-23", "date_to": "2026-11-29"},
}

PROVIDER_READS = (
    "providers.yandex.direct.DirectBackend.read",
    "providers.yandex.metrica.MetricaBackend.read",
    "providers.callibri.live.CallibriBackend.read",
)


NO_NETWORK = (
    patch("urllib.request.urlopen", side_effect=AssertionError("network call")),
    patch("providers.yandex.live._token", side_effect=AssertionError("token read")),
)


class ConnectionBoundaryTest(TemporaryDatabaseTest, unittest.TestCase):
    """Владелец без подключений: ``connection_id: null`` не доходит до провайдера."""

    def setUp(self):
        super().setUp()
        self._skip_legacy = patch.dict(os.environ, {"MAIS_MCP_SKIP_LEGACY": "1"})
        self._skip_legacy.start()
        self.env = patch.dict(
            os.environ,
            {
                "MAIS_MCP_OWNER": OWNER,
                "MAIS_MCP_PROVIDER_BACKEND": "live",
                "MAIS_MCP_LIVE_SOURCES": "",
            },
        )
        self.env.start()
        db.execute("DELETE FROM connections WHERE owner=?", (OWNER,))
        db.execute("DELETE FROM knowledge_grants WHERE owner=?", (OWNER,))

    def tearDown(self):
        try:
            db.execute("DELETE FROM connections WHERE owner IN (?, ?)", (OWNER, OTHER_OWNER))
            db.execute("DELETE FROM knowledge_grants WHERE owner IN (?, ?)", (OWNER, OTHER_OWNER))
            db.execute("DELETE FROM intents WHERE owner=?", (OWNER,))
            db.execute("DELETE FROM idempotency WHERE owner=?", (OWNER,))
        finally:
            self.env.stop()
            self._skip_legacy.stop()
            super().tearDown()

    @staticmethod
    def call(name: str, arguments: dict) -> dict:
        response = protocol.dispatch(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        return response["result"]["structuredContent"]

    def test_owner_has_zero_connections(self):
        listing = self.call("list_integrations", {})
        for integration in listing["integrations"]:
            if integration["integration_id"] == "wordstat":
                self.assertFalse(integration["requires_connection"])
                continue
            self.assertEqual(integration["connections"], [], integration["integration_id"])

    def test_null_connection_is_rejected_before_provider_in_live_mode(self):
        for action_id, arguments in ACCOUNT_ACTIONS.items():
            with self.subTest(action_id=action_id):
                self.call("get_action_knowledge", {"action_id": action_id})
                http_patch, token_patch = NO_NETWORK
                with patch("mais_mcp.handlers.call_provider") as provider, \
                        http_patch as http, token_patch as token:
                    out = self.call(
                        "execute_action",
                        {"action_id": action_id, "connection_id": None,
                         "mode": "read", "input": arguments},
                    )
                provider.assert_not_called()
                http.assert_not_called()
                token.assert_not_called()
                self.assertEqual(out["error"]["code"], "invalid_input")
                self.assertEqual(out["error"]["details"]["reason"], "connection_required")
                self.assertEqual(out["error"]["details"]["requestState"], "not_sent")
                self.assertIn("list_integrations", out["error"]["hint"])

    def test_omitted_connection_is_rejected_like_null(self):
        self.call("get_action_knowledge", {"action_id": "metrica.counters.list"})
        with patch("mais_mcp.handlers.call_provider") as provider:
            out = self.call(
                "execute_action",
                {"action_id": "metrica.counters.list", "mode": "read", "input": {}},
            )
        provider.assert_not_called()
        self.assertEqual(out["error"]["details"]["reason"], "connection_required")

    def test_null_connection_is_rejected_in_fixture_mode(self):
        # Правило контракта, а не режима бэкенда: для аккаунтного источника
        # connection_id обязателен всегда.
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "fixture"}):
            self.call("get_action_knowledge", {"action_id": "direct.campaigns.list"})
            out = self.call(
                "execute_action",
                {"action_id": "direct.campaigns.list", "connection_id": None,
                 "mode": "read", "input": {"FieldNames": ["Id"]}},
            )
        self.assertEqual(out["error"]["code"], "invalid_input")
        self.assertEqual(out["error"]["details"]["reason"], "connection_required")

    def test_null_connection_is_rejected_for_prepare_and_status(self):
        action_id = "direct.campaigns.budget.set"
        self.call("get_action_knowledge", {"action_id": action_id})
        with patch("mais_mcp.handlers.call_provider") as provider:
            prepared = self.call(
                "execute_action",
                {"action_id": action_id, "connection_id": None, "mode": "prepare",
                 "input": {"campaign_id": 1001, "daily_limit": 6000},
                 "idempotency_key": str(uuid.uuid4())},
            )
            status = self.call(
                "execute_action",
                {"action_id": action_id, "connection_id": None, "mode": "status",
                 "intent_id": str(uuid.uuid4())},
            )
        provider.assert_not_called()
        for out in (prepared, status):
            self.assertEqual(out["error"]["code"], "invalid_input")
            self.assertEqual(out["error"]["details"]["reason"], "connection_required")
        self.assertEqual(
            db.query_one("SELECT COUNT(*) AS n FROM intents WHERE owner=?", (OWNER,))["n"], 0
        )

    def test_wordstat_accountless_accepts_null_connection(self):
        # Wordstat безаккаунтный: null — единственное допустимое значение.
        # Fixture-режим, чтобы проверялось правило границы, а не credential Cloud.
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "fixture"}):
            self.call("get_action_knowledge", {"action_id": "wordstat.regions.tree.get"})
            out = self.call(
                "execute_action",
                {"action_id": "wordstat.regions.tree.get", "connection_id": None,
                 "mode": "read", "input": {}},
            )
        self.assertNotIn("error", out)
        self.assertIn("213", out["result"]["regions"])

    def test_rejection_is_not_counted_as_provider_usage(self):
        self.call("get_action_knowledge", {"action_id": "direct.campaigns.list"})
        self.call(
            "execute_action",
            {"action_id": "direct.campaigns.list", "connection_id": None,
             "mode": "read", "input": {"FieldNames": ["Id"]}},
        )
        self.assertEqual(db.query_one("SELECT COUNT(*) AS n FROM usage_events")["n"], 0)


class CallProviderBoundaryTest(unittest.TestCase):
    """Защита в глубину: ``call_provider`` без подключения не берёт токен по умолчанию."""

    ACTION = {
        "source": "direct",
        "action_id": "direct.campaigns.list",
        "requires_connection": True,
        "provider": {"method": "campaigns_list"},
    }

    def test_live_without_connection_is_not_sent(self):
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live",
                                     "MAIS_MCP_LIVE_SOURCES": ""}), \
                patch("providers.yandex.direct.DirectBackend.read") as read:
            with self.assertRaises(ToolError) as ctx:
                call_provider(self.ACTION, {}, None)
        read.assert_not_called()
        self.assertEqual(ctx.exception.details["requestState"], "not_sent")
        self.assertEqual(ctx.exception.details["stage"], "validation")
        self.assertIn("connection_id", ctx.exception.message)

    def test_live_without_connection_never_reads_default_token(self):
        seen = {}

        def guard(name):
            seen["name"] = name
            raise AssertionError("default token must not be resolved")

        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live",
                                     "MAIS_MCP_LIVE_SOURCES": ""}), \
                patch("providers.yandex.live._token", side_effect=guard), \
                patch("urllib.request.urlopen", side_effect=AssertionError("network call")):
            with self.assertRaises(ToolError):
                call_provider(self.ACTION, {}, None)
        self.assertEqual(seen, {})

    def test_live_connection_without_token_ref_is_not_sent(self):
        # Подключение без токена не должно подменяться токеном по умолчанию.
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live",
                                     "MAIS_MCP_LIVE_SOURCES": ""}), \
                patch("providers.yandex.direct.DirectBackend.read") as read:
            with self.assertRaises(ToolError) as ctx:
                call_provider(self.ACTION, {}, {"token_ref": "", "account_ref": "login"})
        read.assert_not_called()
        self.assertEqual(ctx.exception.details["requestState"], "not_sent")

    def test_live_callibri_without_token_ref_is_not_sent(self):
        action = {**self.ACTION, "source": "callibri", "action_id": "callibri.calls.list",
                  "provider": {"method": "callibri_statistics"}}
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live",
                                     "MAIS_MCP_LIVE_SOURCES": ""}), \
                patch("providers.callibri.live.CallibriBackend.read") as read:
            with self.assertRaises(ToolError) as ctx:
                call_provider(action, {}, {"token_ref": "", "account_ref": "a@b.c",
                                           "site_id": 1})
        read.assert_not_called()
        self.assertEqual(ctx.exception.details["requestState"], "not_sent")

    def test_live_with_token_ref_still_routes_and_resets_context(self):
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live",
                                     "MAIS_MCP_LIVE_SOURCES": ""}), \
                patch("providers.yandex.direct.DirectBackend.read",
                      return_value={"items": [], "evidence": {"source": "live://yandex-direct"}}) as read:
            out = call_provider(self.ACTION, {}, {"token_ref": "client-ref", "account_ref": "login"})
        self.assertEqual(out["items"], [])
        self.assertEqual(read.call_args.args[0], "direct.campaigns.list")
        self.assertEqual(ACTIVE_TOKEN_REF.get(), "yandex-direct-token")

    def test_fixture_backend_is_not_guarded(self):
        # Fixture не обращается к провайдеру и токенов не читает.
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "fixture"}):
            out = call_provider(self.ACTION, {}, None)
        self.assertEqual(out["evidence"]["authority"], "local-fixture")

    def test_wordstat_live_is_accountless(self):
        action = {**self.ACTION, "source": "wordstat", "action_id": "wordstat.regions.tree.get",
                  "requires_connection": False, "provider": {"method": "regions_tree_get"}}
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live",
                                     "MAIS_MCP_LIVE_SOURCES": ""}), \
                patch("providers.yandex.wordstat.WordstatBackend.read",
                      return_value={"regions": {}, "evidence": {"source": "live://wordstat"}}) as read:
            call_provider(action, {}, None)
        read.assert_called_once()
        args, kwargs = read.call_args
        self.assertEqual(args, ("wordstat.regions.tree.get", {}))
        context = kwargs["context"]
        self.assertIsInstance(context, ConnectionContext)
        self.assertEqual(context.source, "wordstat")
        self.assertEqual(context.token_ref, "")


class IntentConnectionBindingTest(TemporaryDatabaseTest, unittest.TestCase):
    """``execute`` выполняет план на том подключении, к которому план привязан."""

    def setUp(self):
        super().setUp()
        self.env = patch.dict(
            os.environ,
            {
                "MAIS_MCP_OWNER": OWNER,
                "MAIS_MCP_PROVIDER_BACKEND": "fixture",
                "MAIS_MCP_LIVE_SOURCES": "",
                "MAIS_MCP_WRITE_ENABLED": "true",
            },
        )
        self.env.start()
        self.first = str(uuid.uuid4())
        self.second = str(uuid.uuid4())
        for connection_id in (self.first, self.second):
            db.execute(
                "INSERT INTO connections(connection_id,source,owner,label,account_ref,site_id,"
                "token_ref,full_access) VALUES(?,?,?,?,?,?,?,0)",
                (connection_id, "direct", OWNER, f"Direct {connection_id[:8]}", "login", None,
                 f"token-{connection_id[:8]}"),
            )

    def tearDown(self):
        try:
            db.execute("DELETE FROM connections WHERE owner=?", (OWNER,))
            db.execute("DELETE FROM intents WHERE owner=?", (OWNER,))
            db.execute("DELETE FROM idempotency WHERE owner=?", (OWNER,))
            db.execute("DELETE FROM knowledge_grants WHERE owner=?", (OWNER,))
        finally:
            self.env.stop()
            super().tearDown()

    @staticmethod
    def call(name: str, arguments: dict) -> dict:
        response = protocol.dispatch(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        return response["result"]["structuredContent"]

    def prepare(self, connection_id: str) -> dict:
        return self.call(
            "execute_action",
            {
                "action_id": "direct.campaigns.budget.set",
                "connection_id": connection_id,
                "mode": "prepare",
                "input": {"campaign_id": 1001, "daily_limit": 6000},
                "idempotency_key": str(uuid.uuid4()),
            },
        )

    def test_execute_on_other_connection_is_rejected(self):
        self.call("get_action_knowledge", {"action_id": "direct.campaigns.budget.set"})
        prepared = self.prepare(self.first)
        self.assertNotIn("error", prepared)
        with patch("mais_mcp.handlers.call_provider") as provider:
            executed = self.call(
                "execute_action",
                {
                    "action_id": "direct.campaigns.budget.set",
                    "connection_id": self.second,
                    "mode": "execute",
                    "intent_id": prepared["result"]["intent_id"],
                    "confirmation": {
                        "mode": "agent_chat_confirmed",
                        "confirmed": True,
                        "summary_hash": prepared["result"]["summary_hash"],
                    },
                },
            )
        provider.assert_not_called()
        self.assertEqual(executed["error"]["code"], "invalid_confirmation")
        self.assertIn("connection_id", executed["error"]["message"])

    def test_execute_on_prepared_connection_succeeds(self):
        self.call("get_action_knowledge", {"action_id": "direct.campaigns.budget.set"})
        prepared = self.prepare(self.first)
        executed = self.call(
            "execute_action",
            {
                "action_id": "direct.campaigns.budget.set",
                "connection_id": self.first,
                "mode": "execute",
                "intent_id": prepared["result"]["intent_id"],
                "confirmation": {
                    "mode": "agent_chat_confirmed",
                    "confirmed": True,
                    "summary_hash": prepared["result"]["summary_hash"],
                },
            },
        )
        self.assertNotIn("error", executed)
        self.assertEqual(executed["result"]["status"], "executed")

    def test_foreign_connection_is_rejected_before_intent_lookup(self):
        self.call("get_action_knowledge", {"action_id": "direct.campaigns.budget.set"})
        prepared = self.prepare(self.first)
        foreign = str(uuid.uuid4())
        db.execute(
            "INSERT INTO connections(connection_id,source,owner,label,account_ref,site_id,"
            "token_ref,full_access) VALUES(?,?,?,?,?,?,?,0)",
            (foreign, "direct", OTHER_OWNER, "Foreign", "login", None, "token-foreign"),
        )
        out = self.call(
            "execute_action",
            {
                "action_id": "direct.campaigns.budget.set",
                "connection_id": foreign,
                "mode": "status",
                "intent_id": prepared["result"]["intent_id"],
            },
        )
        self.assertEqual(out["error"]["code"], "forbidden")


if __name__ == "__main__":
    unittest.main()
