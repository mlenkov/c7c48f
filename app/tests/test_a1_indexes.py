"""A1: индексы под due-строки, audit-активность и суточный token_stats.

Проверяем именно планы запросов, а не факт наличия индекса в схеме:
миграция 3 считается полезной только если SQLite выбирает новые индексы
для реальных запросов биллинга и кабинета.
"""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from billing import service
from storage import cabinet, db
from tests.db_isolation import TemporaryDatabaseTest

NOW = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
STAMP = "2026-12-05T10:00:00Z"
OWNER = "a1-index-owner"
ACTION_READ = "wordstat.regions.tree.get"

AUDIT_ACTIVITY_SQL = (
    "SELECT id,at,event,tool,action_id,mode,connection_id,outcome FROM audit_events"
    " WHERE owner=? ORDER BY id DESC LIMIT ?"
)


class IndexMigrationTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_migration_3_creates_query_indexes(self):
        con = db.connect()
        self.addCleanup(con.close)
        names = {
            row[0]
            for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            )
        }
        self.assertEqual(
            {
                "idx_subscriptions_active_due",
                "idx_subscriptions_past_due",
                "idx_audit_owner_id",
                "idx_audit_at",
            }
            - names,
            set(),
        )
        versions = [
            row[0]
            for row in con.execute(
                "SELECT version FROM schema_migrations ORDER BY version"
            )
        ]
        self.assertEqual(versions, [2, 3, 4, 5, 6, 7, 8, 9, 10])
        self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 10)


class DueRowsPlanTest(TemporaryDatabaseTest, unittest.TestCase):
    def _plan(self, sql: str, params: tuple) -> list[str]:
        con = db.connect()
        self.addCleanup(con.close)
        return [
            row[3]
            for row in con.execute("EXPLAIN QUERY PLAN " + sql, params)
        ]

    def test_due_query_does_not_scan_subscriptions(self):
        plan = self._plan(
            service._DUE_ROWS_SQL, service._due_rows_params(STAMP)
        )
        joined = " | ".join(plan)
        self.assertNotIn("SCAN subscriptions", joined)
        self.assertIn("idx_subscriptions_active_due", joined)
        self.assertIn("idx_subscriptions_past_due", joined)

    def test_audit_activity_plan_has_no_temp_btree(self):
        plan = self._plan(AUDIT_ACTIVITY_SQL, (OWNER, 200))
        joined = " | ".join(plan)
        self.assertNotIn("TEMP B-TREE", joined)
        self.assertIn("idx_audit_owner_id", joined)


class TokenStatsTest(TemporaryDatabaseTest, unittest.TestCase):
    OWNER = "a1-token-stats-owner"

    def _event(self, at: str, tool: str = "list_integrations") -> None:
        db.execute(
            "INSERT INTO audit_events(at,event,owner,tool,action_id,mode,"
            "connection_id,outcome) VALUES(?,?,?,?,?,?,?,?)",
            (at, "action", self.OWNER, tool, "direct.campaigns.list", "read",
             None, "ok"),
        )

    def test_token_stats_matches_substr_query_around_msk_midnight(self):
        # 23:30 UTC = 02:30 MSK следующих суток: оба события (22:59 и 23:00
        # UTC) лежат в одной MSK-дате и в одной UTC-дате, поэтому sargable
        # диапазон обязан вернуть столько же, сколько старый substr.
        for at in ("2026-12-05T22:59:00Z", "2026-12-05T23:00:00Z"):
            self._event(at)
        with patch.object(cabinet, "now", return_value="2026-12-05T23:30:00Z"):
            stats = cabinet.token_stats(self.OWNER, "")
        old_today = db.query_one(
            "SELECT COUNT(*) n FROM audit_events WHERE owner=?"
            " AND tool IS NOT NULL AND substr(at,1,10)=?",
            (self.OWNER, "2026-12-05"),
        )["n"]
        self.assertEqual(old_today, 2)
        self.assertEqual(stats["today"], old_today)
        self.assertEqual(stats["total"], 2)

    def test_token_stats_day_boundary_is_msk(self):
        # Начало суток MSK — 21:00 UTC предыдущего дня.
        self._event("2026-12-05T20:59:59Z")
        self._event("2026-12-05T21:00:00Z")
        with patch.object(cabinet, "now", return_value="2026-12-05T23:30:00Z"):
            stats = cabinet.token_stats(self.OWNER, "")
        self.assertEqual(stats["today"], 1)
        self.assertEqual(stats["total"], 2)


class ExpireOncePerCheckTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_check_limits_expires_subscriptions_once(self):
        with patch.object(
            service, "expire_subscriptions", wraps=service.expire_subscriptions
        ) as spy:
            result = service.check_limits(OWNER, ACTION_READ, "read", now=NOW)
        self.assertTrue(result["allowed"])
        self.assertEqual(spy.call_count, 1)


if __name__ == "__main__":
    unittest.main()
