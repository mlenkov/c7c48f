#!/usr/bin/env python3
"""Restore-drill для SQLite MAIS MCP.

Проверяет, что резервная копия БД реально пригодна к восстановлению:
  1. копирует/восстанавливает БД во временный путь (sqlite backup API);
  2. выполняет PRAGMA integrity_check;
  3. проверяет наличие ключевых таблиц и schema_migrations;
  4. снимает контрольные счётчики (users/connections/usage_events).

Любая ошибка => ненулевой код выхода (не «тихий успех»).

Также умеет проверять конфигурацию бэкапа (--check-config): в prod-режиме
при включённом бэкапе отсутствие DSN/credentials даёт явный fail-fast.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Mapping

REQUIRED_TABLES = ("users", "connections", "usage_events", "schema_migrations")
CONTROL_COUNT_TABLES = ("users", "connections", "usage_events")
PROD_ENVS = {"prod", "production"}
TRUE_VALUES = {"1", "true", "yes", "on"}
FALSE_VALUES = {"0", "false", "no", "off"}


def _is_prod(env: Mapping[str, str]) -> bool:
    return (env.get("MAIS_MCP_ENV") or "").strip().lower() in PROD_ENVS


def backup_enabled(env: Mapping[str, str]) -> bool:
    raw = env.get("MAIS_MCP_BACKUP_ENABLED")
    if raw is None or not str(raw).strip():
        # Default: on in prod, off otherwise.
        return _is_prod(env)
    value = str(raw).strip().lower()
    if value in TRUE_VALUES:
        return True
    if value in FALSE_VALUES:
        return False
    raise ValueError(
        "MAIS_MCP_BACKUP_ENABLED must be one of "
        f"{sorted(TRUE_VALUES | FALSE_VALUES)} or empty"
    )


def backup_config_errors(env: Mapping[str, str]) -> list[str]:
    """Return configuration errors for backup/replication.

    Prod-mode without required DSN/credentials => explicit fail-fast error.
    When backup is disabled, config is not required.
    """
    try:
        enabled = backup_enabled(env)
    except ValueError as exc:
        return [str(exc)]

    if not enabled:
        return []

    errors: list[str] = []
    dsn = (env.get("LITESTREAM_REPLICA_URL") or "").strip()
    access_key = (env.get("LITESTREAM_ACCESS_KEY_ID") or env.get("AWS_ACCESS_KEY_ID") or "").strip()
    secret_key = (
        env.get("LITESTREAM_SECRET_ACCESS_KEY") or env.get("AWS_SECRET_ACCESS_KEY") or ""
    ).strip()

    if not dsn:
        errors.append(
            "LITESTREAM_REPLICA_URL is required when MAIS_MCP_BACKUP_ENABLED is enabled"
        )
    if dsn.startswith("s3://"):
        if not access_key:
            errors.append(
                "LITESTREAM_ACCESS_KEY_ID (or AWS_ACCESS_KEY_ID) is required for s3 replica"
            )
        if not secret_key:
            errors.append(
                "LITESTREAM_SECRET_ACCESS_KEY (or AWS_SECRET_ACCESS_KEY) is required for s3 replica"
            )

    # Explicit fail-fast in prod mode on missing required DSN/credentials.
    # (Errors are also errors in non-prod when backup is explicitly enabled,
    # but the task requires prod fail-fast; we keep it strict to avoid silent no-backup.)
    return errors


def _qident(name: str) -> str:
    if not name.replace("_", "").isalnum():
        raise ValueError(f"unsafe identifier: {name!r}")
    return name


def _table_exists(con: sqlite3.Connection, table: str) -> bool:
    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
        (table,),
    ).fetchone()
    return row is not None


def _count(con: sqlite3.Connection, table: str) -> int:
    name = _qident(table)
    row = con.execute(f"SELECT COUNT(*) FROM {name}").fetchone()  # noqa: S608 - validated identifier
    if row is None:
        raise RuntimeError(f"COUNT(*) returned no row for {table}")
    return int(row[0])


def validate_db(path: Path) -> dict:
    """Validate a restored SQLite DB copy. Raises RuntimeError on failure."""
    if not path.exists():
        raise RuntimeError(f"restored db not found: {path}")
    if path.stat().st_size <= 0:
        raise RuntimeError(f"restored db is empty: {path}")

    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        integrity = con.execute("PRAGMA integrity_check;").fetchone()
        if not integrity or integrity[0] != "ok":
            detail = integrity[0] if integrity else "<no result>"
            raise RuntimeError(f"integrity_check failed: {detail}")

        missing = [t for t in REQUIRED_TABLES if not _table_exists(con, t)]
        if missing:
            raise RuntimeError(f"missing required tables: {', '.join(missing)}")

        migrations_count = _count(con, "schema_migrations")
        if migrations_count <= 0:
            raise RuntimeError("schema_migrations is empty")

        counts = {table: _count(con, table) for table in CONTROL_COUNT_TABLES}
        # Control counts must be readable non-negative integers (COUNT(*) guarantees).
        for table, value in counts.items():
            if value < 0:
                raise RuntimeError(f"negative count for {table}: {value}")

        return {
            "ok": True,
            "path": str(path),
            "integrity_check": "ok",
            "schema_migrations_count": migrations_count,
            "counts": counts,
        }
    finally:
        con.close()


def restore_to_temp(source: Path, temp_dir: Path) -> Path:
    """Create a consistent SQLite copy in temp_dir.

    Uses sqlite backup API so WAL DBs are copied safely.
    """
    if not source.exists():
        raise RuntimeError(f"source db not found: {source}")
    if source.stat().st_size <= 0:
        raise RuntimeError(f"source db is empty: {source}")

    target = temp_dir / "restore-drill.sqlite3"
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(str(target))
        try:
            src.backup(dst)
            dst.commit()
        finally:
            dst.close()
    finally:
        src.close()

    # Ensure sidecar files are not needed for the copy.
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(target) + suffix)
        if sidecar.exists():
            sidecar.unlink()
    return target


def run_drill(source: Path) -> dict:
    with tempfile.TemporaryDirectory(prefix="mais-mcp-restore-drill-") as td:
        temp_dir = Path(td)
        restored = restore_to_temp(source, temp_dir)
        result = validate_db(restored)
        result["source"] = str(source)
        result["restored_to"] = str(restored)
        return result


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="MAIS MCP SQLite backup restore-drill")
    p.add_argument(
        "--source",
        default=os.environ.get("MAIS_MCP_DB_PATH", "runs/mais-mcp.sqlite3"),
        help="Source SQLite DB path (default: $MAIS_MCP_DB_PATH or runs/mais-mcp.sqlite3)",
    )
    p.add_argument(
        "--check-config",
        action="store_true",
        help="Only validate backup/litestream env config; do not touch DB",
    )
    p.add_argument("--json", action="store_true", help="Emit JSON result")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    env = os.environ

    if args.check_config:
        errors = backup_config_errors(env)
        if errors:
            for err in errors:
                print(f"ERROR: {err}", file=sys.stderr)
            print("backup config: FAIL", file=sys.stderr)
            return 2
        print("backup config: OK")
        return 0

    # Missing DSN/credentials when backup is enabled is an explicit fail-fast
    # (prod default is enabled, so prod without config cannot silently skip backup).
    errors = backup_config_errors(env)
    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        print("backup config: FAIL", file=sys.stderr)
        return 2

    source = Path(args.source)
    try:
        result = run_drill(source)
    except Exception as exc:
        print(f"restore-drill: FAIL: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        counts = result["counts"]
        print("restore-drill: OK")
        print(f"  source: {result['source']}")
        print(f"  restored_to: {result['restored_to']}")
        print(f"  integrity_check: {result['integrity_check']}")
        print(f"  schema_migrations: {result['schema_migrations_count']}")
        for table in CONTROL_COUNT_TABLES:
            print(f"  count {table}: {counts[table]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
