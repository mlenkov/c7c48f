"""MCPServer (official SDK v2) with 4 tools mirroring the Atlas contract.

This module is the SDK-v2 surface. Legacy ``protocol.dispatch`` remains as a
compatibility shim for existing tests; the tools here delegate to the same
handlers so structuredContent stays byte-compatible.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.context import ServerRequestContext
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent

from auth.api_tokens import verify_info as verify_api_token_info
from mais_mcp.errors import ToolError
from mais_mcp.handlers import HANDLERS
from mais_mcp.protocol import summarize_payload
from mais_mcp.ratelimit import LIMITER
from mais_mcp.validators import validate_tool_input

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Pydantic input models (mirror TOOL_DEFINITIONS in tools.py)
# ---------------------------------------------------------------------------

class ListIntegrationsInput(BaseModel):
    """Optional pagination and context flags."""

    model_config = ConfigDict(extra="forbid")

    limit: int | None = Field(default=None, ge=1, le=100)
    cursor: str | None = Field(default=None, max_length=256)
    include_context: bool | None = None
    connection_offset: int | None = Field(
        default=None,
        ge=0,
        description="Offset within each integration’s active connections.",
    )


class SearchActionsInput(BaseModel):
    """Поисковый запрос и фильтры."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=128)
    integration_id: str | None = Field(default=None, max_length=64)
    tags: list[str] | None = Field(default=None, max_length=16)
    limit: int | None = Field(default=None, ge=1, le=50)
    cursor: str | None = Field(default=None, max_length=256)


class GetActionKnowledgeInput(BaseModel):
    """Идентификатор действия из search_actions."""

    model_config = ConfigDict(extra="forbid")

    action_id: str = Field(min_length=3, max_length=128)


class ConfirmationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["agent_chat_confirmed"]
    confirmed: Literal[True]
    summary_hash: str = Field(min_length=64, max_length=64, pattern="^[0-9a-f]{64}$")


class ExecuteActionInput(BaseModel):
    """Параметры зависят от mode; лишние поля отвергаются."""

    model_config = ConfigDict(extra="forbid")

    action_id: str = Field(min_length=3, max_length=128)
    connection_id: str | None = Field(default=None, min_length=36, max_length=36)
    correlation_id: str | None = Field(default=None, min_length=1, max_length=128)
    mode: Literal["read", "prepare", "execute", "status", "reconcile"]
    input: dict[str, Any] | None = None
    idempotency_key: str | None = Field(default=None, min_length=36, max_length=36)
    intent_id: str | None = Field(default=None, min_length=36, max_length=36)
    confirmation: ConfirmationInput | None = None


# ---------------------------------------------------------------------------
# Auth (SDK TokenVerifier)
# ---------------------------------------------------------------------------

class MaisTokenVerifier(TokenVerifier):
    """Verify MAIS bearer tokens against existing api_tokens/agent_tokens + env."""

    async def verify_token(self, token: str) -> AccessToken | None:
        info = verify_api_token_info(token)
        if not info:
            return None
        owner = str(info.get("owner") or "")
        scope = str(info.get("scope") or "")
        if not owner:
            return None
        return AccessToken(
            token=token,
            client_id=owner,
            scopes=[scope] if scope else [],
            # subject carries owner for unambiguous identity
            subject=owner,
        )


def _owner_from_access_token() -> tuple[str | None, str | None]:
    """Return (owner, scope) from SDK auth context or env fallback (stdio)."""
    try:
        from mcp.server.auth.middleware.auth_context import get_access_token

        token = get_access_token()
    except Exception:
        token = None
    if token is not None:
        owner = token.subject or token.client_id or None
        scope = token.scopes[0] if token.scopes else None
        return owner, scope
    # stdio / legacy: env fallback
    return os.environ.get("MAIS_MCP_OWNER") or None, None


# ---------------------------------------------------------------------------
# Middleware (SDK ServerMiddleware protocol)
# ---------------------------------------------------------------------------

class RateLimitMiddleware:
    """Rate-limit execute_action per owner (same policy as legacy protocol)."""

    async def __call__(self, ctx: ServerRequestContext[Any, Any], call_next):
        if ctx.method == "tools/call":
            params = ctx.params if isinstance(ctx.params, dict) else {}
            name = params.get("name")
            arguments = params.get("arguments")
            if name == "execute_action":
                owner, _scope = _owner_from_access_token()
                # For unauthenticated stdio, env owner is used; if missing, let handler fail.
                if owner:
                    LIMITER.check(owner)
        return await call_next(ctx)


class OriginCheckMiddleware:
    """Reject requests with an Origin header that is not allowed.

    For HTTP transports the Starlette Request is available on ctx.request.
    For stdio (no request) this is a no-op.
    """

    def __init__(self, allowed_origins: list[str] | None = None):
        env = os.environ.get("MAIS_MCP_ALLOWED_ORIGINS", "")
        env_origins = [o.strip() for o in env.split(",") if o.strip()]
        # Default: allow localhost/127.0.0.1 origins; deny other cross-origin requests.
        # Configure MAIS_MCP_ALLOWED_ORIGINS for production browser clients.
        self.allowed_origins = list(allowed_origins or env_origins or [
            "http://localhost",
            "http://127.0.0.1",
            "https://localhost",
            "https://127.0.0.1",
        ])

    async def __call__(self, ctx: ServerRequestContext[Any, Any], call_next):
        req = ctx.request
        if req is not None:
            origin = None
            # Starlette Request exposes .headers
            headers = getattr(req, "headers", None)
            if headers is not None:
                origin = headers.get("origin")
            if origin and self.allowed_origins and origin not in self.allowed_origins:
                # Raising MCPError would be ideal, but to avoid tight coupling to
                # SDK internals we return a tool/protocol style error via exception.
                from mcp.shared.exceptions import McpError
                from mcp.types import ErrorData, INVALID_REQUEST

                raise McpError(ErrorData(code=INVALID_REQUEST, message="Origin not allowed"))
            if origin and not self.allowed_origins:
                # No explicit allowlist configured: deny cross-origin by default.
                from mcp.shared.exceptions import McpError
                from mcp.types import ErrorData, INVALID_REQUEST

                raise McpError(ErrorData(code=INVALID_REQUEST, message="Origin not allowed"))
        return await call_next(ctx)


# ---------------------------------------------------------------------------
# Server factory
# ---------------------------------------------------------------------------

def _tool_ctx(owner: str | None, scope: str | None) -> dict:
    return {"owner": owner, "token_scope": scope, "request_id": ""}


def _call_handler(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    owner, scope = _owner_from_access_token()
    ctx = _tool_ctx(owner, scope)
    # validate + execute using the same path as protocol.dispatch
    validate_tool_input(name, arguments)
    return HANDLERS[name](arguments, ctx)


def _tool_result(payload: dict[str, Any], *, is_error: bool = False) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=summarize_payload(payload, is_error=is_error))],
        structured_content=payload,
        is_error=is_error,
    )


async def _call_handler_async(name: str, arguments: dict[str, Any]) -> CallToolResult:
    # Синхронные провайдеры выполняются в worker-thread, чтобы не блокировать
    # event loop SDK (ping/другие запросы отвечают во время долгого вызова).
    try:
        payload = await asyncio.to_thread(_call_handler, name, arguments)
        return _tool_result(payload, is_error=False)
    except ToolError as exc:
        # Совместимый с legacy protocol контракт ошибки инструмента.
        from mais_mcp.protocol import _tool_error_result

        result = _tool_error_result(exc, name)
        payload = result.get("structuredContent", {})
        return _tool_result(payload, is_error=True)
    except Exception:
        # Не отдаём внутренние детали наружу; поведение как у SDK/legacy.
        payload = {
            "error": {
                "code": "internal_error",
                "message": "Internal error",
                "details": {"retryable": False},
            },
            "tool": name,
        }
        return _tool_result(payload, is_error=True)


def _strip_none(data: dict[str, Any]) -> dict[str, Any]:
    """Drop None-valued optional fields so we don't send explicit nulls unless
    the handler/schema expects them; handlers already return canonical shapes."""
    return {k: v for k, v in data.items() if v is not None}


def create_server(
    *,
    token_verifier: TokenVerifier | None = None,
    middleware: list[Any] | None = None,
    transport_security: TransportSecuritySettings | None = None,
    require_auth: bool | None = None,
) -> MCPServer:
    # Bearer auth via SDK auth mechanism (TokenVerifier + AuthSettings).
    # Enabled by default for HTTP use; can be disabled for tests/stdio-only.
    if require_auth is None:
        require_auth = os.environ.get("MAIS_MCP_SDK_AUTH", "1").strip().lower() not in ("0", "false", "no", "off")
    verifier = token_verifier if token_verifier is not None else MaisTokenVerifier()
    mw = middleware if middleware is not None else [OriginCheckMiddleware(), RateLimitMiddleware()]
    auth_settings = None
    if require_auth:
        from mcp.server.auth.settings import AuthSettings
        issuer = os.environ.get("MAIS_MCP_AUTH_ISSUER", "https://atlas-mcp.ru")
        resource = os.environ.get("MAIS_MCP_AUTH_RESOURCE", "https://atlas-mcp.ru/mcp")
        auth_settings = AuthSettings(
            issuer_url=issuer,
            resource_server_url=resource,
            required_scopes=None,
            validate_token_resource=False,
        )
    server = MCPServer(
        name="mais-mcp",
        version="0.1.0",
        instructions="MAIS MCP facade (4 tools).",
        token_verifier=verifier if require_auth else None,
        auth=auth_settings,
        middleware=mw,
    )

    @server.tool(
        name="list_integrations",
        description=(
            "List safe integration summaries and opaque connections available to this user. "
            "Take connection_id from integrations[].connections[]; Wordstat is accountless."
        ),
        annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        structured_output=True,
    )
    async def list_integrations(
        limit: int | None = Field(default=None, ge=1, le=100),
        cursor: str | None = Field(default=None, max_length=256),
        include_context: bool | None = None,
        connection_offset: int | None = Field(default=None, ge=0, description="Offset within each integration’s active connections."),
    ) -> dict[str, Any]:
        args: dict[str, Any] = {}
        if limit is not None:
            args["limit"] = limit
        if cursor is not None:
            args["cursor"] = cursor
        if include_context is not None:
            args["include_context"] = include_context
        if connection_offset is not None:
            args["connection_offset"] = connection_offset
        return await _call_handler_async("list_integrations", args)

    @server.tool(
        name="search_actions",
        description="Search published actions and receive their IDs and short descriptions.",
        annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        structured_output=True,
    )
    async def search_actions(
        query: str = Field(min_length=1, max_length=128),
        integration_id: str | None = Field(default=None, max_length=64),
        tags: list[str] | None = Field(default=None, max_length=16),
        limit: int | None = Field(default=None, ge=1, le=50),
        cursor: str | None = Field(default=None, max_length=256),
    ) -> dict[str, Any]:
        args: dict[str, Any] = {"query": query}
        if integration_id is not None:
            args["integration_id"] = integration_id
        if tags is not None:
            args["tags"] = tags
        if limit is not None:
            args["limit"] = limit
        if cursor is not None:
            args["cursor"] = cursor
        return await _call_handler_async("search_actions", args)

    @server.tool(
        name="get_action_knowledge",
        description="Read the current description and schemas of one visible action by its ID.",
        annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        structured_output=True,
    )
    async def get_action_knowledge(
        action_id: str = Field(min_length=3, max_length=128),
    ) -> dict[str, Any]:
        return await _call_handler_async("get_action_knowledge", {"action_id": action_id})

    @server.tool(
        name="execute_action",
        description=(
            "Execute one published read or change action through access, usage, and confirmation "
            "controls. For reports use mode=read with an input object, not mode=execute. "
            "Read example: {action_id: direct.campaigns.list, mode: read, "
            "connection_id: <from list_integrations>, input: {}}. "
            "Errors: plan_required means the plan lacks a feature (details: plan, "
            "action_id, feature, retryable=false). quota_exceeded means a plan window "
            "or the local 10 rps owner limit is exhausted (details: window "
            "daily|weekly|monthly|second, limit, used, reset_at or retry_after, plan, "
            "upgrade_url). token_limit is returned when an owner already has 20 API "
            "tokens (details: reason=token_limit, limit=20, used)."
        ),
        annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": True},
        structured_output=True,
    )
    async def execute_action(
        action_id: str = Field(min_length=3, max_length=128),
        mode: Literal["read", "prepare", "execute", "status", "reconcile"] = ...,
        connection_id: str | None = Field(default=None, min_length=36, max_length=36),
        correlation_id: str | None = Field(default=None, min_length=1, max_length=128),
        input: dict[str, Any] | None = None,
        idempotency_key: str | None = Field(default=None, min_length=36, max_length=36),
        intent_id: str | None = Field(default=None, min_length=36, max_length=36),
        confirmation: ConfirmationInput | None = None,
    ) -> dict[str, Any]:
        args: dict[str, Any] = {"action_id": action_id, "mode": mode}
        if connection_id is not None:
            args["connection_id"] = connection_id
        if correlation_id is not None:
            args["correlation_id"] = correlation_id
        if input is not None:
            args["input"] = input
        if idempotency_key is not None:
            args["idempotency_key"] = idempotency_key
        if intent_id is not None:
            args["intent_id"] = intent_id
        if confirmation is not None:
            args["confirmation"] = confirmation.model_dump()
        return await _call_handler_async("execute_action", args)

    # expose for tests/introspection
    server._mais_transport_security = transport_security
    return server


# Default server instance used by transports.
mcp = create_server()


def build_streamable_http_app(
    *,
    server: MCPServer | None = None,
    json_response: bool = False,
    stateless_http: bool = False,
    transport_security: TransportSecuritySettings | None = None,
    host: str = "127.0.0.1",
):
    """Build Starlette ASGI app for streamable HTTP transport."""
    srv = server or mcp
    security = transport_security
    if security is None:
        # Origin-check: allow only configured origins (default deny cross-origin when Origin present).
        allowed = [o.strip() for o in os.environ.get("MAIS_MCP_ALLOWED_ORIGINS", "").split(",") if o.strip()]
        if not allowed:
            allowed = [
                "http://localhost",
                "http://127.0.0.1",
                "https://localhost",
                "https://127.0.0.1",
            ]
        security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[host, "localhost", "127.0.0.1", "testserver"],
            allowed_origins=allowed,
        )
    return srv.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=json_response,
        stateless_http=stateless_http,
        transport_security=security,
        host=host,
    )


def run_stdio(server: MCPServer | None = None) -> None:
    srv = server or mcp
    if not os.environ.get("MAIS_MCP_API_TOKEN") or not os.environ.get("MAIS_MCP_OWNER"):
        import sys

        sys.stderr.write("[mais-mcp] MAIS_MCP_API_TOKEN and MAIS_MCP_OWNER are required\n")
        raise SystemExit(2)
    srv.run(transport="stdio")
