"""stdio-транспорт MCP: строка JSON-RPC на запрос."""

from __future__ import annotations

import json
import os
import sys

from mais_mcp.protocol import dispatch


def serve_stdio() -> None:
    if not os.environ.get("MAIS_MCP_API_TOKEN") or not os.environ.get("MAIS_MCP_OWNER"):
        sys.stderr.write("[mais-mcp] MAIS_MCP_API_TOKEN and MAIS_MCP_OWNER are required\n")
        raise SystemExit(2)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            sys.stdout.write(json.dumps(dispatch(None)) + "\n")
            sys.stdout.flush()
            continue
        response = dispatch(payload)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()
