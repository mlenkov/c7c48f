"""Консолидация токенов: legacy ``api_tokens`` → ``agent_tokens`` (A3).

Проверяется миграция 4 (перенос hash), прекращение двойной записи, cap по
``agent_tokens``, fallback-чтение legacy-строки и удаление мёртвой ``sessions``
(миграция 5).
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import unittest
import uuid
from datetime import datetime, timedelta, timezone

from auth import api_tokens
from mais_mcp.errors import ToolError
from storage import cabinet, db, migrations
from tests.db_isolation import TemporaryDatabaseTest

OWNER = "a3-tokens.owner"


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _iso(value: datetime) -> str:
    return (
        value.astimezone(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


class _TokenTestCase(TemporaryDatabaseTest, unittest.TestCase):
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
        db.reset_pool()
        super().tearDown()

    def _path(self) -> str:
        return os.environ["MAIS_MCP_DB_PATH"]

    def _build_legacy_db(
        self,
        tokens: list[tuple[str, str, str, str | None]],
        agent_rows: list[tuple] | None = None,
    ) -> None:
        """БД «старого» кода: схема v2, ``api_tokens`` заполнена, реестра нет."""
        os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
        con = sqlite3.connect(self._path(), timeout=30)
        db._configure(con)
        try:
            db._init(con)
            for digest, owner, label, created in tokens:
                con.execute(
                    "INSERT INTO api_tokens(token_hash,owner,label,created_at)"
                    " VALUES(?,?,?,?)",
                    (digest, owner, label, created),
                )
            for row in agent_rows or []:
                con.execute(
                    "INSERT INTO agent_tokens"
                    "(token_id,owner,name,prefix,token_hash,created_at,expires_at)"
                    " VALUES(?,?,?,?,?,?,?)",
                    row,
                )
            con.execute("PRAGMA user_version=2")
            con.commit()
        finally:
            con.close()
        db.reset_pool()

    def _versions(self) -> list[int]:
        con = sqlite3.connect(self._path(), timeout=30)
        db._configure(con)
        try:
            return [
                row[0]
                for row in con.execute(
                    "SELECT version FROM schema_migrations ORDER BY version"
                )
            ]
        finally:
            con.close()


class LegacyMigrationTest(_TokenTestCase):
    def test_legacy_api_token_copied_and_still_verifies(self):
        token = "legacy-" + uuid.uuid4().hex
        digest = _digest(token)
        created = "2026-01-01T10:00:00Z"
        self._build_legacy_db([(digest, OWNER, "old-agent", created)])

        # Первый connect применяет pending-миграции 3+.
        db.query_one("SELECT 1 AS n")
        self.assertEqual(self._versions(), [2, 3, 4, 5, 6, 7, 8, 9, 10])
        row = db.query_one(
            "SELECT * FROM agent_tokens WHERE token_hash=?", (digest,)
        )
        self.assertIsNotNone(row)
        self.assertEqual(row["owner"], OWNER)
        self.assertEqual(row["name"], "old-agent")
        self.assertEqual(row["prefix"], "")
        self.assertEqual(row["created_at"], created)
        self.assertIsNone(row["expires_at"])
        self.assertIsNone(row["revoked_at"])
        self.assertTrue(row["token_id"])

        # Существующий Bearer-токен продолжает работать.
        self.assertEqual(api_tokens.verify(token), OWNER)

    def test_row_already_in_agent_tokens_is_not_duplicated(self):
        token = "both-" + uuid.uuid4().hex
        digest = _digest(token)
        token_id = str(uuid.uuid4())
        self._build_legacy_db(
            [(digest, OWNER, "legacy", "2026-01-01T10:00:00Z")],
            agent_rows=[
                (token_id, OWNER, "cabinet", "mais-mcp-prefix…", digest,
                 "2026-01-02T10:00:00Z", None)
            ],
        )

        db.query_one("SELECT 1 AS n")
        rows = db.query(
            "SELECT * FROM agent_tokens WHERE token_hash=?", (digest,)
        )
        self.assertEqual(len(rows), 1)
        # Существующая строка кабинета сохраняется, миграция её не перезаписывает.
        self.assertEqual(rows[0]["token_id"], token_id)
        self.assertEqual(rows[0]["name"], "cabinet")
        self.assertEqual(api_tokens.verify(token), OWNER)


class SingleWriteTest(_TokenTestCase):
    def test_cabinet_token_written_only_to_agent_tokens(self):
        created = cabinet.create_token(OWNER, "agent", days=1)

        self.assertEqual(
            db.query("SELECT * FROM api_tokens WHERE owner=?", (OWNER,)), []
        )
        row = db.query_one(
            "SELECT * FROM agent_tokens WHERE token_id=?", (created["token_id"],)
        )
        self.assertIsNotNone(row)
        self.assertEqual(row["token_hash"], _digest(created["token"]))
        self.assertEqual(api_tokens.verify(created["token"]), OWNER)

    def test_api_tokens_create_written_only_to_agent_tokens(self):
        token = api_tokens.create(OWNER, "plain-create")

        self.assertEqual(
            db.query("SELECT * FROM api_tokens WHERE owner=?", (OWNER,)), []
        )
        self.assertEqual(
            db.query_one(
                "SELECT COUNT(*) n FROM agent_tokens WHERE owner=?", (OWNER,)
            )["n"],
            1,
        )
        self.assertEqual(api_tokens.verify(token), OWNER)

    def test_list_for_owner_reflects_agent_tokens(self):
        cabinet.create_token(OWNER, "visible", days=1)
        revoked = cabinet.create_token(OWNER, "revoked", days=1)
        cabinet.revoke_token(OWNER, revoked["token_id"])

        self.assertEqual(api_tokens.list_for_owner(OWNER), [
            {"label": "visible", "created_at": db.query_one(
                "SELECT created_at FROM agent_tokens WHERE name='visible'"
            )["created_at"]}
        ])


class RevokeAndExpiryTest(_TokenTestCase):
    def test_revoked_token_rejected(self):
        created = cabinet.create_token(OWNER, "agent", days=1)
        cabinet.revoke_token(OWNER, created["token_id"])
        self.assertIsNone(api_tokens.verify(created["token"]))

    def test_expired_token_rejected(self):
        created = cabinet.create_token(OWNER, "agent", days=1)
        db.execute(
            "UPDATE agent_tokens SET expires_at=? WHERE token_id=?",
            (
                _iso(datetime.now(timezone.utc) - timedelta(seconds=1)),
                created["token_id"],
            ),
        )
        self.assertIsNone(api_tokens.verify(created["token"]))

    def test_revocation_does_not_touch_legacy_table(self):
        created = cabinet.create_token(OWNER, "agent", days=1)
        self.assertEqual(
            db.query("SELECT * FROM api_tokens WHERE owner=?", (OWNER,)), []
        )
        cabinet.revoke_token(OWNER, created["token_id"])


class TokenCapTest(_TokenTestCase):
    def test_cap_counts_agent_tokens(self):
        for index in range(api_tokens.MAX_TOKENS_PER_OWNER):
            api_tokens.create(OWNER, f"token-{index}")

        with self.assertRaises(ToolError) as ctx:
            api_tokens.create(OWNER, "overflow")
        self.assertEqual(ctx.exception.details["reason"], "token_limit")

        self.assertEqual(
            db.query_one(
                "SELECT COUNT(*) n FROM agent_tokens WHERE owner=?", (OWNER,)
            )["n"],
            api_tokens.MAX_TOKENS_PER_OWNER,
        )
        self.assertEqual(
            db.query("SELECT * FROM api_tokens WHERE owner=?", (OWNER,)), []
        )

    def test_revoking_frees_a_slot(self):
        created = [
            cabinet.create_token(OWNER, f"token-{index}", days=1)
            for index in range(api_tokens.MAX_TOKENS_PER_OWNER)
        ]
        with self.assertRaises(ToolError):
            cabinet.create_token(OWNER, "overflow", days=1)

        cabinet.revoke_token(OWNER, created[0]["token_id"])
        replacement = cabinet.create_token(OWNER, "replacement", days=1)
        self.assertEqual(api_tokens.verify(replacement["token"]), OWNER)


class SessionsRemovalTest(_TokenTestCase):
    def _tables(self) -> set[str]:
        con = sqlite3.connect(self._path(), timeout=30)
        db._configure(con)
        try:
            return {
                row[0]
                for row in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
        finally:
            con.close()

    def test_sessions_table_dropped(self):
        db.query_one("SELECT 1 AS n")
        self.assertNotIn("sessions", self._tables())
        con = sqlite3.connect(self._path(), timeout=30)
        try:
            indexes = {
                row[0]
                for row in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                )
            }
        finally:
            con.close()
        self.assertNotIn("idx_sessions_expires", indexes)

    def test_restart_is_idempotent(self):
        db.query_one("SELECT 1 AS n")
        versions = self._versions()
        db.reset_pool()
        con = db.connect()
        try:
            self.assertEqual(migrations.apply_pending(con), [])
        finally:
            con.close()
        self.assertEqual(self._versions(), versions)
        self.assertNotIn("sessions", self._tables())

    def test_down_recreates_sessions(self):
        db.query_one("SELECT 1 AS n")
        con = db.connect()
        try:
            self.assertEqual(migrations.revert(con, 5), 5)
        finally:
            con.close()
        db.reset_pool()
        self.assertIn("sessions", self._tables())


class LegacyFallbackTest(_TokenTestCase):
    def test_verify_finds_legacy_row_left_behind(self):
        db.query_one("SELECT 1 AS n")  # миграции уже применены
        token = "post-migration-legacy-" + uuid.uuid4().hex
        db.execute(
            "INSERT INTO api_tokens(token_hash,owner,label,created_at)"
            " VALUES(?,?,?,?)",
            (_digest(token), OWNER, "legacy", "2026-01-01T00:00:00Z"),
        )
        self.assertEqual(api_tokens.verify(token), OWNER)

    def test_unknown_token_rejected(self):
        db.query_one("SELECT 1 AS n")
        self.assertIsNone(api_tokens.verify("unknown-" + uuid.uuid4().hex))


if __name__ == "__main__":
    unittest.main()
