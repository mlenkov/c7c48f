"""Restore-drill для Litestream/SQLite бэкапа (T-4.2 / ADR-11).

Negative-first:
- битая/неполная копия => drill падает (non-zero / exception), не "успех".
- integrity_check failure => drill падает.
- prod-mode без DSN/credentials при включённом бэкапе => явный fail-fast.

На origin/main этого модуля ещё нет, поэтому файл красный на parent (import).
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from storage import db
from scripts import backup_restore_drill as drill


def _make_db(path: Path) -> Path:
    old = os.environ.get("MAIS_MCP_DB_PATH")
    os.environ["MAIS_MCP_DB_PATH"] = str(path)
    try:
        db.reset_pool()
        con = db.connect()
        con.execute(
            "INSERT OR REPLACE INTO users(owner, login, status, created_at, updated_at) "
            "VALUES('u1','u1','active','2026-01-01','2026-01-01')"
        )
        con.execute(
            "INSERT OR REPLACE INTO connections("
            "connection_id, source, owner, label, account_ref, site_id, token_ref, full_access"
            ") VALUES('c1','metrika','u1','Metrika','acc',1,'ref',0)"
        )
        con.execute(
            "INSERT INTO usage_events(owner, at, action_id, source, units, cost_rub, outcome, request_id) "
            "VALUES('u1','2026-01-01T00:00:00+00:00','a1','metrika',1,0.0,'ok','r1')"
        )
        con.commit()
        con.close()
        db.reset_pool()
        return path
    finally:
        if old is None:
            os.environ.pop("MAIS_MCP_DB_PATH", None)
        else:
            os.environ["MAIS_MCP_DB_PATH"] = old
        db.reset_pool()


class BackupConfigTest(unittest.TestCase):
    def test_prod_default_enabled_missing_dsn_fails_fast(self):
        errors = drill.backup_config_errors({"MAIS_MCP_ENV": "prod"})
        self.assertTrue(errors)
        self.assertTrue(any("LITESTREAM_REPLICA_URL" in e for e in errors))

    def test_prod_missing_s3_credentials_fails_fast(self):
        errors = drill.backup_config_errors(
            {
                "MAIS_MCP_ENV": "production",
                "MAIS_MCP_BACKUP_ENABLED": "1",
                "LITESTREAM_REPLICA_URL": "s3://bucket/mais-mcp.sqlite3",
            }
        )
        self.assertTrue(any("LITESTREAM_ACCESS_KEY_ID" in e for e in errors))
        self.assertTrue(any("LITESTREAM_SECRET_ACCESS_KEY" in e for e in errors))

    def test_non_prod_default_disabled_no_error(self):
        self.assertEqual(drill.backup_config_errors({"MAIS_MCP_ENV": "dev"}), [])

    def test_enabled_with_file_replica_ok(self):
        errors = drill.backup_config_errors(
            {
                "MAIS_MCP_BACKUP_ENABLED": "true",
                "MAIS_MCP_ENV": "dev",
                "LITESTREAM_REPLICA_URL": "file:///var/backups/litestream",
            }
        )
        self.assertEqual(errors, [])


class RestoreDrillTest(unittest.TestCase):
    def test_drill_on_current_schema_copy_ok(self):
        with tempfile.TemporaryDirectory(prefix="t42-drill-") as td:
            source = _make_db(Path(td) / "source.sqlite3")
            result = drill.run_drill(source)
            self.assertTrue(result["ok"])
            self.assertEqual(result["integrity_check"], "ok")
            self.assertGreaterEqual(result["schema_migrations_count"], 1)
            self.assertEqual(result["counts"]["users"], 1)
            self.assertEqual(result["counts"]["connections"], 1)
            self.assertEqual(result["counts"]["usage_events"], 1)

    def test_broken_copy_fails(self):
        with tempfile.TemporaryDirectory(prefix="t42-drill-") as td:
            bad = Path(td) / "broken.sqlite3"
            bad.write_bytes(b"not-a-sqlite-db")
            with self.assertRaises(Exception):
                drill.run_drill(bad)

    def test_incomplete_copy_fails(self):
        with tempfile.TemporaryDirectory(prefix="t42-drill-") as td:
            source = _make_db(Path(td) / "source.sqlite3")
            raw = source.read_bytes()
            partial = Path(td) / "partial.sqlite3"
            partial.write_bytes(raw[: max(32, len(raw) // 4)])
            with self.assertRaises(Exception):
                drill.run_drill(partial)

    def test_integrity_check_failure_fails(self):
        with tempfile.TemporaryDirectory(prefix="t42-drill-") as td:
            # Создаём валидную БД, затем портим страницы данных, чтобы sqlite
            # открыл файл, но integrity_check сообщил об ошибке.
            source = _make_db(Path(td) / "source.sqlite3")
            data = bytearray(source.read_bytes())
            # Сохраняем заголовок (первые 100 байт), портим большую часть страниц.
            start = 100
            end = max(start + 1, len(data) - 64)
            for i in range(start, end):
                data[i] = (data[i] ^ 0xA5) & 0xFF
            corrupt = Path(td) / "corrupt.sqlite3"
            corrupt.write_bytes(data)
            with self.assertRaises(Exception):
                drill.validate_db(corrupt)

    def test_missing_required_table_fails(self):
        with tempfile.TemporaryDirectory(prefix="t42-drill-") as td:
            path = Path(td) / "missing.sqlite3"
            con = sqlite3.connect(path)
            con.execute("CREATE TABLE schema_migrations(version INTEGER)")
            con.execute("INSERT INTO schema_migrations(version) VALUES(1)")
            con.commit()
            con.close()
            with self.assertRaises(Exception) as ctx:
                drill.validate_db(path)
            self.assertIn("missing required tables", str(ctx.exception))

    def test_cli_nonzero_on_broken_copy(self):
        with tempfile.TemporaryDirectory(prefix="t42-drill-") as td:
            bad = Path(td) / "broken.sqlite3"
            bad.write_bytes(b"broken")
            proc = subprocess.run(
                [sys.executable, "scripts/backup_restore_drill.py", "--source", str(bad)],
                cwd=Path(__file__).resolve().parents[1],
                capture_output=True,
                text=True,
                env={**os.environ, "MAIS_MCP_BACKUP_ENABLED": "0"},
            )
            self.assertNotEqual(proc.returncode, 0)
            combined = (proc.stdout or "") + (proc.stderr or "")
            self.assertIn("FAIL", combined)

    def test_cli_check_config_prod_missing_dsn_fails_fast(self):
        proc = subprocess.run(
            [sys.executable, "scripts/backup_restore_drill.py", "--check-config"],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            env={**os.environ, "MAIS_MCP_ENV": "prod", "MAIS_MCP_BACKUP_ENABLED": "", "LITESTREAM_REPLICA_URL": ""},
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("LITESTREAM_REPLICA_URL", proc.stderr + proc.stdout)

    def test_cli_check_config_non_prod_default_ok(self):
        env = {**os.environ}
        env.pop("MAIS_MCP_BACKUP_ENABLED", None)
        env["MAIS_MCP_ENV"] = "dev"
        env.pop("LITESTREAM_REPLICA_URL", None)
        proc = subprocess.run(
            [sys.executable, "scripts/backup_restore_drill.py", "--check-config"],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
