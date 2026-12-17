"""Реестр живых провайдеров и live-действий.

Импорты бэкендов ленивые: `backend_for("direct")` и `backend_for("metrica")`
работают независимо от остальных модулей. Неизвестный источник — `KeyError`,
отсутствующий live-метод — `KeyError` из `method_for`.
"""

from __future__ import annotations

import importlib

# action_id -> имя сервиса/группы Direct API. Словарь должен совпадать с
# providers.yandex.direct.READ_SERVICES ∪ UNSUPPORTED_READS; sync проверяется
# tests/test_direct_reports_live.py.
ACTION_METHOD = {
    "direct.campaigns.list": "campaigns",
    "direct.adgroups.list": "adgroups",
    "direct.ads.list": "ads",
    "direct.keywords.list": "keywords",
    "direct.bids.get": "bids",
    "direct.budgets.get": "budgets",
    "direct.clients.get": "clients",
    "direct.agency_clients.list": "agencyclients",
    "direct.ad_extensions.list": "adextensions",
    "direct.ad_images.list": "adimages",
    "direct.ad_videos.list": "advideos",
    "direct.audience_targets.list": "audiencetargets",
    "direct.bid_modifiers.list": "bidmodifiers",
    "direct.businesses.list": "businesses",
    "direct.capabilities.list": "unsupported",
    "direct.change_artifacts.upload": "unsupported",
    "direct.changes.check": "changes",
    "direct.changes.check_campaigns": "changes",
    "direct.changes.check_dictionaries": "changes",
    "direct.creatives.list": "creatives",
    "direct.dictionaries.get": "dictionaries",
    "direct.feeds.list": "feeds",
    "direct.geo_regions.get": "dictionaries",
    "direct.glossary.get": "unsupported",
    "direct.glossary.terms": "unsupported",
    "direct.keyword_bids.get": "keywordbids",
    "direct.keywords_research.deduplicate": "keywordsresearch",
    "direct.keywords_research.has_search_volume": "keywordsresearch",
    "direct.leads.list": "leads",
    "direct.negative_keyword_shared_sets.list": "negativekeywordsharedsets",
    "direct.reports.capabilities": "unsupported",
    "direct.reports.get": "reports",
    "direct.reports.submit": "reports",
    "direct.retargeting_lists.list": "retargetinglists",
    "direct.session.context": "unsupported",
    "direct.sitelinks.get": "sitelinks",
    "direct.strategies.list": "strategies",
    "direct.turbo_pages.list": "turbopages",
    "direct.write.capabilities": "unsupported",
    # Метрика: все три действия идут через единый MetricaBackend.read.
    "metrica.counters.list": "read",
    "metrica.goals.list": "read",
    "metrica.reports.get": "read",
    # Wordstat: официальные Cloud-действия идут через единый WordstatBackend.read.
    # XmlRiver-действия сюда не входят: у них отдельный backend и evidence-источник.
    "wordstat.regions.tree.get": "read",
    "wordstat.regions.resolve": "read",
    "wordstat.regions.distribution.get": "read",
    "wordstat.dynamics.get": "read",
    "wordstat.top_requests.get": "read",
    "wordstat.glossary.get": "read",
    "wordstat.capabilities.list": "read",
    "wordstat.session.context": "read",
    "wordstat.semantics.submit": "read",
    "wordstat.semantics.get": "read",
    "wordstat.semantics.rows.get": "read",
    "wordstat.semantics.download_url": "read",
    # Callibri: звонки, лиды и проекты идут через единый CallibriBackend.read.
    "callibri.calls.list": "read",
    # Диск и Аудитории: единый read-диспетчер backend'а.
    "disk.files.list": "read",
    "disk.files.metadata": "read",
    "disk.files.read_text": "read",
    "disk.files.download_url": "read",
    "disk.files.upload_url": "read",
    "disk.files.mkdir": "read",
    "disk.files.upload_text": "read",
    "audience.segments.list": "read",
    "audience.accounts.list": "read",
    "callibri.leads.list": "read",
    "callibri.sites.list": "read",
    # MAX: чтение и запись сообщений идут через единый MaxBackend.read.
    "max.me.get": "read",
    "max.chats.get": "read",
    "max.chats.members": "read",
    "max.messages.list": "read",
    "max.messages.send": "read",
    "max.messages.edit": "read",
    "max.messages.delete": "read",
    # VK Ads: read-only (T-5.4 / ADR-09). Все действия идут через VkAdsBackend.read.
    "vk_ads.account.get": "read",
    "vk_ads.clients.list": "read",
    "vk_ads.campaigns.list": "read",
    "vk_ads.campaigns.get": "read",
    "vk_ads.ad_groups.list": "read",
    "vk_ads.ad_groups.get": "read",
    "vk_ads.ads.list": "read",
    "vk_ads.ads.get": "read",
    "vk_ads.statistics.get": "read",
    "vk_ads.demographics.get": "read",
    "vk_ads.countries.list": "read",
    "vk_ads.regions.list": "read",
}

# source -> (модуль, имя класса). Ленивый импорт не даёт реестру зависеть от
# модулей, которые подключаются отдельными задачами (Метрика, Callibri).
_BACKENDS = {
    "direct": ("providers.yandex.direct", "DirectBackend"),
    "metrica": ("providers.yandex.metrica", "MetricaBackend"),
    "wordstat": ("providers.yandex.wordstat", "WordstatBackend"),
    "callibri": ("providers.callibri.live", "CallibriBackend"),
    "disk": ("providers.yandex.disk", "DiskBackend"),
    "audience": ("providers.yandex.audience", "AudienceBackend"),
    "max": ("providers.max.live", "MaxBackend"),
    "vk_ads": ("providers.vk_ads.live", "VkAdsBackend"),
}


def method_for(action_id: str) -> str:
    """Имя live-метода для действия; неизвестное действие — KeyError."""
    return ACTION_METHOD[action_id]


def backend_for(source: str) -> object:
    """Создать живой бэкенд источника; неизвестный источник — KeyError."""
    module_name, class_name = _BACKENDS[source]
    module = importlib.import_module(module_name)
    return getattr(module, class_name)()
