"""ASGI HTTP transport for MCP (SDK v2 streamable HTTP).

Served by uvicorn behind nginx. Handles only /mcp.
Preserves MAIS-specific gates: extra_usage query check and request audit.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs

from auth.api_tokens import verify_info as verify_api_token_info
from billing import service as billing_service
from mais_mcp.audit import log_event
from mais_mcp.server import build_streamable_http_app

UNAUTHORIZED = {"error": {"code": "unauthenticated", "message": "Invalid or expired access token"}}
EXTRA_USAGE_DISABLED = {"error": {"code": "invalid_input", "message": "Extra usage is disabled."}}


def _truthy(value: Any) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _headers(scope: dict) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in scope.get("headers") or []:
        out[k.decode("latin1").lower()] = v.decode("latin1")
    return out


async def _read_body(receive) -> bytes:
    chunks: list[bytes] = []
    more = True
    while more:
        message = await receive()
        if message["type"] != "http.request":
            continue
        chunks.append(message.get("body") or b"")
        more = bool(message.get("more_body"))
    return b"".join(chunks)


async def _send_json(send, status: int, payload: dict, headers: list[tuple[bytes, bytes]] | None = None) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    raw_headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
    ]
    if headers:
        raw_headers.extend(headers)
    await send({"type": "http.response.start", "status": status, "headers": raw_headers})
    await send({"type": "http.response.body", "body": body})


def _token_info(headers: dict[str, str]) -> dict | None:
    auth = headers.get("authorization", "")
    if not auth.startswith("Bearer "):
        return None
    return verify_api_token_info(auth[7:])


_sdk_app = build_streamable_http_app()


async def app(scope, receive, send) -> None:
    if scope["type"] == "lifespan":
        # Delegate lifespan to SDK app so its session manager initializes.
        await _sdk_app(scope, receive, send)
        return

    if scope["type"] != "http":
        return

    path = scope.get("path", "")
    method = (scope.get("method") or "GET").upper()
    headers = _headers(scope)

    if path != "/mcp":
        await _send_json(send, 404, {"error": {"code": "not_found", "message": "Not found"}})
        return

    info = _token_info(headers)
    if not info:
        await _send_json(send, 401, UNAUTHORIZED, headers=[(b"www-authenticate", b"Bearer")])
        return

    query = parse_qs((scope.get("query_string") or b"").decode("latin1"))
    extra_usage = (query.get("extra_usage") or [""])[0]
    if _truthy(extra_usage) and not billing_service.extra_usage_allowed(info["owner"]):
        await _send_json(send, 400, EXTRA_USAGE_DISABLED)
        return

    # Audit (best-effort, method-level; SDK handles the actual MCP payload).
    log_event("mcp_request", owner=info["owner"], tool=method)

    # Delegate to SDK streamable HTTP transport.
    await _sdk_app(scope, receive, send)
