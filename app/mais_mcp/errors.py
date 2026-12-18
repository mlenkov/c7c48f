"""Предсказуемые ошибки публичного контракта.

Никогда не раскрываем внутренние исключения, токены и пути к секретам.
"""


class ToolError(Exception):
    """Ошибка, возвращаемая внутри результата tools/call (isError=true)."""

    def __init__(self, code: str, message: str, hint: str | None = None, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.details = details or {}

    def as_dict(self) -> dict:
        out = {"code": self.code, "message": self.message}
        if self.hint:
            out["hint"] = self.hint
        if self.details:
            out["details"] = self.details
        return out


class AuthError(Exception):
    """Ошибка авторизации на транспортном уровне (HTTP 401)."""

    def __init__(self, message: str = "Invalid or expired access token"):
        super().__init__(message)
        self.message = message


def invalid_input(message: str, hint: str | None = None, details: dict | None = None) -> ToolError:
    return ToolError("invalid_input", message, hint, details)


def connection_required(action_id: str, source: str | None = None) -> ToolError:
    """Действие аккаунтного источника вызвано без connection_id.

    ``connection_id`` — единственная граница аккаунта (D005): без него
    обращение к провайдеру запрещено, токен по умолчанию не подставляется.
    """
    details = {
        "action_id": action_id,
        "reason": "connection_required",
        "retryable": False,
        "requestState": "not_sent",
        "stage": "validation",
    }
    if source:
        details["source"] = source
    return ToolError(
        "invalid_input",
        f"connection_id is required for {action_id}.",
        "Use a connection_id from list_integrations for this integration.",
        details,
    )


def unknown_action(action_id: str) -> ToolError:
    return ToolError(
        "unknown_action",
        f"Unknown action_id: {action_id}",
        "Call search_actions first; only actions from the catalog are allowed.",
        {"action_id": action_id},
    )


def knowledge_required(action_id: str) -> ToolError:
    return ToolError(
        "knowledge_required",
        "get_action_knowledge must be called before execute_action.",
        "Read the action card with get_action_knowledge(action_id=...) first.",
        {"action_id": action_id},
    )


def forbidden(reason: str) -> ToolError:
    return ToolError(
        "forbidden",
        "connection_id is not available to the current owner.",
        "Use only a connection_id returned by list_integrations.",
        {"reason": reason},
    )


def forbidden_token_scope(action_id: str, mode: str, scope: str) -> ToolError:
    return ToolError(
        "forbidden",
        "Read-only token cannot perform write actions.",
        "Use a read_write token for execute/prepare or other change-class operations.",
        {
            "action_id": action_id,
            "mode": mode,
            "scope": scope,
            "reason": "token_scope_read_only",
        },
    )


def intent_not_found(intent_id: str) -> ToolError:
    return ToolError(
        "intent_not_found",
        "Unknown intent_id or intent belongs to another owner.",
        "Use the intent_id returned by prepare in the same session.",
        {"intent_id": intent_id},
    )


def invalid_confirmation(reason: str) -> ToolError:
    return ToolError(
        "invalid_confirmation",
        f"Confirmation rejected: {reason}",
        "Show the prepared plan to the user, get explicit consent, then retry with the exact summary_hash.",
        {"reason": reason},
    )


def write_disabled() -> ToolError:
    return ToolError(
        "write_disabled",
        "Write operations are disabled by local configuration.",
        "Set MAIS_MCP_WRITE_ENABLED=true only after an explicit separate decision.",
    )


def tool_not_found(name: str) -> ToolError:
    return ToolError(
        "tool_not_found",
        f"Tool '{name}' not found on server.",
        "Use list_tools/tools/list to see the four available tools.",
        {"requestState": "not_sent", "stage": "validation", "name": name},
    )


def provider_unavailable(message: str) -> ToolError:
    return ToolError(
        "provider_unavailable",
        message,
        "Check provider credentials, entitlement and external approvals.",
    )


def provider_unsupported(message: str, action_id: str) -> ToolError:
    """Действие каталога не имеет подтверждённого метода у провайдера."""
    return ToolError(
        "provider_unsupported",
        message,
        "Use a supported provider action; this one is local-only or has no confirmed API method.",
        {"action_id": action_id, "retryable": False},
    )


def provider_error(message: str, *, retryable: bool = True, details: dict | None = None) -> ToolError:
    payload = {"retryable": retryable, **(details or {})}
    return ToolError(
        "provider_error",
        message,
        "Provider call failed; retry only when retryable is true.",
        payload,
    )


def provider_forbidden(
    message: str, *, details: dict | None = None, hint: str | None = None
) -> ToolError:
    """Провайдер требует одобрения приложения (например, Direct API error 58)."""
    payload = {"retryable": False, **(details or {})}
    return ToolError(
        "provider_forbidden",
        message,
        hint
        or "Request approval for the OAuth application in the provider's interface,"
        " then retry.",
        payload,
    )


def quota_exceeded(
    message: str,
    *,
    retry_after: int | float | None = None,
    window: str | None = None,
    limit: int | float | None = None,
    used: int | float | None = None,
    reset_at: str | None = None,
    plan: str | None = None,
    upgrade_url: str | None = None,
    hint: str | None = None,
) -> ToolError:
    details = {"retryable": True}
    for key, value in (
        ("retry_after", retry_after),
        ("window", window),
        ("limit", limit),
        ("used", used),
        ("reset_at", reset_at),
        ("plan", plan),
        ("upgrade_url", upgrade_url),
    ):
        if value is not None:
            details[key] = value
    return ToolError(
        "quota_exceeded",
        message,
        hint
        or "Provider rate limit or plan quota reached; retry after the reset"
        " or upgrade the plan.",
        details,
    )


def plan_required(
    message: str, plan: str, action_id: str, feature: str | None = None
) -> ToolError:
    """Тариф не включает действие (запись, отчёты, платный Wordstat)."""
    details = {"retryable": False, "plan": plan, "action_id": action_id}
    if feature:
        details["feature"] = feature
    return ToolError(
        "plan_required",
        message,
        "Upgrade the plan in billing settings to use this action.",
        details,
    )


def reauth_required(message: str) -> ToolError:
    return ToolError(
        "reauth_required",
        message,
        "Переподключите источник.",
        {"retryable": False},
    )


def conflict(message: str) -> ToolError:
    return ToolError(
        "conflict",
        message,
        "Reload provider state and retry the operation.",
        {"retryable": False},
    )


def not_found(message: str) -> ToolError:
    return ToolError(
        "not_found",
        message,
        "Verify the provider object identifier.",
        {"retryable": False},
    )


def intent_expired(intent_id: str) -> ToolError:
    return ToolError(
        "intent_expired",
        "Prepared intent has expired; prepare the action again.",
        "Call execute_action with mode=prepare to create a new intent.",
        {"intent_id": intent_id, "retryable": False},
    )


def invalid_state(message: str, *, details: dict | None = None) -> ToolError:
    payload = {"retryable": False, **(details or {})}
    return ToolError(
        "invalid_state",
        message,
        "Check intent status and retry from the correct step.",
        payload,
    )


def mode_not_allowed(action_id: str, mode: str) -> ToolError:
    return ToolError(
        "mode_not_allowed",
        f"Mode '{mode}' is not allowed for {action_id}.",
        "Check the modes list in get_action_knowledge.",
        {"action_id": action_id, "mode": mode},
    )
