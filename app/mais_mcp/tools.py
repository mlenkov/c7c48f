"""Определения ровно четырёх публичных инструментов.

Схемы приведены к живому контракту atlas-mcp.ru, снятому через Inspector
2026-11-30 (tools/list --strict). Отличие: каждый ответ дополнительно несёт
обязательный `evidence` по правилу доказательной дисциплины проекта.
"""

from __future__ import annotations

UUID_V4 = {
    "type": "string",
    "minLength": 36,
    "maxLength": 36,
    "pattern": "^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
    "description": "Permanent random UUID of the owned resource record.",
}
UUID_ANY = {
    "type": "string",
    "minLength": 36,
    "maxLength": 36,
    "pattern": "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-8][0-9a-fA-F]{3}-[89aAbB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}$",
}
NULLABLE_UUID_V4 = {"anyOf": [UUID_V4, {"type": "null"}]}
NULLABLE_UUID_ANY = {"anyOf": [UUID_ANY, {"type": "null"}]}
NULLABLE_STRING = {"anyOf": [{"type": "string"}, {"type": "null"}]}

EVIDENCE_SCHEMA = {
    "type": "object",
    "properties": {
        "source": {"type": "string"},
        "retrieved_at": {"type": "string"},
        "authority": {"type": "string"},
        "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
        "limitations": {"type": "array", "items": {"type": "string"}},
        "locator": {"type": "string"},
        "status": {"type": "string", "enum": ["OBSERVED", "INFERRED", "HYPOTHESIS", "UNKNOWN"]},
    },
    "required": ["source", "retrieved_at", "authority", "confidence", "limitations", "locator"],
    "additionalProperties": False,
}

CONNECTION_SCHEMA = {
    "type": "object",
    "properties": {
        "connection_id": UUID_V4,
        "label": {"type": "string", "minLength": 1, "maxLength": 128},
        "status": {"type": "string", "minLength": 1, "maxLength": 64},
        "full_access": {"type": "boolean"},
    },
    "required": ["connection_id", "label", "status"],
    "additionalProperties": False,
}

INTEGRATION_SCHEMA = {
    "type": "object",
    "properties": {
        "integration_id": {"type": "string", "minLength": 2, "maxLength": 64},
        "title": {"type": "string", "minLength": 1, "maxLength": 128},
        "summary": {"type": "string", "minLength": 1, "maxLength": 500},
        "backend": {"type": "string", "enum": ["live", "fixture"]},
        "connections": {"type": "array", "maxItems": 100, "items": CONNECTION_SCHEMA},
        "next_connection_offset": {"anyOf": [{"type": "integer", "minimum": 0}, {"type": "null"}]},
        "requires_connection": {"type": "boolean"},
        "partial": {"type": "boolean"},
        "connection_id": NULLABLE_UUID_V4,
    },
    "required": ["integration_id", "title", "summary", "connections"],
    "additionalProperties": False,
}

ACTION_SUMMARY_SCHEMA = {
    "type": "object",
    "properties": {
        "action_id": {"type": "string", "minLength": 3, "maxLength": 128},
        "integration_id": {"type": "string", "minLength": 2, "maxLength": 64},
        "version": {"type": "string"},
        "title": {"type": "string"},
        "summary": {"type": "string"},
        "tags": {"type": "array", "items": {"type": "string"}},
        "access_mode": {"type": "string", "enum": ["bootstrap", "standard"]},
        "kind": {"type": "string", "enum": ["read", "change"]},
        "risk": {"type": "string", "enum": ["none", "low", "medium", "high", "critical"]},
        "requires_full_access": {"type": "boolean"},
        "source_account_kind": {"type": "string", "enum": ["none", "from_input", "from_request"]},
    },
    "required": [
        "action_id", "integration_id", "version", "title", "summary", "tags",
        "access_mode", "kind", "risk", "requires_full_access", "source_account_kind",
    ],
    "additionalProperties": False,
}


def _schema(properties: dict, required: list[str], description: str) -> dict:
    return {
        "type": "object",
        "description": description,
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


TOOL_DEFINITIONS: list[dict] = [
    {
        "name": "list_integrations",
        "description": (
            "List safe integration summaries and opaque connections available to this user. "
            "Take connection_id from integrations[].connections[]; Wordstat is accountless."
        ),
        "inputSchema": _schema(
            {
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "cursor": {"anyOf": [{"type": "string", "maxLength": 256}, {"type": "null"}]},
                "include_context": {"type": "boolean"},
                "connection_offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Offset within each integration’s active connections.",
                },
            },
            [],
            "Optional pagination and context flags.",
        ),
        "outputSchema": _schema(
            {
                "integrations": {"type": "array", "maxItems": 100, "items": INTEGRATION_SCHEMA},
                "next_cursor": NULLABLE_STRING,
                "partial": {"type": "boolean"},
                "context": {"anyOf": [{"type": "object"}, {"type": "null"}]},
                "evidence": EVIDENCE_SCHEMA,
            },
            ["integrations", "evidence"],
            "Интеграции с подключениями, partial-флаги и evidence.",
        ),
        "annotations": {
            "readOnlyHint": True, "destructiveHint": False,
            "idempotentHint": True, "openWorldHint": False,
        },
    },
    {
        "name": "search_actions",
        "description": "Search published actions and receive their IDs and short descriptions.",
        "inputSchema": _schema(
            {
                "query": {"type": "string", "minLength": 1, "maxLength": 128},
                "integration_id": {"anyOf": [{"type": "string", "maxLength": 64}, {"type": "null"}]},
                "tags": {"type": "array", "maxItems": 16, "items": {"type": "string", "maxLength": 64}},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50},
                "cursor": {"anyOf": [{"type": "string", "maxLength": 256}, {"type": "null"}]},
            },
            ["query"],
            "Поисковый запрос и фильтры.",
        ),
        "outputSchema": _schema(
            {
                "actions": {"type": "array", "maxItems": 50, "items": ACTION_SUMMARY_SCHEMA},
                "next_cursor": NULLABLE_STRING,
                "partial": {"type": "boolean"},
                "evidence": EVIDENCE_SCHEMA,
            },
            ["actions", "evidence"],
            "Найденные действия и evidence.",
        ),
        "annotations": {
            "readOnlyHint": True, "destructiveHint": False,
            "idempotentHint": True, "openWorldHint": False,
        },
    },
    {
        "name": "get_action_knowledge",
        "description": "Read the current description and schemas of one visible action by its ID.",
        "inputSchema": _schema(
            {"action_id": {"type": "string", "minLength": 3, "maxLength": 128}},
            ["action_id"],
            "Идентификатор действия из search_actions.",
        ),
        "outputSchema": _schema(
            {
                "action_id": {"type": "string"},
                "version": {"type": "string"},
                "integration_id": {"type": "string"},
                "title": {"type": "string"},
                "summary": {"type": "string"},
                "description": {"type": "string"},
                "aliases": {"type": "array", "items": {"type": "string"}},
                "tags": {"type": "array", "items": {"type": "string"}},
                "when_to_use": {"type": "array", "items": {"type": "string"}},
                "when_not_to_use": {"type": "array", "items": {"type": "string"}},
                "constraints": {"type": "array", "items": {"type": "string"}},
                "limitations": {"type": "array", "items": {"type": "string"}},
                "limits": {"type": "array", "items": {"type": "string"}},
                "risk": {"type": "string", "enum": ["none", "low", "medium", "high", "critical"]},
                "requires_full_access": {"type": "boolean"},
                "examples": {"type": "array"},
                "errors": {"type": "array"},
                "permissions": {"type": "object"},
                "usage_rules": {"type": "object"},
                "confirmation_rules": {"type": "object"},
                "input_schema": {"type": "object"},
                "output_schema": {"type": "object"},
                "confirmation": {"type": "object"},
                "evidence": EVIDENCE_SCHEMA,
            },
            ["action_id", "version", "integration_id", "title", "summary", "input_schema", "usage_rules", "confirmation_rules", "evidence"],
            "Карточка знания и evidence.",
        ),
        "annotations": {
            "readOnlyHint": True, "destructiveHint": False,
            "idempotentHint": True, "openWorldHint": False,
        },
    },
    {
        "name": "execute_action",
        "description": (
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
        "inputSchema": _schema(
            {
                "action_id": {"type": "string", "minLength": 3, "maxLength": 128},
                "connection_id": NULLABLE_UUID_V4,
                "correlation_id": {"anyOf": [{"type": "string", "minLength": 1, "maxLength": 128}, {"type": "null"}]},
                "mode": {"type": "string", "enum": ["read", "prepare", "execute", "status", "reconcile"]},
                "input": {"type": "object"},
                "idempotency_key": NULLABLE_UUID_ANY,
                "intent_id": UUID_ANY,
                "confirmation": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["mode", "confirmed", "summary_hash"],
                    "properties": {
                        "mode": {"const": "agent_chat_confirmed"},
                        "confirmed": {"const": True},
                        "summary_hash": {
                            "type": "string", "minLength": 64, "maxLength": 64,
                            "pattern": "^[0-9a-f]{64}$",
                        },
                    },
                },
            },
            ["action_id", "mode"],
            "Параметры зависят от mode; лишние поля отвергаются.",
        ),
        "outputSchema": _schema(
            {
                "action_id": {"type": "string"},
                "mode": {"type": "string"},
                "result": {"anyOf": [{"type": "object"}, {"type": "null"}]},
                "intent_id": NULLABLE_UUID_ANY,
                "correlation_id": NULLABLE_STRING,
                "evidence": EVIDENCE_SCHEMA,
            },
            ["action_id", "mode", "evidence"],
            "Результат, intent_id долгой операции и evidence.",
        ),
        "annotations": {
            "readOnlyHint": False, "destructiveHint": True,
            "idempotentHint": True, "openWorldHint": True,
        },
    },
]

TOOLS_BY_NAME = {t["name"]: t for t in TOOL_DEFINITIONS}


def _admin_schema(properties: dict, required: list[str], description: str) -> dict:
    return _schema(properties, required, description)


ADMIN_TOOL_DEFINITIONS: list[dict] = [
    {
        "name": "admin_list_accounts",
        "description": (
            "ADMIN ONLY. List MAIS MCP accounts for debugging/support. "
            "Hidden from non-admin users. Requires MAIS_MCP_ADMIN_DEBUG=on."
        ),
        "inputSchema": _admin_schema(
            {
                "query": {"anyOf": [{"type": "string", "maxLength": 128}, {"type": "null"}]},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                "cursor": {"anyOf": [{"type": "string", "maxLength": 256}, {"type": "null"}]},
            },
            [],
            "Optional account search and pagination.",
        ),
        "outputSchema": _admin_schema(
            {
                "accounts": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "owner": {"type": "string"},
                            "login": {"type": "string"},
                            "name": {"type": "string"},
                            "role": {"type": "string"},
                            "status": {"type": "string"},
                            "created_at": {"type": "string"},
                            "updated_at": {"type": "string"},
                            "has_password": {"type": "boolean"},
                            "connections_count": {"type": "integer"},
                            "projects_count": {"type": "integer"},
                            "agent_tokens_count": {"type": "integer"},
                        },
                        "required": ["owner", "login", "role", "status", "created_at"],
                        "additionalProperties": False,
                    },
                },
                "next_cursor": NULLABLE_STRING,
                "evidence": EVIDENCE_SCHEMA,
            },
            ["accounts", "evidence"],
            "Safe account summaries for admin debugging.",
        ),
        "annotations": {
            "readOnlyHint": True, "destructiveHint": False,
            "idempotentHint": True, "openWorldHint": False,
        },
    },
    {
        "name": "admin_get_account",
        "description": (
            "ADMIN ONLY. Get safe account details for a target owner for debugging. "
            "Hidden from non-admin users. Requires MAIS_MCP_ADMIN_DEBUG=on."
        ),
        "inputSchema": _admin_schema(
            {
                "target_owner": {"type": "string", "minLength": 1, "maxLength": 128},
            },
            ["target_owner"],
            "Target account owner/login.",
        ),
        "outputSchema": _admin_schema(
            {
                "account": {"type": "object"},
                "evidence": EVIDENCE_SCHEMA,
            },
            ["account", "evidence"],
            "Safe target account details.",
        ),
        "annotations": {
            "readOnlyHint": True, "destructiveHint": False,
            "idempotentHint": True, "openWorldHint": False,
        },
    },
    {
        "name": "admin_list_integrations",
        "description": (
            "ADMIN ONLY. List integrations/connections as seen by a target owner (act-as debug view). "
            "Hidden from non-admin users. Requires MAIS_MCP_ADMIN_DEBUG=on."
        ),
        "inputSchema": _admin_schema(
            {
                "target_owner": {"type": "string", "minLength": 1, "maxLength": 128},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "cursor": {"anyOf": [{"type": "string", "maxLength": 256}, {"type": "null"}]},
                "include_context": {"type": "boolean"},
                "connection_offset": {"type": "integer", "minimum": 0},
            },
            ["target_owner"],
            "Target owner and pagination flags.",
        ),
        "outputSchema": _admin_schema(
            {
                "target_owner": {"type": "string"},
                "integrations": {"type": "array", "maxItems": 100, "items": INTEGRATION_SCHEMA},
                "next_cursor": NULLABLE_STRING,
                "partial": {"type": "boolean"},
                "context": {"anyOf": [{"type": "object"}, {"type": "null"}]},
                "evidence": EVIDENCE_SCHEMA,
            },
            ["target_owner", "integrations", "evidence"],
            "Target owner's integrations view.",
        ),
        "annotations": {
            "readOnlyHint": True, "destructiveHint": False,
            "idempotentHint": True, "openWorldHint": False,
        },
    },
]

ADMIN_TOOLS_BY_NAME = {t["name"]: t for t in ADMIN_TOOL_DEFINITIONS}
ALL_TOOLS_BY_NAME = {**TOOLS_BY_NAME, **ADMIN_TOOLS_BY_NAME}


def admin_debug_enabled() -> bool:
    """Feature flag: admin debug MCP tools are OFF by default."""
    import os

    return os.environ.get("MAIS_MCP_ADMIN_DEBUG", "off").lower() in {"1", "true", "yes", "on"}


def is_admin_owner(owner: str | None) -> bool:
    if not owner:
        return False
    from auth import admins

    return admins.is_admin(owner)


def definitions_for_owner(owner: str | None) -> list[dict]:
    if admin_debug_enabled() and is_admin_owner(owner):
        return [*TOOL_DEFINITIONS, *ADMIN_TOOL_DEFINITIONS]
    return list(TOOL_DEFINITIONS)


def get_visible_tool(name: str, owner: str | None) -> dict | None:
    tool = TOOLS_BY_NAME.get(name)
    if tool is not None:
        return tool
    tool = ADMIN_TOOLS_BY_NAME.get(name)
    if tool is not None and admin_debug_enabled() and is_admin_owner(owner):
        return tool
    return None

MODE_ALLOWED_FIELDS = {
    "read": {"action_id", "connection_id", "correlation_id", "mode", "input", "idempotency_key"},
    "prepare": {"action_id", "connection_id", "correlation_id", "mode", "input", "idempotency_key"},
    "execute": {"action_id", "connection_id", "correlation_id", "mode", "intent_id", "confirmation"},
    "status": {"action_id", "connection_id", "correlation_id", "mode", "intent_id"},
    "reconcile": {"action_id", "connection_id", "correlation_id", "mode", "intent_id"},
}

MODE_REQUIRED_FIELDS = {
    "read": {"action_id", "mode"},
    "prepare": {"action_id", "mode", "input", "idempotency_key"},
    "execute": {"action_id", "mode", "intent_id", "confirmation"},
    "status": {"action_id", "mode", "intent_id"},
    "reconcile": {"action_id", "mode", "intent_id"},
}
