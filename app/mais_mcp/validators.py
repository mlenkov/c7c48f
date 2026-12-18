"""Валидация JSON Schema (Draft 2020-12) и проверки режимов execute_action."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from jsonschema import Draft202012Validator

from mais_mcp.errors import invalid_input
from mais_mcp.tools import ALL_TOOLS_BY_NAME, MODE_ALLOWED_FIELDS, MODE_REQUIRED_FIELDS, TOOLS_BY_NAME

MAX_DEPTH = 50


def _nested_depth(value: object, *, _level: int = 0) -> int:
    """Максимальная глубина вложенности dict/list (для лимита DoS)."""
    if _level > MAX_DEPTH:
        return _level
    if isinstance(value, Mapping):
        if not value:
            return _level + 1
        return max(_nested_depth(v, _level=_level + 1) for v in value.values())
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        if not value:
            return _level + 1
        return max(_nested_depth(v, _level=_level + 1) for v in value)
    return _level


def _format_path(base: str, error_path: Sequence[object]) -> str:
    path = base
    for part in error_path:
        if isinstance(part, int):
            path = f"{path}[{part}]"
        else:
            path = f"{path}.{part}"
    return path


def _jsonschema_message(err, err_path: str) -> list[str]:
    """Нормализует сообщения jsonschema в стабильный человекочитаемый формат."""
    if err.validator == "required":
        # err.message: "'field' is a required property"
        import re as _re
        names = _re.findall(r"'([^']+)'", err.message)
        if names:
            return [f"{err_path}.{n}: required" for n in names]
    if err.validator == "additionalProperties":
        # Сообщение jsonschema: "Additional properties are not allowed ('x', 'y' were unexpected)"
        msg = err.message
        # Извлекаем имена из сообщения; fallback на общий текст.
        import re as _re

        names = _re.findall(r"'([^']+)'", msg)
        if names:
            return [f"{err_path}.{n}: unexpected field" for n in names]
        return [f"{err_path}: unexpected field"]
    if err.validator == "type":
        expected = err.validator_value
        if isinstance(expected, list):
            expected_s = "|".join(str(x) for x in expected)
        else:
            expected_s = str(expected)
        return [f"{err_path}: expected {expected_s}, got {type(err.instance).__name__}"]
    if err.validator == "enum":
        return [f"{err_path}: must be one of {list(err.validator_value)}"]
    if err.validator == "minLength":
        return [f"{err_path}: minLength {err.validator_value}"]
    if err.validator == "maxLength":
        return [f"{err_path}: maxLength {err.validator_value}"]
    if err.validator == "minimum":
        return [f"{err_path}: minimum {err.validator_value}"]
    if err.validator == "maximum":
        return [f"{err_path}: maximum {err.validator_value}"]
    if err.validator == "minItems":
        return [f"{err_path}: minItems {err.validator_value}"]
    if err.validator == "maxItems":
        return [f"{err_path}: maxItems {err.validator_value}"]
    if err.validator == "minProperties":
        return [f"{err_path}: minProperties {err.validator_value}"]
    if err.validator == "maxProperties":
        return [f"{err_path}: maxProperties {err.validator_value}"]
    if err.validator == "pattern":
        return [f"{err_path}: does not match pattern {err.validator_value}"]
    if err.validator == "const":
        return [f"{err_path}: must be {err.validator_value!r}"]
    if err.validator == "uniqueItems":
        return [f"{err_path}: items must be unique"]
    return [f"{err_path}: {err.message}"]


def validate_schema(schema: dict, value: object, path: str = "input") -> list[str]:
    """Возвращает список человекочитаемых нарушений схемы (пусто = OK)."""
    if _nested_depth(value) > MAX_DEPTH:
        return [f"{path}: nesting depth exceeds limit ({MAX_DEPTH})"]
    if _nested_depth(schema) > MAX_DEPTH:
        return [f"{path}: schema nesting depth exceeds limit ({MAX_DEPTH})"]

    validator = Draft202012Validator(schema)
    errors: list[str] = []
    for err in validator.iter_errors(value):
        err_path = _format_path(path, list(err.absolute_path))
        errors.extend(_jsonschema_message(err, err_path))
    # Стабильный порядок для детерминированных ответов/тестов.
    return sorted(set(errors))


def validate_tool_input(name: str, params: dict) -> None:
    """Жёстко проверяет вход инструмента; бросает ToolError при нарушении."""
    tool = ALL_TOOLS_BY_NAME.get(name)
    if tool is None:
        raise invalid_input("Unknown tool", f"Available tools: {', '.join(TOOLS_BY_NAME)}")
    # Сначала режим: неизвестный режим — отдельная предсказуемая ошибка,
    # а не общий «schema mismatch».
    if name == "execute_action" and isinstance(params, dict):
        mode = params.get("mode")
        if mode not in MODE_ALLOWED_FIELDS:
            raise invalid_input(
                "Unknown execute_action mode",
                "Use read, prepare, execute, status or reconcile.",
                {"mode": mode},
            )
    errors = validate_schema(tool["inputSchema"], params)
    if errors:
        raise invalid_input("Input does not match tool schema", details={"violations": errors})

    if name == "execute_action":
        mode = params.get("mode")
        if mode not in MODE_ALLOWED_FIELDS:
            raise invalid_input(
                "Unknown execute_action mode",
                "Use read, prepare, execute, status or reconcile.",
                {"mode": mode},
            )
        allowed = MODE_ALLOWED_FIELDS[mode]
        extra = sorted(set(params) - allowed)
        if extra:
            raise invalid_input(
                f"Mode '{mode}' rejects fields: {', '.join(extra)}",
                "Remove the fields listed in details and retry.",
                {"mode": mode, "unexpected_fields": extra},
            )
        missing = sorted(MODE_REQUIRED_FIELDS[mode] - set(params))
        if missing:
            raise invalid_input(
                f"Mode '{mode}' requires fields: {', '.join(missing)}",
                details={"mode": mode, "missing_fields": missing},
            )
