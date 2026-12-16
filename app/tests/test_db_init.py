"""Инициализация схемы выполняется один раз на файл БД, а не на каждое соединение."""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest.mock import patch

from storage import db
from tests.db_isolation import TemporaryDatabaseTest


class InitOnceTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_init_runs_once_for_repeated_queries(self):
        calls = []
        real_init = db._init

        def counting(con):
            calls.append(1)
            return real_init(con)

        with patch.object(db, "_init", side_effect=counting):
            for _ in range(3):
                db.query_one("SELECT 1 AS n")
        self.assertEqual(len(calls), 1)

    def test_init_runs_again_after_database_file_is_recreated(self):
        calls = []
        real_init = db._init

        def counting(con):
            calls.append(1)
            return real_init(con)

        path = Path(os.environ["MAIS_MCP_DB_PATH"])
        with patch.object(db, "_init", side_effect=counting):
            db.query_one("SELECT 1 AS n")
            path.unlink(missing_ok=True)
            db.query_one("SELECT 1 AS n")
        self.assertEqual(len(calls), 2)

    def test_connection_pragmas(self):
        con = db.connect()
        try:
            self.assertEqual(con.execute("PRAGMA synchronous").fetchone()[0], 1)  # NORMAL
            self.assertEqual(con.execute("PRAGMA busy_timeout").fetchone()[0], 5000)
            self.assertEqual(con.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(con.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        finally:
            con.close()


if __name__ == "__main__":
    unittest.main()
