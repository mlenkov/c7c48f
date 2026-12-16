"""Throttle записи ``agent_tokens.last_used_at`` при проверке MCP-токена.

Запись на каждый ``verify`` создаёт лишний коммит и конкуренцию за
write-lock, поэтому обновление ограничено окном
``MAIS_MCP_LAST_USED_INTERVAL_SECONDS`` (по умолчанию 60 с).
"""

from __future__ import annotations

import hashlib
import os
import unittest
from unittest.mock import patch

from auth import api_tokens
from storage import cabinet, db
from tests.db_isolation import TemporaryDatabaseTest

INTERVAL_ENV = "MAIS_MCP_LAST_USED_INTERVAL_SECONDS"
OWNER = "throttle.owner"


class LastUsedThrottleTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        self._old_interval = os.environ.get(INTERVAL_ENV)
        os.environ.pop(INTERVAL_ENV, None)
        super().setUp()
        api_tokens.reset_last_used_cache()
        # Spy на реальную запись: считаем только UPDATE last_used_at.
        self._execute_patch = patch.object(db, "execute", wraps=db.execute)
        self.execute_spy = self._execute_patch.start()

    def tearDown(self):
        self._execute_patch.stop()
        api_tokens.reset_last_used_cache()
        try:
            super().tearDown()
        finally:
            if self._old_interval is None:
                os.environ.pop(INTERVAL_ENV, None)
            else:
                os.environ[INTERVAL_ENV] = self._old_interval

    def _last_used_writes(self) -> int:
        writes = 0
        for call in self.execute_spy.call_args_list:
            sql = call.args[0] if call.args else ""
            if "last_used_at" in sql:
                writes += 1
        return writes

    def _create(self) -> dict:
        return cabinet.create_token(OWNER, "agent", days=1)

    def _last_used_at(self, token_id: str):
        row = db.query_one(
            "SELECT last_used_at FROM agent_tokens WHERE token_id=?", (token_id,)
        )
        return row["last_used_at"]

    def test_first_verify_writes_last_used_at_immediately(self):
        created = self._create()
        self.assertEqual(api_tokens.verify(created["token"]), OWNER)
        self.assertEqual(self._last_used_writes(), 1)
        self.assertIsNotNone(self._last_used_at(created["token_id"]))

    def test_second_verify_within_window_does_not_write(self):
        created = self._create()
        self.assertEqual(api_tokens.verify(created["token"]), OWNER)
        first_value = self._last_used_at(created["token_id"])
        self.assertEqual(api_tokens.verify(created["token"]), OWNER)
        self.assertEqual(self._last_used_writes(), 1)
        self.assertEqual(self._last_used_at(created["token_id"]), first_value)

    def test_after_window_writes_again(self):
        created = self._create()
        with patch("auth.api_tokens.time.monotonic", return_value=1000.0) as clock:
            self.assertEqual(api_tokens.verify(created["token"]), OWNER)
            self.assertEqual(self._last_used_writes(), 1)
            clock.return_value = 1030.0  # внутри окна 60 с
            self.assertEqual(api_tokens.verify(created["token"]), OWNER)
            self.assertEqual(self._last_used_writes(), 1)
            clock.return_value = 1061.0  # окно истекло
            self.assertEqual(api_tokens.verify(created["token"]), OWNER)
            self.assertEqual(self._last_used_writes(), 2)

    def test_different_tokens_do_not_block_each_other(self):
        first = self._create()
        second = self._create()
        self.assertEqual(api_tokens.verify(first["token"]), OWNER)
        self.assertEqual(api_tokens.verify(second["token"]), OWNER)
        self.assertEqual(self._last_used_writes(), 2)
        self.assertIsNotNone(self._last_used_at(first["token_id"]))
        self.assertIsNotNone(self._last_used_at(second["token_id"]))
        # Повтор в окне для каждого — без новых записей.
        self.assertEqual(api_tokens.verify(first["token"]), OWNER)
        self.assertEqual(api_tokens.verify(second["token"]), OWNER)
        self.assertEqual(self._last_used_writes(), 2)

    def test_cache_is_bounded_and_evicts_oldest(self):
        limit = api_tokens.MAX_LAST_USED_ENTRIES
        self.assertLessEqual(limit, 4096)
        digests = [f"{index:064x}" for index in range(limit + 50)]
        for digest in digests:
            api_tokens._reserve_last_used(digest)
        self.assertEqual(len(api_tokens._last_used), limit)
        self.assertNotIn(digests[0], api_tokens._last_used)
        self.assertIn(digests[-1], api_tokens._last_used)

    def test_verify_populates_cache_with_token_hash(self):
        created = self._create()
        self.assertEqual(api_tokens.verify(created["token"]), OWNER)
        digest = hashlib.sha256(created["token"].encode("utf-8")).hexdigest()
        self.assertIn(digest, api_tokens._last_used)
        self.assertEqual(len(api_tokens._last_used), 1)

    def test_invalid_env_value_falls_back_to_default(self):
        os.environ[INTERVAL_ENV] = "not-a-number"
        created = self._create()
        self.assertEqual(api_tokens.verify(created["token"]), OWNER)
        self.assertEqual(api_tokens.verify(created["token"]), OWNER)
        self.assertEqual(self._last_used_writes(), 1)


if __name__ == "__main__":
    unittest.main()
