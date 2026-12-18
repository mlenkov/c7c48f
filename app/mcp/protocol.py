"""JSON-RPC 2.0 слой MCP: initialize, tools/list, tools/call."""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from auth.store import current_owner
from mcp import evidence
from mcp.errors import AuthError, ToolError, invalid_input, tool_not_found
from mcp.handlers import HANDLERS, reject_extra_usage
from mcp.ratelimit import LIMITER
from mcp.tools import TOOL_DEFINITIONS, TOOLS_BY_NAME, definitions_for_owner, get_visible_tool
from mcp.validators import validate_tool_input

PROTOCOL_VERSION = "2025-06-18"
SERVER_INFO = {"name": "mais-mcp", "version": "0.1.0"}

logger = logging.getLogger(__name__)


def _log_call(request_id: Any, action: Any, outcome: str, started: float) -> None:
    latency_ms = int((time.monotonic() - started) * 1000)
    logger.info(
        "mcp.call source=%s action=%s request_id=%s outcome=%s latency_ms=%s",
        "mcp.protocol",
        action,
        request_id,
        outcome,
        latency_ms,
    )


def ok(request_id: Any, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def rpc_error(request_id: Any, code: int, message: str, data: Any = None) -> dict:
    out: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}
    if data is not None:
        out["error"]["data"] = data
    return out


def _text_result(obj: dict, is_error: bool = False) -> dict:
    return {
        "content": [{"type": "text", "text": json.dumps(obj, ensure_ascii=False, indent=2)}],
        "structuredContent": obj,
        **({"isError": True} if is_error else {}),
    }


def _tool_error_result(exc: ToolError, tool_name: str) -> dict:
    details = dict(exc.details)
    retryable = details.get("retryable")
    if retryable is None:
        retryable = exc.as_dict().get("retryable", False)
    details["retryable"] = bool(retryable)
    details.setdefault("requestState", "not_sent")
    details.setdefault("stage", "validation")
    payload = {
        "error": {**exc.as_dict(), "details": details},
        "tool": tool_name,
        "evidence": evidence.make(
            source="local://mcp/errors",
            locator=f"tools/call:{tool_name}",
            authority="local-fixture",
            confidence="high",
            limitations=["Предсказуемая ошибка контракта, данные провайдера не запрашивались"],
        ),
    }
    return _text_result(payload, is_error=True)


def _call_tool(params: dict, owner: str | None = None, token_scope: str | None = None) -> dict:
    if not isinstance(params, dict):
        raise invalid_input("tools/call params must be an object")
    name = params.get("name")
    tool = get_visible_tool(name, owner)
    if tool is None:
        raise tool_not_found(str(name))
    arguments = params.get("arguments", {})
    # Владелец приходит из проверенного транспорта (Bearer-токен HTTP или env
    # stdio). Env-значение читается только когда транспорт его не передал.
    ctx = {"owner": owner or current_owner(), "token_scope": token_scope}
    # Анти-abuse: лимит на владельца действует до валидации и провайдера,
    # чтобы поток запросов к провайдеру тоже не проходил бесплатно.
    # Discovery-инструменты локальны и не расходуют внешние квоты.
    if name == "execute_action":
        LIMITER.check(ctx["owner"])
        reject_extra_usage(arguments, ctx["owner"])
    validate_tool_input(name, arguments)
    result = HANDLERS[name](arguments, ctx)
    return _text_result(result)


def dispatch(payload: Any, owner: str | None = None, token_scope: str | None = None) -> dict | None:
    """Возвращает ответ JSON-RPC или None для уведомлений.

    ``owner`` — владелец, уже аутентифицированный транспортом (HTTP Bearer).
    Без него используется ``MAIS_MCP_OWNER`` (stdio/тесты).
    """
    if not isinstance(payload, dict):
        return rpc_error(None, -32600, "Invalid Request")
    request_id = payload.get("id")
    method = payload.get("method")
    params = payload.get("params", {})

    if not isinstance(method, str):
        return rpc_error(request_id, -32600, "Invalid Request: method must be a string")

    # Уведомления не требуют ответа.
    if request_id is None:
        return None

    if method == "initialize":
        if not isinstance(params, dict):
            return rpc_error(request_id, -32602, "Invalid params")
        return ok(
            request_id,
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            },
        )

    if method == "ping":
        return ok(request_id, {})

    if method == "tools/list":
        return ok(request_id, {"tools": definitions_for_owner(owner)})

    if method == "tools/call":
        tool_name = params.get("name") if isinstance(params, dict) else "unknown"
        started = time.monotonic()
        try:
            result = ok(request_id, _call_tool(params, owner=owner, token_scope=token_scope))
            _log_call(request_id, tool_name, "ok", started)
            return result
        except ToolError as exc:
            _log_call(request_id, tool_name, f"tool_error:{exc.code}", started)
            return ok(request_id, _tool_error_result(exc, tool_name))
        except AuthError:
            _log_call(request_id, tool_name, "auth_error", started)
            return rpc_error(request_id, -32001, "Unauthorized")
        except Exception:
            logger.exception(
                "mcp.call source=%s action=%s request_id=%s outcome=%s latency_ms=%s",
                "mcp.protocol",
                tool_name,
                request_id,
                "internal_error",
                int((time.monotonic() - started) * 1000),
            )
            return rpc_error(request_id, -32603, "Internal error")

    if method in ("resources/list", "prompts/list"):
        return ok(request_id, {"resources": []} if method.startswith("resources") else {"prompts": []})

    return rpc_error(request_id, -32601, "Method not found", {"method": method})
