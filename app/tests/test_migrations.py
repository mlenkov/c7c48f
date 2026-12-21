"""Реестр миграций: baseline, идемпотентность, порядок и транзакции.

Baseline (версия 2) — вся текущая схема плюс исторические ``_ensure_column``.
Существующая БД с ``PRAGMA user_version=2`` и без ``schema_migrations``
получает только запись baseline, без повторного DDL.
"""

from __future__ import annotations

import os
import sqlite3
import unittest
from unittest.mock import patch

from storage import db, migrations
from storage.migrations import Migration, MigrationError
from tests.db_isolation import TemporaryDatabaseTest

EXPECTED_TABLES = {
    "schema_migrations",
    "users",
    "connections",
    "api_tokens",
    "intents",
    "idempotency",
    "pending_callibri",
    "audit_events",
    "agent_tokens",
    "projects",
    "feedback",
    "user_settings",
    "admins",
    "oauth_states",
    "oauth_codes",
    "oauth_apps",
    "account_meta",
    "knowledge_grants",
    "usage_events",
    "usage_rollups",
    "plans",
    "subscriptions",
    "billing_accounts",
    "billing_meta",
    "payments",
    "notifications",
}


class MigrationsTestCase(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        db.reset_pool()

    def tearDown(self):
        try:
            db.reset_pool()
        finally:
            super().tearDown()

    def _path(self) -> str:
        return os.environ["MAIS_MCP_DB_PATH"]

    def _raw(self) -> sqlite3.Connection:
        con = sqlite3.connect(self._path(), timeout=30)
        db._configure(con)
        self.addCleanup(con.close)
        return con

    def _tables(self, con: sqlite3.Connection) -> set[str]:
        return {
            row[0]
            for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }

    def _versions(self, con: sqlite3.Connection) -> list[int]:
        return [
            row[0]
            for row in con.execute(
                "SELECT version FROM schema_migrations ORDER BY version"
            )
        ]

    def _user_version(self, con: sqlite3.Connection) -> int:
        return con.execute("PRAGMA user_version").fetchone()[0]


class FreshDatabaseTest(MigrationsTestCase):
    def test_fresh_db_applies_baseline(self):
        db.query_one("SELECT 1 AS n")
        con = self._raw()
        self.assertEqual(self._versions(con), [2, 3, 4, 5, 6, 7, 8, 9, 10])
        row = con.execute(
            "SELECT name FROM schema_migrations WHERE version=2"
        ).fetchone()
        self.assertEqual(row[0], "baseline")
        row = con.execute(
            "SELECT name FROM schema_migrations WHERE version=3"
        ).fetchone()
        self.assertEqual(row[0], "query-indexes")
        self.assertTrue(EXPECTED_TABLES <= self._tables(con))
        self.assertEqual(self._user_version(con), 10)

    def test_baseline_records_applied_at(self):
        db.query_one("SELECT 1 AS n")
        con = self._raw()
        applied_at = con.execute(
            "SELECT applied_at FROM schema_migrations WHERE version=2"
        ).fetchone()[0]
        self.assertIsInstance(applied_at, str)
        self.assertNotEqual(applied_at, "")

    def test_user_version_equals_highest_applied_version(self):
        db.query_one("SELECT 1 AS n")
        con = db.connect()
        self.addCleanup(con.close)

        def up(con):
            con.execute("CREATE TABLE probe_version(x INTEGER)")

        registry = list(migrations.MIGRATIONS) + [Migration(99, "probe", up)]
        self.assertEqual(migrations.apply_pending(con, registry), [99])
        self.assertEqual(self._user_version(con), 99)
        self.assertEqual(self._versions(con), [2, 3, 4, 5, 6, 7, 8, 9, 10, 99])


class LegacyDatabaseTest(MigrationsTestCase):
    def _build_legacy_db(self) -> None:
        """БД, созданная «старым» кодом: схема есть, user_version=2."""
        os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
        con = sqlite3.connect(self._path(), timeout=30)
        db._configure(con)
        try:
            db._init(con)
            con.commit()
            con.execute("PRAGMA user_version=2")
            con.commit()
            self.assertNotIn("schema_migrations", self._tables(con))
        finally:
            con.close()

    def test_legacy_db_is_adopted_without_ddl(self):
        self._build_legacy_db()
        con = self._raw()
        # Только таблицы: baseline не должен повторять DDL. Индексная
        # миграция 3 штатно дополняет схему, миграция 5 удаляет мёртвую
        # ``sessions``, миграция 7 добавляет колонку в ``intents`` — они
        # здесь не проверяются.
        before = {
            (row[0], row[1])
            for row in con.execute(
                "SELECT name, sql FROM sqlite_master"
                " WHERE type='table' ORDER BY name"
            )
            if row[0] not in {"sessions", "intents", "agent_tokens"}
        }
        # executescript — единственный путь DDL схемы; на legacy-БД он не
        # должен вызываться даже внутри baseline-транзакции.
        with patch.object(db, "_init", wraps=db._init) as init, patch.object(
            migrations._GuardedConnection,
            "executescript",
            autospec=True,
        ) as script:
            db.query_one("SELECT 1 AS n")
        # Повторного DDL нет: baseline не выполнялся.
        self.assertEqual(init.call_count, 0)
        self.assertEqual(script.call_count, 0)

        con = self._raw()
        after = {
            (row[0], row[1])
            for row in con.execute(
                "SELECT name, sql FROM sqlite_master"
                " WHERE type='table' ORDER BY name"
            )
            if row[0] not in {"schema_migrations", "intents", "agent_tokens"}
        }
        self.assertEqual(after, before)
        self.assertEqual(self._versions(con), [2, 3, 4, 5, 6, 7, 8, 9, 10])
        self.assertEqual(self._user_version(con), 10)
        self.assertTrue(EXPECTED_TABLES <= self._tables(con))

    def test_legacy_adoption_runs_pending_migrations_after_baseline(self):
        self._build_legacy_db()
        # До первого connect миграции не применялись.
        raw = self._raw()
        self.assertEqual(self._user_version(raw), 2)
        raw.close()
        con = db.connect()
        self.addCleanup(con.close)

        def up(con):
            con.execute("CREATE TABLE probe_after_baseline(x INTEGER)")

        registry = list(migrations.MIGRATIONS) + [
            Migration(99, "after-baseline", up)
        ]
        self.assertEqual(migrations.apply_pending(con, registry), [99])
        self.assertEqual(self._versions(con), [2, 3, 4, 5, 6, 7, 8, 9, 10, 99])
        self.assertEqual(self._user_version(con), 99)
        self.assertIn("probe_after_baseline", self._tables(con))


class NewerSchemaTest(MigrationsTestCase):
    """БД новее сборки: откат на старый код не должен «понижать» версию."""

    def _build_legacy_db(self, user_version: int) -> None:
        """Схема baseline без реестра и с заданным ``user_version``."""
        os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
        con = sqlite3.connect(self._path(), timeout=30)
        db._configure(con)
        try:
            db._init(con)
            con.commit()
            con.execute(f"PRAGMA user_version={int(user_version)}")
            con.commit()
            self.assertNotIn("schema_migrations", self._tables(con))
        finally:
            con.close()
        db.reset_pool()

    def _schema(self, con: sqlite3.Connection) -> set[tuple[str, str, str]]:
        return {
            (row[0], row[1], row[2])
            for row in con.execute(
                "SELECT type, name, sql FROM sqlite_master ORDER BY type, name"
            )
        }

    def _applied_or_empty(self, con: sqlite3.Connection) -> list[int]:
        if "schema_migrations" not in self._tables(con):
            return []
        return self._versions(con)

    def test_baseline_user_version_is_adopted_without_baseline_ddl(self):
        self._build_legacy_db(migrations.BASELINE_VERSION)
        with patch.object(db, "_init", wraps=db._init) as init, patch.object(
            migrations._GuardedConnection,
            "executescript",
            autospec=True,
        ) as script:
            db.query_one("SELECT 1 AS n")
        # Baseline не выполнялся повторно: схема уже есть.
        self.assertEqual(init.call_count, 0)
        self.assertEqual(script.call_count, 0)

        con = self._raw()
        self.assertEqual(self._versions(con), [2, 3, 4, 5, 6, 7, 8, 9, 10])
        self.assertIn("schema_migrations", self._tables(con))
        self.assertEqual(self._user_version(con), 10)

    def test_newer_database_is_rejected_without_side_effects(self):
        self._build_legacy_db(99)
        con = self._raw()
        before = self._schema(con)
        con.close()

        with patch.object(db, "_init", wraps=db._init) as init, patch.object(
            migrations._GuardedConnection,
            "executescript",
            autospec=True,
        ) as script:
            with self.assertRaises(MigrationError) as ctx:
                db.query_one("SELECT 1 AS n")
        # Ни baseline, ни миграции не выполнялись.
        self.assertEqual(init.call_count, 0)
        self.assertEqual(script.call_count, 0)

        message = str(ctx.exception)
        self.assertIn("database schema is newer than this build", message)
        self.assertIn("upgrade the application", message)
        self.assertIn("99", message)

        con = self._raw()
        self.assertEqual(self._user_version(con), 99)
        self.assertEqual(self._schema(con), before)
        self.assertEqual(self._applied_or_empty(con), [])

    def test_newer_database_still_fails_on_second_attempt(self):
        self._build_legacy_db(99)
        for _ in range(2):
            with self.assertRaises(MigrationError):
                db.query_one("SELECT 1 AS n")
        con = self._raw()
        self.assertEqual(self._user_version(con), 99)
        self.assertEqual(self._applied_or_empty(con), [])


class IdempotencyTest(MigrationsTestCase):
    def test_second_start_is_noop(self):
        db.query_one("SELECT 1 AS n")
        db.reset_pool()
        with patch.object(db, "_init", wraps=db._init) as init, patch.object(
            migrations, "_run_migration", wraps=migrations._run_migration
        ) as run:
            db.query_one("SELECT 1 AS n")
        self.assertEqual(init.call_count, 0)
        self.assertEqual(run.call_count, 0)
        con = self._raw()
        self.assertEqual(self._versions(con), [2, 3, 4, 5, 6, 7, 8, 9, 10])
        self.assertEqual(self._user_version(con), 10)

    def test_apply_pending_twice_is_noop(self):
        db.query_one("SELECT 1 AS n")
        con = db.connect()
        self.addCleanup(con.close)
        self.assertEqual(migrations.apply_pending(con), [])
        self.assertEqual(self._versions(con), [2, 3, 4, 5, 6, 7, 8, 9, 10])


class FailingMigrationTest(MigrationsTestCase):
    def test_failing_migration_rolls_back_and_is_not_recorded(self):
        db.query_one("SELECT 1 AS n")

        def explode(con):
            con.execute("CREATE TABLE rollback_probe(x INTEGER)")
            con.execute(
                "INSERT INTO rollback_probe(x) VALUES(1)"
            )
            raise RuntimeError("boom")

        registry = list(migrations.MIGRATIONS) + [
            Migration(99, "explode", explode)
        ]
        con = db.connect()
        self.addCleanup(con.close)
        with self.assertRaises(MigrationError) as ctx:
            migrations.apply_pending(con, registry)

        message = str(ctx.exception)
        self.assertIn("99", message)
        self.assertIn("explode", message)
        self.assertEqual(ctx.exception.version, 99)
        self.assertEqual(ctx.exception.name, "explode")

        self.assertEqual(self._versions(con), [2, 3, 4, 5, 6, 7, 8, 9, 10])
        self.assertNotIn("rollback_probe", self._tables(con))
        self.assertEqual(self._user_version(con), 10)

    def test_failure_blocks_later_migrations(self):
        db.query_one("SELECT 1 AS n")
        executed: list[int] = []

        def bad(con):
            executed.append(99)
            raise RuntimeError("boom")

        def later(con):
            executed.append(100)
            con.execute("CREATE TABLE later_probe(x INTEGER)")

        registry = list(migrations.MIGRATIONS) + [
            Migration(99, "bad", bad),
            Migration(100, "later", later),
        ]
        con = db.connect()
        self.addCleanup(con.close)
        with self.assertRaises(MigrationError):
            migrations.apply_pending(con, registry)

        self.assertEqual(executed, [99])
        self.assertEqual(self._versions(con), [2, 3, 4, 5, 6, 7, 8, 9, 10])
        self.assertNotIn("later_probe", self._tables(con))


class OrderingTest(MigrationsTestCase):
    def test_pending_migrations_apply_in_ascending_order(self):
        order: list[int] = []

        def make(version: int):
            def up(con):
                order.append(version)
                con.execute(f"CREATE TABLE probe_{version}(x INTEGER)")
                con.execute(
                    "INSERT INTO probe_version_log(version) VALUES(?)",
                    (version,),
                )

            return up

        con = self._raw()
        con.execute("CREATE TABLE probe_version_log(version INTEGER)")
        con.commit()
        registry = [
            Migration(7, "seven", make(7)),
            Migration(3, "three", make(3)),
            Migration(5, "five", make(5)),
        ]
        self.assertEqual(migrations.apply_pending(con, registry), [3, 5, 7])
        self.assertEqual(order, [3, 5, 7])
        rows = [
            row[0]
            for row in con.execute(
                "SELECT version FROM probe_version_log ORDER BY rowid"
            )
        ]
        self.assertEqual(rows, [3, 5, 7])
        self.assertEqual(self._user_version(con), 7)
        self.assertEqual(self._versions(con), [3, 5, 7])

    def test_registry_order_does_not_matter(self):
        con = self._raw()
        registry = [
            Migration(20, "twenty", lambda c: c.execute("SELECT 1")),
            Migration(10, "ten", lambda c: c.execute("SELECT 1")),
        ]
        self.assertEqual(migrations.apply_pending(con, registry), [10, 20])
        self.assertEqual(self._user_version(con), 20)


class DownMigrationTest(MigrationsTestCase):
    def test_down_is_optional(self):
        baseline = migrations.MIGRATIONS[0]
        self.assertEqual(baseline.version, 2)
        self.assertIsNone(baseline.down)

    def test_down_migration_reverts_manually(self):
        db.query_one("SELECT 1 AS n")

        def up(con):
            con.execute("CREATE TABLE feature_probe(x INTEGER)")

        def down(con):
            con.execute("DROP TABLE feature_probe")

        registry = list(migrations.MIGRATIONS) + [
            Migration(99, "feature", up, down)
        ]
        con = db.connect()
        self.addCleanup(con.close)
        self.assertEqual(migrations.apply_pending(con, registry), [99])
        self.assertIn("feature_probe", self._tables(con))
        self.assertEqual(self._user_version(con), 99)

        self.assertEqual(migrations.revert(con, 99, registry), 99)
        self.assertNotIn("feature_probe", self._tables(con))
        self.assertEqual(self._versions(con), [2, 3, 4, 5, 6, 7, 8, 9, 10])
        self.assertEqual(self._user_version(con), 10)

    def test_revert_without_down_raises(self):
        db.query_one("SELECT 1 AS n")
        con = db.connect()
        self.addCleanup(con.close)
        with self.assertRaises(MigrationError) as ctx:
            migrations.revert(con, 2)
        self.assertEqual(ctx.exception.version, 2)
        self.assertIn("baseline", str(ctx.exception))
        self.assertEqual(self._versions(con), [2, 3, 4, 5, 6, 7, 8, 9, 10])


class FabricatedDirectLoginsMigrationTest(MigrationsTestCase, unittest.TestCase):
    """Миграция 6: фикстурные account_ref не должны уходить в Client-Login.

    ``account_ref`` подключения Direct провайдер получает как заголовок
    ``Client-Login``. Значения из fixture-файла ``auth/connections.json``
    логинами не были, поэтому live-чтение падало с Direct-ошибкой 8800
    «Объект не найден».
    """

    SEED = (
        ("conn-fab", "direct", "Директ — демо", "demo-direct-1"),
        ("conn-fab2", "direct", "Директ — чужой аккаунт", "other-direct-1"),
        ("conn-real", "direct", "Директ — агентство", "real-client-login"),
        ("conn-metrica", "metrica", "Метрика — демо", "123"),
    )

    def _seed(self, con: sqlite3.Connection) -> None:
        for connection_id, source, label, account_ref in self.SEED:
            con.execute(
                "INSERT INTO connections"
                "(connection_id,source,owner,label,account_ref,token_ref,full_access)"
                " VALUES(?,?,?,? ,?,'tok',0)",
                (connection_id, source, "owner-x", label, account_ref),
            )
        con.commit()

    def test_clears_fabricated_logins_and_keeps_real_ones(self):
        con = self._raw()
        without_six = [m for m in migrations.MIGRATIONS if m.version != 6]
        self.assertEqual(migrations.apply_pending(con, without_six), [2, 3, 4, 5, 7, 8, 9, 10])
        self._seed(con)

        self.assertEqual(migrations.apply_pending(con), [6])

        got = {
            row[0]: row[1]
            for row in con.execute(
                "SELECT connection_id, account_ref FROM connections"
            )
        }
        self.assertEqual(got["conn-fab"], "")
        self.assertEqual(got["conn-fab2"], "")
        # Реальный логин и не-Direct источник не трогаются.
        self.assertEqual(got["conn-real"], "real-client-login")
        self.assertEqual(got["conn-metrica"], "123")
        self.assertEqual(self._user_version(con), 10)

    def test_rerun_is_noop(self):
        con = self._raw()
        migrations.apply_pending(con)
        con.execute(
            "INSERT INTO connections"
            "(connection_id,source,owner,label,account_ref,token_ref,full_access)"
            " VALUES('conn-fab','direct','owner-x','demo','demo-direct-1','tok',0)"
        )
        con.commit()
        # Миграция уже применена: повторный вызов ничего не меняет.
        self.assertEqual(migrations.apply_pending(con), [])
        row = con.execute(
            "SELECT account_ref FROM connections WHERE connection_id='conn-fab'"
        ).fetchone()
        self.assertEqual(row[0], "demo-direct-1")


class IntentExpiresAtMigrationTest(MigrationsTestCase):
    def test_v7_adds_expires_at_and_backfills_legacy_active_intents(self):
        con = self._raw()
        without_seven = [m for m in migrations.MIGRATIONS if m.version != 7]
        self.assertEqual(migrations.apply_pending(con, without_seven), [2, 3, 4, 5, 6, 8, 9, 10])
        # legacy row without expires_at column value context: simulate pre-v7 rows
        con.execute(
            "INSERT INTO intents(intent_id,owner,action_id,connection_id,status,plan,summary_hash,created_at,updated_at,artifact)"
            " VALUES(?,?,?,?,?,?,?,?,?,NULL)",
            ("i-prepared", "o1", "reports.export_metrica_csv", "c1", "prepared",
             "{}", "h1", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
        )
        con.execute(
            "INSERT INTO intents(intent_id,owner,action_id,connection_id,status,plan,summary_hash,created_at,updated_at,artifact)"
            " VALUES(?,?,?,?,?,?,?,?,?,NULL)",
            ("i-confirmed", "o1", "reports.export_metrica_csv", "c1", "confirmed",
             "{}", "h2", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
        )
        con.execute(
            "INSERT INTO intents(intent_id,owner,action_id,connection_id,status,plan,summary_hash,created_at,updated_at,artifact)"
            " VALUES(?,?,?,?,?,?,?,?,?,'{}')",
            ("i-executed", "o1", "reports.export_metrica_csv", "c1", "executed",
             "{}", "h3", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
        )
        con.commit()

        self.assertEqual(migrations.apply_pending(con), [7])

        rows = {
            row["intent_id"]: dict(row)
            for row in con.execute("SELECT intent_id,status,expires_at FROM intents")
        }
        self.assertTrue(rows["i-prepared"]["expires_at"])  # backfilled to now (fail-closed)
        self.assertTrue(rows["i-confirmed"]["expires_at"])
        self.assertIsNone(rows["i-executed"]["expires_at"])

        # idempotent
        self.assertEqual(migrations.apply_pending(con), [])


class LegacyFixtureJsonTest(unittest.TestCase):
    """Источник фикстурных логинов: demo fixtures не содержат fabricated Client-Login."""

    def test_direct_rows_carry_no_fabricated_login(self):
        import json
        from pathlib import Path

        path = Path(__file__).resolve().parents[1] / "fixtures" / "demo_connections.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        direct = [c for c in data["connections"] if c["source"] == "direct"]
        self.assertTrue(direct, "в fixture-файле есть direct-подключения")
        for connection in direct:
            self.assertEqual(
                connection.get("account_ref", ""), "",
                f"{connection['connection_id']}: account_ref уходит в Client-Login",
            )


if __name__ == "__main__":
    unittest.main()
