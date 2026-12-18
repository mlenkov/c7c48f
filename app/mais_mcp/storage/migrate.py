"""CLI: apply pending SQLite migrations.

Usage:
    python -m mais_mcp.storage.migrate

The command is idempotent. It opens the configured database (MAIS_MCP_DB_PATH),
applies any pending migrations, and exits with code 0.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from storage.db import connect  # noqa: E402
from storage.migrations import applied_versions  # noqa: E402


def main() -> int:
    con = connect()
    try:
        user_version = con.execute("PRAGMA user_version").fetchone()[0]
        applied = applied_versions(con)
        latest = max(applied) if applied else 0
        print(
            f"mais_mcp.storage.migrate: ok user_version={user_version} "
            f"latest={latest} applied={len(applied)}"
        )
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    raise SystemExit(main())
