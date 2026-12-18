"""Streamable HTTP MCP endpoint."""

from __future__ import annotations

import json

from flask import Blueprint, Response, jsonify, request

from auth.api_tokens import verify_info as verify_api_token_info
from billing import service as billing_service
from mais_mcp.audit import log_event
from mais_mcp.protocol import dispatch
from webapp.extensions import csrf

bp = Blueprint("mcp", __name__)
csrf.exempt(bp)

UNAUTHORIZED = {"error": {"code": "unauthenticated", "message": "Invalid or expired access token"}}
EXTRA_USAGE_DISABLED = {
    "error": {"code": "invalid_input", "message": "Extra usage is disabled."}
}


def _truthy(value) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _token_info() -> dict | None:
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        return None
    return verify_api_token_info(header[7:])


def _owner() -> str | None:
    info = _token_info()
    return info["owner"] if info else None


@bp.post("/mcp")
def rpc():
    info = _token_info()
    if not info:
        return jsonify(UNAUTHORIZED), 401, {"WWW-Authenticate": "Bearer"}
    owner = info["owner"]
    # Extra Usage не принимается и из query: флаг нельзя обойти сменой места.
    if _truthy(request.args.get("extra_usage")) and not billing_service.extra_usage_allowed(
        owner
    ):
        return jsonify(EXTRA_USAGE_DISABLED), 400
    accept = request.headers.get("Accept", "")
    if accept and "application/json" not in accept and "text/event-stream" not in accept:
        return jsonify({"error": {"code": "not_acceptable", "message": "Unsupported Accept"}}), 406
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": {"code": "parse_error", "message": "Invalid JSON"}}), 400
    log_event("mcp_request", owner=owner, tool=str(payload.get("method")))
    response = dispatch(payload, owner=owner, token_scope=info.get("scope"))
    if response is None:
        return "", 202
    if "text/event-stream" in accept and "application/json" not in accept:
        body = "event: message\ndata: " + json.dumps(response, ensure_ascii=False) + "\n\n"
        return Response(body, mimetype="text/event-stream",
                        headers={"Cache-Control": "no-cache"})
    return jsonify(response)


@bp.delete("/mcp")
def terminate():
    if not _token_info():
        return jsonify(UNAUTHORIZED), 401
    return "", 204
