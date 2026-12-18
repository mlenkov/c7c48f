"""Минимальный валидатор JSON Schema и проверки режимов execute_action."""

from __future__ import annotations

import json

from mcp.errors import invalid_input
from mcp.tools import ALL_TOOLS_BY_NAME, MODE_ALLOWED_FIELDS, MODE_REQUIRED_FIELDS, TOOLS_BY_NAME


def validate_schema(schema: dict, value, path: str = "input") -> list[str]:
    """Возвращает список человекочитаемых нарушений схемы (пусто = OK)."""
    errors: list[str] = []
    if "anyOf" in schema or "oneOf" in schema:
        key = "anyOf" if "anyOf" in schema else "oneOf"
        matches = [b for b in schema[key] if not validate_schema(b, value, path)]
        if not matches:
            return [f"{path}: does not match {key} branches"]
        if key == "oneOf" and len(matches) > 1:
            return [f"{path}: matches more than one oneOf branch"]
        return []
    if "not" in schema and not validate_schema(schema["not"], value, path):
        return [f"{path}: matches forbidden 'not' schema"]

    expected = schema.get("type")

    if expected is not None:
        types = expected if isinstance(expected, list) else [expected]
        ok = False
        for t in types:
            if t == "object" and isinstance(value, dict):
                ok = True
            elif t == "array" and isinstance(value, list):
                ok = True
            elif t == "string" and isinstance(value, str):
                ok = True
            elif t == "integer" and isinstance(value, int) and not isinstance(value, bool):
                ok = True
            elif t == "number" and isinstance(value, (int, float)) and not isinstance(value, bool):
                ok = True
            elif t == "boolean" and isinstance(value, bool):
                ok = True
            elif t == "null" and value is None:
                ok = True
            if ok:
                break
        if not ok:
            return [f"{path}: expected {'|'.join(types)}, got {type(value).__name__}"]

    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: must be one of {schema['enum']}")
    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: must be {schema['const']!r}")

    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{path}: minLength {schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(f"{path}: maxLength {schema['maxLength']}")
        if "pattern" in schema:
            import re

            if not re.search(schema["pattern"], value):
                errors.append(f"{path}: does not match pattern {schema['pattern']}")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: maximum {schema['maximum']}")

    if isinstance(value, dict):
        if "minProperties" in schema and len(value) < schema["minProperties"]:
            errors.append(f"{path}: minProperties {schema['minProperties']}")
        if "maxProperties" in schema and len(value) > schema["maxProperties"]:
            errors.append(f"{path}: maxProperties {schema['maxProperties']}")
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        for key in required:
            if key not in value:
                errors.append(f"{path}.{key}: required")
        if schema.get("additionalProperties") is False:
            for key in value:
                if key not in properties:
                    errors.append(f"{path}.{key}: unexpected field")
        for key, sub in value.items():
            if key in properties:
                errors.extend(validate_schema(properties[key], sub, f"{path}.{key}"))

    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path}: minItems {schema['minItems']}")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path}: maxItems {schema['maxItems']}")
    if isinstance(value, list):
        if schema.get("uniqueItems") and len({json.dumps(x, sort_keys=True) for x in value}) < len(value):
            errors.append(f"{path}: items must be unique")
        if "contains" in schema and not any(not validate_schema(schema["contains"], x, f"{path}[]") for x in value):
            errors.append(f"{path}: no item matches 'contains'")
    if isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            errors.extend(validate_schema(schema["items"], item, f"{path}[{i}]"))

    return errors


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
