"""Точка входа: python -m mais_mcp [--transport stdio|http]."""

from __future__ import annotations

import argparse


def main() -> None:
    parser = argparse.ArgumentParser(prog="mais-mcp")
    parser.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18773)
    args = parser.parse_args()
    if args.transport == "http":
        from waitress import serve
        from webapp import create_app
        serve(create_app(), host=args.host, port=args.port, threads=16)
        return
    from mais_mcp.stdio import serve_stdio
    serve_stdio()


if __name__ == "__main__":
    main()
