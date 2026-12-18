"""JSON-RPC 2.0 слой MCP: initialize, tools/list, tools/call."""

from __future__ import annotations

import contextvars
import json
import logging
import threading
import time
import uuid
from typing import Any

from auth.store import current_owner
from mais_mcp import evidence
from mais_mcp.errors import AuthError, ToolError, invalid_input, tool_not_found
from mais_mcp.handlers import HANDLERS, reject_extra_usage
from mais_mcp.ratelimit import LIMITER
from mais_mcp.tools import TOOL_DEFINITIONS, TOOLS_BY_NAME, definitions_for_owner, get_visible_tool
from mais_mcp.validators import validate_tool_input

PROTOCOL_VERSION = "2025-06-18"
SERVER_INFO = {"name": "mais-mcp", "version": "0.1.0"}

logger = logging.getLogger(__name__)

_request_id: contextvars.ContextVar[str] = contextvars.ContextVar("mcp_request_id", default="")


def new_request_id() -> str:
    return uuid.uuid4().hex[:16]


def get_request_id() -> str:
    return _request_id.get() or ""


def set_request_id(value: str | None = None) -> str:
    rid = str(value) if value else new_request_id()
    _request_id.set(rid)
    return rid


class _Metrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.requests_total: dict[tuple[str, str, str], int] = {}
        self.request_latency_ms_sum: dict[tuple[str, str], float] = {}
        self.request_latency_ms_count: dict[tuple[str, str], int] = {}
        self.provider_errors_total: dict[tuple[str, str], int] = {}
        self.auth_failures_total = 0
        self.rate_limited_total = 0
        self.db_busy_total = 0

    def _inc(self, bucket: dict, key: tuple, value: int = 1) -> None:
        bucket[key] = bucket.get(key, 0) + value

    def observe_request(self, *, tool: str, source: str, outcome: str, latency_ms: int) -> None:
        with self._lock:
            self._inc(self.requests_total, (tool, source, outcome))
            self._inc(self.request_latency_ms_count, (tool, source))
            key = (tool, source)
            self.request_latency_ms_sum[key] = self.request_latency_ms_sum.get(key, 0.0) + float(latency_ms)
            if outcome == "auth_error":
                self.auth_failures_total += 1
            if outcome.startswith("tool_error:rate_limited"):
                self.rate_limited_total += 1
            if outcome == "db_busy":
                self.db_busy_total += 1

    def record_provider_error(self, *, source: str, code: str) -> None:
        with self._lock:
            self._inc(self.provider_errors_total, (str(source or "unknown"), str(code or "provider_error")))

    def record_db_busy(self) -> None:
        with self._lock:
            self.db_busy_total += 1

    def render_prometheus(self) -> str:
        with self._lock:
            lines: list[str] = []
            def emit_help_type(name: str, typ: str, help_text: str) -> None:
                lines.append(f"# HELP {name} {help_text}")
                lines.append(f"# TYPE {name} {typ}")

            emit_help_type("mcp_requests_total", "counter", "Total MCP requests")
            for (tool, source, outcome), value in sorted(self.requests_total.items()):
                lines.append(f'mcp_requests_total{{tool="{_esc(tool)}",source="{_esc(source)}",outcome="{_esc(outcome)}"}} {value}')
            if not self.requests_total:
                lines.append('mcp_requests_total{tool="none",source="mais_mcp.protocol",outcome="none"} 0')

            emit_help_type("mcp_request_latency_ms_sum", "counter", "Total MCP request latency in milliseconds")
            emit_help_type("mcp_request_latency_ms_count", "counter", "Total MCP request count for latency")
            for (tool, source), value in sorted(self.request_latency_ms_sum.items()):
                lines.append(f'mcp_request_latency_ms_sum{{tool="{_esc(tool)}",source="{_esc(source)}"}} {value}')
                lines.append(f'mcp_request_latency_ms_count{{tool="{_esc(tool)}",source="{_esc(source)}"}} {self.request_latency_ms_count.get((tool, source), 0)}')
            if not self.request_latency_ms_sum:
                lines.append('mcp_request_latency_ms_sum{tool="none",source="mais_mcp.protocol"} 0')
                lines.append('mcp_request_latency_ms_count{tool="none",source="mais_mcp.protocol"} 0')

            emit_help_type("mcp_provider_errors_total", "counter", "Total provider errors")
            for (source, code), value in sorted(self.provider_errors_total.items()):
                lines.append(f'mcp_provider_errors_total{{source="{_esc(source)}",code="{_esc(code)}"}} {value}')
            if not self.provider_errors_total:
                lines.append('mcp_provider_errors_total{source="none",code="none"} 0')

            emit_help_type("mcp_auth_failures_total", "counter", "Total auth failures")
            lines.append(f"mcp_auth_failures_total {self.auth_failures_total}")
            emit_help_type("mcp_rate_limited_total", "counter", "Total rate limited requests")
            lines.append(f"mcp_rate_limited_total {self.rate_limited_total}")
            emit_help_type("mcp_db_busy_total", "counter", "Total DB busy errors")
            lines.append(f"mcp_db_busy_total {self.db_busy_total}")
            return "\n".join(lines) + "\n"


def _esc(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


METRICS = _Metrics()


def record_provider_error(source: str, code: str) -> None:
    METRICS.record_provider_error(source=source, code=code)


def render_prometheus() -> str:
    return METRICS.render_prometheus()


def _log_call(request_id: Any, action: Any, outcome: str, started: float) -> None:
    latency_ms = int((time.monotonic() - started) * 1000)
    rid = get_request_id() or str(request_id)
    payload = {
        "event": "mcp.call",
        "source": "mais_mcp.protocol",
        "action": action,
        "request_id": request_id,
        "correlation_id": rid,
        "outcome": outcome,
        "latency_ms": latency_ms,
        # legacy tokens kept for compatibility with existing log assertions
        "legacy": f"source=mcp.protocol action={action} request_id={request_id} outcome={outcome} latency_ms={latency_ms}",
    }
    logger.info(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    METRICS.observe_request(tool=str(action), source="mais_mcp.protocol", outcome=outcome, latency_ms=latency_ms)


def ok(request_id: Any, result: dict) -> dict:
    resp = {"jsonrpc": "2.0", "id": request_id, "result": result}
    rid = get_request_id()
    if rid:
        resp["request_id"] = rid
    return resp


def rpc_error(request_id: Any, code: int, message: str, data: Any = None) -> dict:
    out: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}
    if data is not None:
        out["error"]["data"] = data
    rid = get_request_id()
    if rid:
        out["request_id"] = rid
    return out


def summarize_payload(obj: dict, *, is_error: bool = False, limit: int = 500) -> str:
    """Краткое текстовое резюме (<=limit символов). Полный payload — в structuredContent."""
    if not isinstance(obj, dict):
        text = str(obj)
        return text if len(text) <= limit else text[: limit - 3] + "..."
    if is_error:
        err = obj.get("error") if isinstance(obj.get("error"), dict) else {}
        code = str(err.get("code") or "error")
        msg = str(err.get("message") or "")
        tool = obj.get("tool")
        text = f"error {code}: {msg}"
        if tool:
            text += f" (tool={tool})"
    else:
        parts: list[str] = ["ok"]
        # stable, compact hints
        for key in ("action_id", "mode", "status", "integration_id"):
            if key in obj and obj[key] is not None:
                parts.append(f"{key}={obj[key]}")
        for key, label in (("integrations", "integrations"), ("actions", "actions"), ("items", "items"), ("connections", "connections")):
            val = obj.get(key)
            if isinstance(val, list):
                parts.append(f"{label}={len(val)}")
        # nested common shapes
        if isinstance(obj.get("integrations"), list):
            total_conn = 0
            for it in obj["integrations"]:
                if isinstance(it, dict) and isinstance(it.get("connections"), list):
                    total_conn += len(it["connections"])
            if total_conn:
                parts.append(f"total_connections={total_conn}")
        if obj.get("partial") is True:
            parts.append("partial=true")
        if "next_cursor" in obj and obj.get("next_cursor"):
            parts.append("has_more=true")
        if "error" in obj and isinstance(obj.get("error"), dict):
            # defensive: error-shaped payload passed as non-error
            code = obj["error"].get("code")
            if code:
                parts.append(f"error_code={code}")
        text = " ".join(parts)
        if len(text) < 40:
            # add key names for context
            keys = [k for k in obj.keys() if k not in ("evidence",)]
            text = " ".join(parts + [f"keys={keys[:12]}"])
    if len(text) > limit:
        text = text[: limit - 3] + "..."
    return text


def _text_result(obj: dict, is_error: bool = False) -> dict:
    return {
        "content": [{"type": "text", "text": summarize_payload(obj, is_error=is_error)}],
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
    rid = get_request_id()
    if rid:
        details.setdefault("request_id", rid)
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
    if rid:
        payload["request_id"] = rid
    return _text_result(payload, is_error=True)


def _call_tool(params: dict, owner: str | None = None, token_scope: str | None = None) -> dict:
    if not isinstance(params, dict):
        raise invalid_input("tools/call params must be an object")
    name = params.get("name")
    owner_resolved = owner or current_owner()
    tool = get_visible_tool(name if isinstance(name, str) else str(name), owner_resolved)
    if tool is None:
        raise tool_not_found(str(name))
    arguments = params.get("arguments", {})
    # Владелец приходит из проверенного транспорта (Bearer-токен HTTP или env
    # stdio). Env-значение читается только когда транспорт его не передал.
    ctx = {"owner": owner_resolved, "token_scope": token_scope, "request_id": get_request_id()}
    # Анти-abuse: лимит на владельца действует до валидации и провайдера,
    # чтобы поток запросов к провайдеру тоже не проходил бесплатно.
    # Discovery-инструменты локальны и не расходуют внешние квоты.
    if name == "execute_action":
        LIMITER.check(ctx["owner"])
        reject_extra_usage(arguments, ctx["owner"])
    validate_tool_input(name, arguments)
    result = HANDLERS[name](arguments, ctx)
    return _text_result(result)


def dispatch(payload: Any, owner: str | None = None, token_scope: str | None = None, request_id: str | None = None) -> dict | None:
    """Возвращает ответ JSON-RPC или None для уведомлений.

    ``owner`` — владелец, уже аутентифицированный транспортом (HTTP Bearer).
    Без него используется ``MAIS_MCP_OWNER`` (stdio/тесты).
    """
    if not isinstance(payload, dict):
        set_request_id(request_id)
        return rpc_error(None, -32600, "Invalid Request")
    rid = set_request_id(request_id)
    rpc_id = payload.get("id")
    method = payload.get("method")
    params = payload.get("params", {})

    if not isinstance(method, str):
        return rpc_error(rpc_id, -32600, "Invalid Request: method must be a string")

    # Уведомления не требуют ответа.
    if rpc_id is None:
        return None

    if method == "initialize":
        if not isinstance(params, dict):
            return rpc_error(rpc_id, -32602, "Invalid params")
        return ok(
            rpc_id,
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            },
        )

    if method == "ping":
        return ok(rpc_id, {})

    if method == "tools/list":
        return ok(rpc_id, {"tools": definitions_for_owner(owner)})

    if method == "tools/call":
        tool_name = params.get("name") if isinstance(params, dict) else "unknown"
        started = time.monotonic()
        try:
            result = ok(rpc_id, _call_tool(params, owner=owner, token_scope=token_scope))
            _log_call(rpc_id, tool_name, "ok", started)
            return result
        except ToolError as exc:
            _log_call(rpc_id, tool_name, f"tool_error:{exc.code}", started)
            return ok(rpc_id, _tool_error_result(exc, tool_name))
        except AuthError:
            _log_call(rpc_id, tool_name, "auth_error", started)
            return rpc_error(rpc_id, -32001, "Unauthorized")
        except Exception as exc:
            if _is_db_busy(exc):
                METRICS.record_db_busy()
                outcome = "db_busy"
            else:
                outcome = "internal_error"
            _lat = int((time.monotonic() - started) * 1000)
            logger.exception(
                json.dumps(
                    {
                        "event": "mcp.call",
                        "source": "mais_mcp.protocol",
                        "action": tool_name,
                        "request_id": rpc_id,
                        "correlation_id": rid,
                        "outcome": outcome,
                        "latency_ms": _lat,
                        "legacy": f"source=mcp.protocol action={tool_name} request_id={rpc_id} outcome={outcome} latency_ms={_lat}",
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
            METRICS.observe_request(tool=str(tool_name), source="mais_mcp.protocol", outcome=outcome, latency_ms=int((time.monotonic() - started) * 1000))
            return rpc_error(rpc_id, -32603, "Internal error")

    if method in ("resources/list", "prompts/list"):
        return ok(rpc_id, {"resources": []} if method.startswith("resources") else {"prompts": []})

    return rpc_error(rpc_id, -32601, "Method not found", {"method": method})


def _is_db_busy(exc: BaseException) -> bool:
    # sqlite3.OperationalError("database is locked") / busy
    msg = str(exc).lower()
    name = type(exc).__name__.lower()
    return "locked" in msg or "database is busy" in msg or "db_busy" in name
