"""Стоимость действий в units.

Discovery-инструменты (`list_integrations`, `search_actions`,
`get_action_knowledge`) через `units_for` не проходят. `status` и `reconcile`
бесплатны для любого действия, `prepare` и `execute` стоят 5 units.
"""

from __future__ import annotations

import json
from pathlib import Path

# Тяжёлые действия. Простой read (по умолчанию) — DEFAULT_UNITS из реестра.
# Max units живут в integrations/plugins/max/units.json (P2 pilot) и
# подмешиваются при загрузке (plugin source of truth for max).
ACTION_UNITS: dict[str, int] = {
    "callibri.calls.list": 2,
    "callibri.leads.list": 2,
    "direct.reports.get": 5,
    "direct.reports.submit": 5,
    "metrica.reports.get": 5,
    "wordstat.dynamics.get": 2,
    "wordstat.top_requests.get": 2,
    "wordstat.regions.distribution.get": 2,
    "wordstat.semantics.download_url": 5,
    "wordstat.semantics.get": 5,
    "wordstat.semantics.rows.get": 5,
    "wordstat.semantics.submit": 5,
    "disk.files.read_text": 2,
    "disk.files.upload_url": 5,
    "disk.files.mkdir": 5,
    "disk.files.upload_text": 5,
}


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
EXPECTED_COST_RUB: dict[str, float] = {
    "wordstat.dynamics.get": 0.02,
    "wordstat.top_requests.get": 0.02,
    "wordstat.regions.distribution.get": 0.05,
}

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
