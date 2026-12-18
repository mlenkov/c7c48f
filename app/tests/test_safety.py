"""P3 gate: подтверждение, долгие операции, шифрование, аудит."""

from __future__ import annotations

import os
import tempfile
import unittest
import uuid
from pathlib import Path

from auth.secrets import SecretStore, generate_key
from auth.store import STORE as CONNECTIONS
from mais_mcp import protocol
from reports.intents import canonical_plan, summary_hash
from tests.db_isolation import TemporaryDatabaseTest


class SafetyTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.old_owner = os.environ.get("MAIS_MCP_OWNER")
        self.old_write = os.environ.get("MAIS_MCP_WRITE_ENABLED")
        os.environ["MAIS_MCP_OWNER"] = "demo-owner"
        os.environ["MAIS_MCP_WRITE_ENABLED"] = "false"
        CONNECTIONS._knowledge.clear()

    def tearDown(self):
        for key, value in (("MAIS_MCP_OWNER", self.old_owner), ("MAIS_MCP_WRITE_ENABLED", self.old_write)):
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        super().tearDown()

    @staticmethod
    def call(name: str, arguments: dict) -> dict:
        r = protocol.dispatch(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
        )
        return r["result"]["structuredContent"]

    def full_chain(self):
        self.call("get_action_knowledge", {"action_id": "direct.campaigns.budget.set"})
        key = str(uuid.uuid4())
        prepared = self.call(
            "execute_action",
            {
                "action_id": "direct.campaigns.budget.set",
                "connection_id": "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071",
                "mode": "prepare",
                "input": {"campaign_id": 1001, "daily_limit": 6000},
                "idempotency_key": key,
            },
        )
        return prepared["result"], key

    def test_missing_knowledge_rejected(self):
        os.environ["MAIS_MCP_OWNER"] = "other-owner"
        r = self.call(
            "execute_action",
            {
                "action_id": "direct.campaigns.budget.set",
                "connection_id": "b2c3d4e5-f6a7-4b89-9cde-2345678901ef",
                "mode": "prepare",
                "input": {"campaign_id": 1001, "daily_limit": 6000},
                "idempotency_key": str(uuid.uuid4()),
            },
        )
        self.assertEqual(r["error"]["code"], "knowledge_required")

    def test_wrong_hash_rejected(self):
        prepared, _ = self.full_chain()
        os.environ["MAIS_MCP_WRITE_ENABLED"] = "true"
        r = self.call(
            "execute_action",
            {
                "action_id": "direct.campaigns.budget.set",
                "connection_id": "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071",
                "mode": "execute",
                "intent_id": prepared["intent_id"],
                "confirmation": {
                    "mode": "agent_chat_confirmed",
                    "confirmed": True,
                    "summary_hash": "0"*64,
                },
            },
        )
        self.assertEqual(r["error"]["code"], "invalid_confirmation")

    def test_foreign_intent_rejected(self):
        prepared, _ = self.full_chain()
        os.environ["MAIS_MCP_OWNER"] = "other-owner"
        self.call("get_action_knowledge", {"action_id": "direct.campaigns.budget.set"})
        r = self.call(
            "execute_action",
            {
                "action_id": "direct.campaigns.budget.set",
                "connection_id": "b2c3d4e5-f6a7-4b89-9cde-2345678901ef",
                "mode": "status",
                "intent_id": prepared["intent_id"],
            },
        )
        self.assertEqual(r["error"]["code"], "intent_not_found")

    def test_idempotency_and_full_confirmation_flow(self):
        prepared, key = self.full_chain()
        again = self.call(
            "execute_action",
            {
                "action_id": "direct.campaigns.budget.set",
                "connection_id": "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071",
                "mode": "prepare",
                "input": {"campaign_id": 1001, "daily_limit": 6000},
                "idempotency_key": key,
            },
        )
        self.assertEqual(again["result"]["intent_id"], prepared["intent_id"])
        self.assertTrue(again["result"]["idempotent_reuse"])
        self.assertEqual(prepared["summary_hash"], summary_hash(prepared["plan"]))

        # По умолчанию запись выключена даже при валидном подтверждении.
        r = self.call(
            "execute_action",
            {
                "action_id": "direct.campaigns.budget.set",
                "connection_id": "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071",
                "mode": "execute",
                "intent_id": prepared["intent_id"],
                "confirmation": {
                    "mode": "agent_chat_confirmed",
                    "confirmed": True,
                    "summary_hash": prepared["summary_hash"],
                },
            },
        )
        self.assertEqual(r["error"]["code"], "write_disabled")

        os.environ["MAIS_MCP_WRITE_ENABLED"] = "true"
        executed = self.call(
            "execute_action",
            {
                "action_id": "direct.campaigns.budget.set",
                "connection_id": "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071",
                "mode": "execute",
                "intent_id": prepared["intent_id"],
                "confirmation": {
                    "mode": "agent_chat_confirmed",
                    "confirmed": True,
                    "summary_hash": prepared["summary_hash"],
                },
            },
        )
        self.assertEqual(executed["result"]["status"], "executed")
        self.assertTrue(executed["result"]["artifact"]["artifact"]["simulated"])
        self.assertFalse(executed["result"]["artifact"]["artifact"]["provider_call"])

        status = self.call(
            "execute_action",
            {
                "action_id": "direct.campaigns.budget.set",
                "connection_id": "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071",
                "mode": "status",
                "intent_id": prepared["intent_id"],
            },
        )
        self.assertEqual(status["result"]["status"], "executed")
        self.assertIsNotNone(status["result"]["artifact"])

        reconciled = self.call(
            "execute_action",
            {
                "action_id": "direct.campaigns.budget.set",
                "connection_id": "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071",
                "mode": "reconcile",
                "intent_id": prepared["intent_id"],
            },
        )
        self.assertTrue(reconciled["result"]["read_only"])

    def test_secret_store_encryption(self):
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        from storage import db
        store = SecretStore("test-ref")
        store.put("direct_token", "super-secret-token-value")
        row = db.query_one("SELECT payload_enc FROM secrets WHERE ref=?", ("test-ref",))
        self.assertIsNotNone(row)
        self.assertNotIn("super-secret-token-value", row["payload_enc"])
        self.assertEqual(store.get("direct_token"), "super-secret-token-value")
        self.assertTrue(store.get("missing") is None)

    def test_secret_db_storage_is_encrypted(self):
        from auth.secrets import SecretStore
        from storage import db

        ref = "test-" + uuid.uuid4().hex[:8]
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        SecretStore(ref).put("token", "s3cr3t-value")
        row = db.query_one("SELECT payload_enc FROM secrets WHERE ref=?", (ref,))
        self.assertIsNotNone(row)
        self.assertNotIn("s3cr3t-value", row["payload_enc"])
        self.assertEqual(SecretStore(ref).get("token"), "s3cr3t-value")

    def test_canonical_plan_is_stable(self):
        a = {"b": 1, "a": {"y": 2, "x": 3}}
        b = {"a": {"x": 3, "y": 2}, "b": 1}
        self.assertEqual(canonical_plan(a), canonical_plan(b))
        self.assertEqual(summary_hash(a), summary_hash(b))


if __name__ == "__main__":
    unittest.main()
