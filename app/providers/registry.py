"""Реестр живых провайдеров и live-действий.

ACTION_METHOD генерируется из каталога (runtime) — каталог/карточки являются
источником правды. Добавление новой интеграции: карточка + adapter + запись в
_BACKENDS (без правок handlers).

Импорты бэкендов ленивые: `backend_for("direct")` и `backend_for("metrica")`
работают независимо от остальных модулей. Неизвестный источник — `KeyError`,
отсутствующий live-метод — `KeyError` из `method_for`.
"""

from __future__ import annotations

import importlib

from catalog.loader import load_actions


def _build_action_method() -> dict[str, str]:
    """Построить action_id -> live_method из каталога (runtime, source of truth)."""
    mapping: dict[str, str] = {}
    for action_id, card in load_actions().items():
        provider = card.get("provider") or {}
        live_method = provider.get("live_method")
        if isinstance(live_method, str) and live_method:
            mapping[action_id] = live_method
    return mapping


_ACTION_METHOD_CACHE: dict[str, str] | None = None


def _action_method() -> dict[str, str]:
    global _ACTION_METHOD_CACHE
    if _ACTION_METHOD_CACHE is None:
        _ACTION_METHOD_CACHE = _build_action_method()
    return _ACTION_METHOD_CACHE


# source -> (модуль, имя класса). Ленивый импорт не даёт реестру зависеть от
# модулей, которые подключаются отдельными задачами.
_BACKENDS = {
    "direct": ("providers.yandex.direct", "DirectBackend"),
    "metrica": ("providers.yandex.metrica", "MetricaBackend"),
    "wordstat": ("providers.yandex.wordstat", "WordstatBackend"),
    "webmaster": ("providers.yandex.webmaster", "WebmasterBackend"),
    "callibri": ("providers.callibri.live", "CallibriBackend"),
    "disk": ("providers.yandex.disk", "DiskBackend"),
    "audience": ("providers.yandex.audience", "AudienceBackend"),
    "max": ("providers.max.live", "MaxBackend"),
    "vk_ads": ("providers.vk_ads.live", "VkAdsBackend"),
    "appmetrica": ("providers.appmetrica.live", "AppMetricaBackend"),
    "market": ("providers.yandex.market", "MarketBackend"),
    "mediametrica": ("providers.yandex.mediametrica", "MediaMetricaBackend"),
    "tovary": ("providers.yandex.tovary", "TovaryBackend"),
    "spravochnik": ("providers.yandex.spravochnik", "SpravochnikBackend"),
}


def method_for(action_id: str) -> str:
    """Имя live-метода для действия; неизвестное действие — KeyError."""
    return _action_method()[action_id]


def backend_for(source: str) -> object:
    """Создать живой бэкенд источника; неизвестный источник — KeyError."""
    module_name, class_name = _BACKENDS[source]
    module = importlib.import_module(module_name)
    return getattr(module, class_name)()


def supports_live_action(action_id: str) -> bool:
    """Есть ли live-dispatch для action_id (по каталогу)."""
    return action_id in _action_method()


def __getattr__(name: str):
    if name == "ACTION_METHOD":
        return _action_method()
    raise AttributeError(name)


def dispatch_live(
    *,
    action_id: str,
    source: str,
    arguments: dict,
    context,
    is_xmlriver: bool = False,
    wordstat_backend: str = "yandex",
):
    """Единый live-dispatch: Provider.read(action_id, args, context).

    Единственная точка выбора backend'а. XMLRiver — отдельный backend,
    но тот же контракт read(action_id, args, context).
    """
    from providers.xmlriver.live import BACKEND as XMLRIVER_LIVE

    if not supports_live_action(action_id):
        # xmlriver actions не зарегистрированы в ACTION_METHOD, но могут быть live.
        if not (is_xmlriver and wordstat_backend == "xmlriver"):
            raise KeyError(action_id)

    if is_xmlriver:
        if wordstat_backend != "xmlriver":
            from mais_mcp.errors import provider_unavailable

            raise provider_unavailable(
                "XMLRiver Wordstat actions require MAIS_MCP_WORDSTAT_BACKEND=xmlriver"
            )
        impl = XMLRIVER_LIVE
    else:
        # Проверяем, что действие зарегистрировано для live-dispatch.
        method_for(action_id)
        impl = backend_for(source)

    if not hasattr(impl, "read"):
        from mais_mcp.errors import provider_unavailable

        raise provider_unavailable("Provider method is not registered.")
    return impl.read(action_id, arguments, context=context)
