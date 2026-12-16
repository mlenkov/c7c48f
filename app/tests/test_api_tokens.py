"""Контракт ``auth.api_tokens.verify``: owner, срок, отзыв, legacy и env.

Throttle ``last_used_at`` проверяется отдельно в
``tests/test_last_used_throttle.py``; здесь фиксируется, что сама проверка
токена не изменилась.
"""

from __future__ import annotations

import os
import unittest
from datetime import datetime, timedelta, timezone

from auth import api_tokens
from storage import cabinet, db
from tests.db_isolation import TemporaryDatabaseTest

OWNER = "api-tokens.owner"


def _iso(value: datetime) -> str:
    return (
        value.astimezone(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


class VerifyContractTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        api_tokens.reset_last_used_cache()
        self._old_env = {
            key: os.environ.get(key)
            for key in ("MAIS_MCP_API_TOKEN", "MAIS_MCP_OWNER")
        }
        os.environ.pop("MAIS_MCP_API_TOKEN", None)
        os.environ.pop("MAIS_MCP_OWNER", None)

    def tearDown(self):
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        api_tokens.reset_last_used_cache()
        super().tearDown()

    def test_valid_token_returns_owner_and_sets_last_used_at(self):
        created = cabinet.create_token(OWNER, "agent", days=1)
        self.assertEqual(api_tokens.verify(created["token"]), OWNER)
        row = db.query_one(
            "SELECT last_used_at FROM agent_tokens WHERE token_id=?",
            (created["token_id"],),
        )
        self.assertIsNotNone(row["last_used_at"])

    def test_repeated_verify_still_returns_owner(self):
        created = cabinet.create_token(OWNER, "agent", days=1)
        for _ in range(3):
            self.assertEqual(api_tokens.verify(created["token"]), OWNER)

    def test_expired_token_rejected(self):
        created = cabinet.create_token(OWNER, "agent", days=1)
        db.execute(
            "UPDATE agent_tokens SET expires_at=? WHERE token_id=?",
            (_iso(datetime.now(timezone.utc) - timedelta(seconds=1)), created["token_id"]),
        )
        self.assertIsNone(api_tokens.verify(created["token"]))

    def test_revoked_token_rejected(self):
        created = cabinet.create_token(OWNER, "agent", days=1)
        cabinet.revoke_token(OWNER, created["token_id"])
        self.assertIsNone(api_tokens.verify(created["token"]))

    def test_legacy_api_token_still_works(self):
        token = api_tokens.create(OWNER, "legacy")
        self.assertEqual(api_tokens.verify(token), OWNER)

    def test_env_token_still_works(self):
        os.environ["MAIS_MCP_API_TOKEN"] = "env-token"
        os.environ["MAIS_MCP_OWNER"] = "env.owner"
        self.assertEqual(api_tokens.verify("env-token"), "env.owner")
        self.assertIsNone(api_tokens.verify("wrong"))

    def test_missing_and_empty_token_rejected(self):
        self.assertIsNone(api_tokens.verify(""))
        self.assertIsNone(api_tokens.verify(None))


if __name__ == "__main__":
    unittest.main()
