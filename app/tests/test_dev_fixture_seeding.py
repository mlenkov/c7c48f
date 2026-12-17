"""WP-0 negative/contract tests for demo fixture seeding."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from storage import db


class DevFixtureSeedingTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = {k: os.environ.get(k) for k in ("MAIS_MCP_DB_PATH", "MAIS_MCP_SKIP_LEGACY", "MAIS_MCP_DEV_FIXTURES")}
        os.environ["MAIS_MCP_DB_PATH"] = str(Path(self._tmp.name) / "test.sqlite3")
        os.environ.pop("MAIS_MCP_SKIP_LEGACY", None)

    def tearDown(self):
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def _count(self) -> int:
        # db module caches pools/connections by path; reload-like fresh connect via new path per test.
        con = db.connect()
        try:
            return int(con.execute("SELECT COUNT(*) FROM connections").fetchone()[0])
        finally:
            con.close()

    def test_no_demo_seed_without_opt_in_flag(self):
        os.environ.pop("MAIS_MCP_DEV_FIXTURES", None)
        self.assertEqual(self._count(), 0)

    def test_demo_seed_only_with_explicit_opt_in(self):
        os.environ["MAIS_MCP_DEV_FIXTURES"] = "1"
        self.assertGreater(self._count(), 0)


if __name__ == "__main__":
    unittest.main()
