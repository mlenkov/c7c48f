"""ASGI HTTP transport for MCP (JSON-RPC over HTTP).

Served by uvicorn behind nginx. Handles only /mcp (POST/DELETE).
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs

from auth.api_tokens import verify_info as verify_api_token_info
from billing import service as billing_service
from mais_mcp.audit import log_event
from mais_mcp.protocol import dispatch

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


async def _send_empty(send, status: int, headers: list[tuple[bytes, bytes]] | None = None) -> None:
    raw_headers = [(b"content-length", b"0")]
    if headers:
        raw_headers.extend(headers)
    await send({"type": "http.response.start", "status": status, "headers": raw_headers})
    await send({"type": "http.response.body", "body": b""})


async def _send_sse(send, payload: dict) -> None:
    data = json.dumps(payload, ensure_ascii=False)
    body = f"event: message\ndata: {data}\n\n".encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [
                (b"content-type", b"text/event-stream"),
                (b"cache-control", b"no-cache"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def _token_info(headers: dict[str, str]) -> dict | None:
    auth = headers.get("authorization", "")
    if not auth.startswith("Bearer "):
        return None
    return verify_api_token_info(auth[7:])


async def app(scope, receive, send) -> None:
    if scope["type"] == "lifespan":
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return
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
        await _send_json(
            send,
            401,
            UNAUTHORIZED,
            headers=[(b"www-authenticate", b"Bearer")],
        )
        return

    if method == "DELETE":
        await _send_empty(send, 204)
        return

    if method != "POST":
        await _send_json(send, 405, {"error": {"code": "method_not_allowed", "message": "Method not allowed"}})
        return

    query = parse_qs((scope.get("query_string") or b"").decode("latin1"))
    extra_usage = (query.get("extra_usage") or [""])[0]
    if _truthy(extra_usage) and not billing_service.extra_usage_allowed(info["owner"]):
        await _send_json(send, 400, EXTRA_USAGE_DISABLED)
        return

    accept = headers.get("accept", "")
    if accept and "application/json" not in accept and "text/event-stream" not in accept:
        await _send_json(send, 406, {"error": {"code": "not_acceptable", "message": "Unsupported Accept"}})
        return

    raw = await _read_body(receive)
    try:
        payload = json.loads(raw.decode("utf-8") or "null")
    except (UnicodeDecodeError, json.JSONDecodeError):
        payload = None
    if not isinstance(payload, dict):
        await _send_json(send, 400, {"error": {"code": "parse_error", "message": "Invalid JSON"}})
        return

    log_event("mcp_request", owner=info["owner"], tool=str(payload.get("method")))
    response = dispatch(payload, owner=info["owner"], token_scope=info.get("scope"))
    if response is None:
        await _send_empty(send, 202)
        return

    if "text/event-stream" in accept and "application/json" not in accept:
        await _send_sse(send, response)
        return

    await _send_json(send, 200, response)
