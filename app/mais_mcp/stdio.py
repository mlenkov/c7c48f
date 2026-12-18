"""stdio-транспорт MCP (SDK v2)."""

from __future__ import annotations

import os
import sys

from mais_mcp.server import mcp, run_stdio as _run_stdio


def serve_stdio() -> None:
    if not os.environ.get("MAIS_MCP_API_TOKEN") or not os.environ.get("MAIS_MCP_OWNER"):
        sys.stderr.write("[mais-mcp] MAIS_MCP_API_TOKEN and MAIS_MCP_OWNER are required\n")
        raise SystemExit(2)
    _run_stdio(mcp)
