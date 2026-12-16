"""Multi-user: регистрация через Яндекс и изоляция подключений."""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest.mock import patch

import auth.users as users
from auth.store import STORE
from mcp.handlers import list_integrations


class UsersTest(unittest.TestCase):
    def test_upsert_is_idempotent(self):
        import os
        old = os.environ.get("MAIS_MCP_DB_PATH")
        os.environ["MAIS_MCP_DB_PATH"] = "/tmp/opencode/test-users.sqlite3"
        try:
            for suffix in ("", "-wal", "-shm"):
                Path("/tmp/opencode/test-users.sqlite3" + suffix).unlink(missing_ok=True)
            first = users.upsert("Analytics.Mais", email="analytics.mais@yandex.ru")
            second = users.upsert("analytics.mais", name="Analytics")
            self.assertEqual(first["owner"], "analytics.mais")
            self.assertEqual(second["created_at"], first["created_at"])
            self.assertEqual(len(users.list_users()), 1)
        finally:
            if old is None:
                os.environ.pop("MAIS_MCP_DB_PATH", None)
            else:
                os.environ["MAIS_MCP_DB_PATH"] = old

    def test_connections_are_owner_scoped(self):
        old = os.environ.get("MAIS_MCP_DB_PATH")
        os.environ["MAIS_MCP_DB_PATH"] = "/tmp/opencode/test-users-scope.sqlite3"
        try:
            for suffix in ("", "-wal", "-shm"):
                Path("/tmp/opencode/test-users-scope.sqlite3" + suffix).unlink(missing_ok=True)
            from storage import db
            db.reset_pool(); db.reset_busy_retries()
            db.execute("INSERT OR REPLACE INTO connections(connection_id,source,owner,label,account_ref,site_id,token_ref,full_access) VALUES(?,?,?,?,?,?,?,?)",
                       ("3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071","direct","analytics.mais","Direct","","", "ref-a",0))
            db.execute("INSERT OR REPLACE INTO connections(connection_id,source,owner,label,account_ref,site_id,token_ref,full_access) VALUES(?,?,?,?,?,?,?,?)",
                       ("b2c3d4e5-f6a7-4b89-9cde-2345678901ef","direct","other-owner","Direct other","","", "ref-b",0))
            analytics = list_integrations({}, {"owner": "analytics.mais"})["integrations"]
            other = list_integrations({}, {"owner": "other-owner"})["integrations"]
            analytics_ids = [c["connection_id"] for i in analytics for c in i["connections"]]
            other_ids = [c["connection_id"] for i in other for c in i["connections"]]
            self.assertIn("3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071", analytics_ids)
            self.assertNotIn("3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071", other_ids)
            self.assertIn("b2c3d4e5-f6a7-4b89-9cde-2345678901ef", other_ids)
        finally:
            if old is None:
                os.environ.pop("MAIS_MCP_DB_PATH", None)
            else:
                os.environ["MAIS_MCP_DB_PATH"] = old

    def test_yandex_owner_is_login(self):
        os.environ.pop("MAIS_MCP_YANDEX_OWNER", None)
        from auth.yandex import owner_for

        self.assertEqual(owner_for({"login": "Some.User"}), "some.user")


if __name__ == "__main__":
    unittest.main()


class CallibriConnectionTest(unittest.TestCase):
    def test_user_can_add_callibri_with_site_id(self):
        import os
        from auth.store import ConnectionStore
        from storage import cabinet

        old = os.environ.get("MAIS_MCP_DB_PATH")
        os.environ["MAIS_MCP_DB_PATH"] = "/tmp/opencode/test-callibri.sqlite3"
        try:
            for suffix in ("", "-wal", "-shm"):
                Path("/tmp/opencode/test-callibri.sqlite3" + suffix).unlink(missing_ok=True)
            cabinet.add_connection("analytics.mais", "callibri", "Berit", {
                "user_email": "teplit-ads@yandex.ru", "site_id": "999001",
                "token": "real-callibri-token",
            })
            conns = ConnectionStore().connections_for("analytics.mais", "callibri")
            self.assertEqual(conns[0]["site_id"], 999001)
            self.assertEqual(conns[0]["account_ref"], "teplit-ads@yandex.ru")
            self.assertTrue(conns[0]["token_ref"].startswith("cab-"))
            from storage import db
            row = db.query_one("SELECT payload_enc FROM secrets WHERE ref=?", (conns[0]["token_ref"],))
            self.assertIsNotNone(row)
            self.assertNotIn("real-callibri-token", row["payload_enc"])
        finally:
            if old is None:
                os.environ.pop("MAIS_MCP_DB_PATH", None)
            else:
                os.environ["MAIS_MCP_DB_PATH"] = old


