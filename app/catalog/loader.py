"""Загрузчик каталога действий.

Каталог — источник правды для действий (SPEC 2.6). Карточки валидируются
JSON Schema на загрузке (CI-gate): невалидная карточка ломает загрузку.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

from jsonschema import Draft202012Validator

ACTIONS_DIR = Path(__file__).with_name("actions")
SCHEMA_PATH = Path(__file__).with_name("action.schema.json")

_cache: dict[str, dict] | None = None
_schema: dict | None = None
_validator: Draft202012Validator | None = None
_lock = threading.RLock()


def load_schema() -> dict:
    global _schema
    if _schema is None:
        with _lock:
            if _schema is None:
                _schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    return _schema


def _get_validator() -> Draft202012Validator:
    global _validator
    if _validator is None:
        with _lock:
            if _validator is None:
                _validator = Draft202012Validator(load_schema())
    return _validator


def validate_action_card(data: dict, *, source: str = "<card>") -> None:
    """Валидировать карточку действия по JSON Schema. Ошибка — ValueError."""
    errors = sorted(_get_validator().iter_errors(data), key=lambda e: list(e.path))
    if not errors:
        return
    err = errors[0]
    path = ".".join(str(p) for p in err.path) or "<root>"
    raise ValueError(f"Invalid action card {source}: {path}: {err.message}")


def _load_from_disk() -> dict[str, dict]:
    if not ACTIONS_DIR.is_dir():
        return {}
    actions: dict[str, dict] = {}
    for path in sorted(ACTIONS_DIR.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        validate_action_card(data, source=path.name)
        action_id = data.get("action_id") or path.stem
        if action_id != path.stem:
            raise ValueError(
                f"Invalid action card {path.name}: action_id '{action_id}' does not match filename '{path.stem}'"
            )
        actions[action_id] = data
    return actions


def load_actions() -> dict[str, dict]:
    """Каталог один раз читается с диска и дальше отдаётся из памяти.

    Возвращаемый словарь общий и только для чтения: не изменяйте его.
    """
    global _cache
    if _cache is None:
        with _lock:
            if _cache is None:
                _cache = _load_from_disk()
    return _cache


def reset_cache() -> None:
    """Сбросить кэш (тесты и перезагрузка каталога)."""
    global _cache, _schema, _validator
    with _lock:
        _cache = None
        _schema = None
        _validator = None
