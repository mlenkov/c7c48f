#!/usr/bin/env python3
"""Deterministic concurrency smoke for MAIS MCP (in-process, fixture backend).

Runs a fixed burst of MCP calls against the local handlers/protocol without
real network: 30 parallel ``tools/list`` + 10 parallel ``execute_action`` read
on the fixture backend. Outputs a JSON (and optional CSV) summary with latency
percentiles and error rate; exits non-zero on any 5xx/traceback/deadlock.

This is a measurement/smoke tool, not a production load test. The default run
uses an isolated temporary SQLite DB and restores process environment/state.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import sys
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from auth.secrets import generate_key  # noqa: E402
from auth.store import STORE  # noqa: E402
from mais_mcp import handlers, protocol, ratelimit  # noqa: E402
from storage import cabinet  # noqa: E402
from storage import db as db_module  # noqa: E402
from storage import writer as telemetry_writer  # noqa: E402

ENV_KEYS = (
    "MAIS_MCP_DB_PATH",
    "MAIS_MCP_SKIP_LEGACY",
    "MAIS_MCP_PROVIDER_BACKEND",
    "MAIS_MCP_TOKEN_ENCRYPTION_KEY",
    "MAIS_MCP_LIVE_SOURCES",
    "MAIS_MCP_WRITE_ENABLED",
    "MAIS_MCP_BILLING_ENABLED",
    "MAIS_MCP_DAILY_REQUESTS",
    "MAIS_MCP_WEEKLY_REQUESTS",
    "MAIS_MCP_MONTHLY_REQUESTS",
    "MAIS_MCP_DAILY_UNITS_WORDSTAT",
    "MAIS_MCP_DAILY_COST_RUB",
    "MAIS_MCP_TELEMETRY_ASYNC",
)
_HIGH_LIMIT = "10000000"


def _percentile(values: list[float], pct: int) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    rank = (pct / 100.0) * (len(ordered) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return float(ordered[lo])
    weight = rank - lo
    return float(ordered[lo] * (1 - weight) + ordered[hi] * weight)


def _apply_environment(db_path: Path) -> None:
    os.environ["MAIS_MCP_DB_PATH"] = str(db_path)
    os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
    os.environ["MAIS_MCP_PROVIDER_BACKEND"] = "fixture"
    os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
    os.environ["MAIS_MCP_LIVE_SOURCES"] = ""
    os.environ["MAIS_MCP_WRITE_ENABLED"] = "false"
    os.environ["MAIS_MCP_BILLING_ENABLED"] = "false"
    for name in (
        "MAIS_MCP_DAILY_REQUESTS",
        "MAIS_MCP_WEEKLY_REQUESTS",
        "MAIS_MCP_MONTHLY_REQUESTS",
        "MAIS_MCP_DAILY_UNITS_WORDSTAT",
    ):
        os.environ[name] = _HIGH_LIMIT
    os.environ["MAIS_MCP_DAILY_COST_RUB"] = "0"


def _prepare_owner(owner: str = "smoke-owner") -> tuple[str, str]:
    connection_id = cabinet.add_connection(
        owner, "direct", "smoke-direct", {"login": owner, "token": ""}
    )
    STORE.mark_knowledge(owner, "direct.campaigns.list")
    return owner, connection_id


def _classify_protocol_response(response: Any) -> dict[str, Any]:
    """Classify a JSON-RPC/protocol response into smoke categories."""
    if not isinstance(response, dict):
        return {"ok": False, "kind": "invalid_response", "is_5xx": True, "is_rate_limited": False}
    if "error" in response:
        err = response.get("error") or {}
        code = err.get("code")
        # -32603 is our internal-error mapping (treat as 5xx-equivalent).
        is_5xx = code == -32603
        return {
            "ok": False,
            "kind": f"rpc_error:{code}",
            "is_5xx": is_5xx,
            "is_rate_limited": False,
            "error_code": code,
        }
    result = response.get("result")
    if isinstance(result, dict) and result.get("isError"):
        structured = result.get("structuredContent") or {}
        err = structured.get("error") or {}
        code = str(err.get("code") or "tool_error")
        details = err.get("details") or {}
        window = details.get("window")
        is_rate_limited = code == "quota_exceeded" and window == "second"
        # Tool errors are predictable contract errors, not 5xx/tracebacks.
        return {
            "ok": False,
            "kind": code,
            "is_5xx": False,
            "is_rate_limited": is_rate_limited,
            "error_code": code,
            "window": window,
        }
    return {"ok": True, "kind": "ok", "is_5xx": False, "is_rate_limited": False}


def _call_tools_list(owner: str) -> dict[str, Any]:
    return protocol.dispatch(
        {"jsonrpc": "2.0", "id": "smoke-list", "method": "tools/list", "params": {}},
        owner=owner,
    )


def _call_execute_read(owner: str, connection_id: str) -> dict[str, Any]:
    return protocol.dispatch(
        {
            "jsonrpc": "2.0",
            "id": "smoke-read",
            "method": "tools/call",
            "params": {
                "name": "execute_action",
                "arguments": {
                    "action_id": "direct.campaigns.list",
                    "mode": "read",
                    "connection_id": connection_id,
                    "input": {"FieldNames": ["Id", "Name"], "Page": {"Limit": 1}},
                },
            },
        },
        owner=owner,
    )


def _run_one(name: str, fn: Callable[[], Any]) -> dict[str, Any]:
    started = time.monotonic()
    row: dict[str, Any] = {"name": name, "ok": False, "kind": "unknown", "is_5xx": False, "is_rate_limited": False}
    try:
        response = fn()
        row.update(_classify_protocol_response(response))
    except Exception as exc:  # noqa: BLE001 - smoke must report traceback as failure
        row.update(
            {
                "ok": False,
                "kind": type(exc).__name__,
                "is_5xx": True,
                "is_rate_limited": False,
                "error": f"{type(exc).__name__}: {exc}",
                "traceback": traceback.format_exc(limit=5),
            }
        )
    row["latency_ms"] = round((time.monotonic() - started) * 1000, 3)
    return row


def _run_concurrent(name: str, count: int, fn: Callable[[], Any], timeout_s: float) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if count <= 0:
        return rows
    with ThreadPoolExecutor(max_workers=count) as pool:
        futures = [pool.submit(_run_one, name, fn) for _ in range(count)]
        done, pending = [], []
        # Collect with an overall deadline to detect deadlocks/hangs.
        deadline = time.monotonic() + timeout_s
        for future in futures:
            remaining = max(0.1, deadline - time.monotonic())
            try:
                rows.append(future.result(timeout=remaining))
            except FuturesTimeout:
                future.cancel()
                rows.append(
                    {
                        "name": name,
                        "ok": False,
                        "kind": "timeout_deadlock",
                        "is_5xx": True,
                        "is_rate_limited": False,
                        "latency_ms": round(timeout_s * 1000, 3),
                        "error": f"request did not complete within {timeout_s}s",
                    }
                )
            except Exception as exc:  # noqa: BLE001
                rows.append(
                    {
                        "name": name,
                        "ok": False,
                        "kind": type(exc).__name__,
                        "is_5xx": True,
                        "is_rate_limited": False,
                        "latency_ms": None,
                        "error": f"{type(exc).__name__}: {exc}",
                        "traceback": traceback.format_exc(limit=5),
                    }
                )
    return rows


def _summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    latencies = [float(r["latency_ms"]) for r in rows if r.get("latency_ms") is not None]
    errors = [r for r in rows if not r.get("ok")]
    rate_limited = [r for r in rows if r.get("is_rate_limited")]
    server_errors = [r for r in rows if r.get("is_5xx") or r.get("traceback")]
    return {
        "total": len(rows),
        "ok": len(rows) - len(errors),
        "errors": len(errors),
        "error_rate": (len(errors) / len(rows)) if rows else 0.0,
        "rate_limited": len(rate_limited),
        "server_errors_5xx_or_traceback": len(server_errors),
        "latency_ms": {
            "p50": round(_percentile(latencies, 50), 3),
            "p95": round(_percentile(latencies, 95), 3),
            "max": round(max(latencies), 3) if latencies else 0.0,
        },
    }


def _install_provider_delay(delay_s: float):
    """Inject artificial delay into fixture provider calls (test hook)."""
    if delay_s <= 0:
        return None
    original = handlers.call_provider

    def slowed(action, arguments, connection=None):
        time.sleep(delay_s)
        return original(action, arguments, connection)

    handlers.call_provider = slowed  # type: ignore[assignment]
    return original


def run_smoke(
    *,
    tools_list_n: int = 30,
    execute_read_n: int = 10,
    timeout_s: float = 15.0,
    rate_limit_per_second: int = 1000,
    provider_delay_s: float = 0.0,
    db_path: Path | None = None,
    keep_db: bool = False,
) -> dict[str, Any]:
    """Run deterministic concurrency smoke and return a JSON-serializable report."""
    if tools_list_n < 0 or execute_read_n < 0:
        raise ValueError("counts must be non-negative")
    if timeout_s <= 0:
        raise ValueError("timeout_s must be positive")

    temp_db = None
    db = db_path
    if db is None:
        fd, name = tempfile.mkstemp(prefix="mais-mcp-smoke-", suffix=".db")
        os.close(fd)
        db = Path(name)
        temp_db = db

    saved_env = {key: os.environ.get(key) for key in ENV_KEYS}
    saved_limiter = ratelimit.LIMITER
    saved_protocol_limiter = protocol.LIMITER
    original_call_provider = None
    report: dict[str, Any]
    try:
        _apply_environment(db)
        telemetry_writer.shutdown()
        db_module.reset_pool()
        limiter = ratelimit.OwnerRateLimiter(limit=rate_limit_per_second, window=1.0)
        ratelimit.LIMITER = limiter
        protocol.LIMITER = limiter
        original_call_provider = _install_provider_delay(provider_delay_s)

        owner, connection_id = _prepare_owner()

        tools_rows = _run_concurrent(
            "tools_list", tools_list_n, lambda: _call_tools_list(owner), timeout_s
        )
        exec_rows = _run_concurrent(
            "execute_action_read",
            execute_read_n,
            lambda: _call_execute_read(owner, connection_id),
            timeout_s,
        )
        all_rows = tools_rows + exec_rows
        summary = _summarize(all_rows)
        by_kind: dict[str, int] = {}
        for row in all_rows:
            by_kind[row.get("kind", "unknown")] = by_kind.get(row.get("kind", "unknown"), 0) + 1
        report = {
            "ok": summary["server_errors_5xx_or_traceback"] == 0 and all(
                r.get("kind") != "timeout_deadlock" for r in all_rows
            ),
            "config": {
                "tools_list_n": tools_list_n,
                "execute_read_n": execute_read_n,
                "timeout_s": timeout_s,
                "rate_limit_per_second": rate_limit_per_second,
                "provider_delay_s": provider_delay_s,
                "backend": "fixture",
            },
            "summary": summary,
            "by_kind": by_kind,
            "bursts": {
                "tools_list": _summarize(tools_rows),
                "execute_action_read": _summarize(exec_rows),
            },
            "results": all_rows,
        }
        return report
    finally:
        if original_call_provider is not None:
            handlers.call_provider = original_call_provider  # type: ignore[assignment]
        try:
            telemetry_writer.shutdown()
        finally:
            try:
                db_module.reset_pool()
            finally:
                for key, value in saved_env.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value
        ratelimit.LIMITER = saved_limiter
        protocol.LIMITER = saved_protocol_limiter
        if temp_db is not None and not keep_db:
            for suffix in ("", "-wal", "-shm"):
                try:
                    Path(str(temp_db) + suffix).unlink(missing_ok=True)
                except OSError:
                    pass


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    fieldnames = ["name", "ok", "kind", "is_5xx", "is_rate_limited", "latency_ms", "error"]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Deterministic concurrency smoke (fixture, in-process)")
    parser.add_argument("--tools-list", type=int, default=30, help="parallel tools/list calls")
    parser.add_argument("--execute-read", type=int, default=10, help="parallel execute_action read calls")
    parser.add_argument("--timeout-s", type=float, default=15.0, help="per-burst completion timeout")
    parser.add_argument("--rate-limit", type=int, default=1000, help="in-process owner rate limit for smoke")
    parser.add_argument("--provider-delay-s", type=float, default=0.0, help="artificial provider delay (seconds)")
    parser.add_argument("--json-out", default="", help="write JSON report to this path")
    parser.add_argument("--csv-out", default="", help="write per-request CSV to this path")
    parser.add_argument("--db", default="", help="optional temp DB path (default: auto temp)")
    parser.add_argument("--keep-db", action="store_true", help="keep temp DB")
    args = parser.parse_args(argv)

    db_path = Path(args.db).resolve() if args.db else None
    report = run_smoke(
        tools_list_n=args.tools_list,
        execute_read_n=args.execute_read,
        timeout_s=args.timeout_s,
        rate_limit_per_second=args.rate_limit,
        provider_delay_s=args.provider_delay_s,
        db_path=db_path,
        keep_db=args.keep_db,
    )
    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.csv_out:
        _write_csv(Path(args.csv_out), report.get("results") or [])

    # Human-readable JSON to stdout.
    print(json.dumps({k: v for k, v in report.items() if k != "results"}, ensure_ascii=False, indent=2))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
