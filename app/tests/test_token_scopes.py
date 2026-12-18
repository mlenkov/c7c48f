"""T-6.3: scope токена + TTL + enforcement."""

from __future__ import annotations

import os
import unittest
from datetime import datetime, timedelta, timezone

from auth import api_tokens
from mais_mcp.errors import ToolError
from mais_mcp.handlers import execute_action
from storage import cabinet, db
from tests.db_isolation import TemporaryDatabaseTest


OWNER = "t63.owner"


class TokenScopePolicyTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        api_tokens.reset_last_used_cache()
        for key in ("MAIS_MCP_API_TOKEN", "MAIS_MCP_OWNER"):
            os.environ.pop(key, None)

    def tearDown(self):
        api_tokens.reset_last_used_cache()
        super().tearDown()

    def test_new_token_defaults_to_read_only_and_30_day_ttl(self):
        before = datetime.now(timezone.utc)
        created = cabinet.create_token(OWNER, "agent")
        after = datetime.now(timezone.utc)

        # On parent there is no scope/required expiry -> RED.
        self.assertEqual(created.get("scope"), "read_only")
        self.assertTrue(created.get("expires_at"))

        expires = datetime.fromisoformat(created["expires_at"].replace("Z", "+00:00"))
        delta = expires - before
        self.assertGreaterEqual(delta, timedelta(days=29, hours=23))
        self.assertLessEqual(expires - after, timedelta(days=30, seconds=5))

        row = db.query_one(
            "SELECT * FROM agent_tokens WHERE token_id=?",
            (created["token_id"],),
        )
        self.assertEqual(row["scope"], "read_only")
        self.assertIsNotNone(row["expires_at"])

    def test_read_only_token_cannot_execute_write_mode(self):
        # Token is read_only by default (policy). On parent there is no scope
        # enforcement, so execute_action will NOT return forbidden(scope) -> RED.
        cabinet.create_token(OWNER, "agent")
        ctx = {"owner": OWNER, "token_scope": "read_only"}
        with self.assertRaises(ToolError) as cm:
            execute_action(
                {
                    "action_id": "direct.campaigns.budget.set",
                    "mode": "execute",
                    "intent_id": "intent-missing",
                    "connection_id": "conn-missing",
                },
                ctx,
            )
        self.assertEqual(cm.exception.code, "forbidden")
        self.assertEqual(
            (cm.exception.details or {}).get("reason"), "token_scope_read_only"
        )

    def test_read_only_token_allows_read_mode(self):
        # read mode must not be blocked by scope (it may fail later for other reasons).
        ctx = {"owner": OWNER, "token_scope": "read_only"}
        with self.assertRaises(ToolError) as cm:
            execute_action(
                {
                    "action_id": "direct.campaigns.budget.set",
                    "mode": "read",
                    "connection_id": "conn-missing",
                },
                ctx,
            )
        # should fail on connection/knowledge, not forbidden scope
        self.assertNotEqual(
            (cm.exception.details or {}).get("reason"), "token_scope_read_only"
        )


if __name__ == "__main__":
    unittest.main()
