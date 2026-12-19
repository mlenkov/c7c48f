"""Стоимость действий в units.

Discovery-инструменты (`list_integrations`, `search_actions`,
`get_action_knowledge`) через `units_for` не проходят. `status` и `reconcile`
бесплатны для любого действия, `prepare` и `execute` стоят 5 units.
"""

from __future__ import annotations

# Тяжёлые действия. Простой read (по умолчанию) — DEFAULT_UNITS из реестра.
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
    "max.messages.list": 2,
    "max.messages.send": 5,
    "max.messages.edit": 5,
    "max.messages.delete": 5,
}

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
