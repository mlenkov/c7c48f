"""Стоимость действий в units.

Discovery-инструменты (`list_integrations`, `search_actions`,
`get_action_knowledge`) через `units_for` не проходят. `status` и `reconcile`
бесплатны для любого действия, `prepare` и `execute` стоят 5 units.
"""

from __future__ import annotations

import json
from pathlib import Path

# Тяжёлые действия (action_id -> units). Простой read (по умолчанию) —
# DEFAULT_UNITS из реестра. Per-integration overrides живут в
# integrations/plugins/<code>/units.json и подмешиваются при загрузке;
# здесь остаётся только глобальная/дефолтная логика.
ACTION_UNITS: dict[str, int] = {}


def _merge_plugin_units() -> None:
    root = Path(__file__).resolve().parents[1] / "integrations" / "plugins"
    if not (root.exists() and root.is_dir()):
        return
    for plugin_dir in sorted(root.iterdir(), key=lambda p: p.name):
        if not plugin_dir.is_dir():
            continue
        units_path = plugin_dir / "units.json"
        if not units_path.is_file():
            continue
        try:
            data = json.loads(units_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"{units_path}: invalid units.json: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"{units_path}: units.json must be a JSON object")
        for action_id, units in data.items():
            if not isinstance(action_id, str) or not action_id:
                raise ValueError(f"{units_path}: action_id must be a non-empty string")
            if isinstance(units, bool) or not isinstance(units, int) or units < 0:
                raise ValueError(
                    f"{units_path}: units for {action_id!r} must be a non-negative int"
                )
            existing = ACTION_UNITS.get(action_id)
            if existing is not None and existing != units:
                raise ValueError(
                    f"{units_path}: conflicting units for {action_id!r}: {existing} != {units}"
                )
            ACTION_UNITS[action_id] = units


_merge_plugin_units()

# Ожидаемая стоимость платных действий до ответа провайдера (рубли).
# Core хранит только механизм; значения — source-owned data в plugin cost_rub.json.
EXPECTED_COST_RUB: dict[str, float] = {}

# Per-source daily unit quotas (plugin-owned). Loaded from quota.json.
# Shape: {source: {"env": str, "default": int, "label": str}}
SOURCE_UNIT_QUOTAS: dict[str, dict[str, object]] = {}


def _merge_plugin_costs() -> None:
    root = Path(__file__).resolve().parents[1] / "integrations" / "plugins"
    if not (root.exists() and root.is_dir()):
        return
    for plugin_dir in sorted(root.iterdir(), key=lambda p: p.name):
        if not plugin_dir.is_dir():
            continue
        costs_path = plugin_dir / "cost_rub.json"
        if not costs_path.is_file():
            continue
        try:
            data = json.loads(costs_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"{costs_path}: invalid cost_rub.json: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"{costs_path}: cost_rub.json must be a JSON object")
        for action_id, cost in data.items():
            if not isinstance(action_id, str) or not action_id:
                raise ValueError(f"{costs_path}: action_id must be a non-empty string")
            if isinstance(cost, bool) or not isinstance(cost, (int, float)) or float(cost) < 0:
                raise ValueError(
                    f"{costs_path}: cost for {action_id!r} must be a non-negative number"
                )
            value = float(cost)
            existing = EXPECTED_COST_RUB.get(action_id)
            if existing is not None and existing != value:
                raise ValueError(
                    f"{costs_path}: conflicting cost for {action_id!r}: {existing} != {value}"
                )
            EXPECTED_COST_RUB[action_id] = value


_merge_plugin_costs()


def _merge_plugin_quotas() -> None:
    root = Path(__file__).resolve().parents[1] / "integrations" / "plugins"
    if not (root.exists() and root.is_dir()):
        return
    for plugin_dir in sorted(root.iterdir(), key=lambda p: p.name):
        if not plugin_dir.is_dir():
            continue
        quota_path = plugin_dir / "quota.json"
        if not quota_path.is_file():
            continue
        try:
            data = json.loads(quota_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"{quota_path}: invalid quota.json: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"{quota_path}: quota.json must be a JSON object")
        code = str(data.get("source") or plugin_dir.name)
        if code != plugin_dir.name:
            raise ValueError(f"{quota_path}: source {code!r} does not match plugin dir")
        env = data.get("env")
        default = data.get("default")
        label = data.get("label")
        if not isinstance(env, str) or not env:
            raise ValueError(f"{quota_path}: env must be a non-empty string")
        if isinstance(default, bool) or not isinstance(default, int) or default < 0:
            raise ValueError(f"{quota_path}: default must be a non-negative int")
        if not isinstance(label, str) or not label:
            raise ValueError(f"{quota_path}: label must be a non-empty string")
        existing = SOURCE_UNIT_QUOTAS.get(code)
        normalized = {"env": env, "default": default, "label": label}
        if existing is not None and existing != normalized:
            raise ValueError(f"{quota_path}: conflicting quota for {code!r}")
        SOURCE_UNIT_QUOTAS[code] = normalized


_merge_plugin_quotas()

FREE_MODES = ("status", "reconcile")
WRITE_MODES = ("prepare", "execute")
WRITE_UNITS = 5

_DEFAULT_UNITS_CACHE: int | None = None


def _default_units() -> int:
    global _DEFAULT_UNITS_CACHE
    if _DEFAULT_UNITS_CACHE is None:
        from integrations import registry

        _DEFAULT_UNITS_CACHE = registry.default_units()
    return _DEFAULT_UNITS_CACHE


def units_for(action_id: str, mode: str = "read") -> int:
    """Сколько units списывается за действие в указанном режиме."""
    if mode in FREE_MODES:
        return 0
    if action_id in ACTION_UNITS:
        return ACTION_UNITS[action_id]
    if mode in WRITE_MODES:
        return WRITE_UNITS
    return _default_units()


def __getattr__(name: str):
    if name == "DEFAULT_UNITS":
        return _default_units()
    raise AttributeError(name)
