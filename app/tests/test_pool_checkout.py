"""A5: pooled SQLite connections must be returned after use."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from auth import users
from storage import db


class PoolCheckoutLeakTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = {k: os.environ.get(k) for k in ("MAIS_MCP_DB_PATH", "MAIS_MCP_SKIP_LEGACY", "MAIS_MCP_DEV_FIXTURES")}
        os.environ["MAIS_MCP_DB_PATH"] = str(Path(self._tmp.name) / "t.sqlite3")
        os.environ.pop("MAIS_MCP_SKIP_LEGACY", None)
        os.environ["MAIS_MCP_DEV_FIXTURES"] = "0"
        db.reset_pool()

    def tearDown(self):
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()
        db.reset_pool()

    def _checked_out(self) -> int:
        pool = db._pool
        with pool._lock:
            return pool._open - len(pool._idle)

    def test_upsert_returns_connection_to_pool(self):
        users.upsert("baseline-user")
        baseline = self._checked_out()
        for i in range(200):
            users.upsert(f"user-{i}")
        self.assertEqual(self._checked_out(), baseline)


if __name__ == "__main__":
    unittest.main()
