"""Клиент Direct API v5.

Обычные сервисы: `POST {base}{service}` с телом `{"method": "<method>", "params": ...}`.
Reports: `POST {base}reports` с телом `{"params": ...}` без `method`.
"""

from __future__ import annotations

import time
import uuid

from mais_mcp import evidence
from providers.yandex.common import ProviderError, direct_base, redact, request_json

EVIDENCE_SOURCE = "live://yandex-direct"
BUDGET_FIELDS = ["Id", "Name", "DailyBudget", "DailyBudgetMode"]
# Direct API error 58 — «Незавершенная регистрация»: приложение не одобрено.
APPLICATION_REQUEST_URL = (
    "https://direct.yandex.ru/registered/main.pl?cmd=apiCertificationRequestList"
)
FORBIDDEN_ERROR_CODE = 58

# action_id -> (сервис Direct API, коллекция в result).
# Источник истины: официальная документация v5 (yandex.ru/dev/direct/doc/ru).
READ_SERVICES = {
    "direct.campaigns.list": ("campaigns", "Campaigns"),
    "direct.adgroups.list": ("adgroups", "AdGroups"),
    "direct.ads.list": ("ads", "Ads"),
    "direct.keywords.list": ("keywords", "Keywords"),
    "direct.bids.get": ("bids", "Bids"),
    # Псевдо-сервис: read() собирает бюджеты из campaigns.get отдельной веткой.
    "direct.budgets.get": ("budgets", "Campaigns"),
    "direct.clients.get": ("clients", "Clients"),
    "direct.agency_clients.list": ("agencyclients", "AgencyClients"),
    "direct.ad_extensions.list": ("adextensions", "AdExtensions"),
    "direct.ad_images.list": ("adimages", "AdImages"),
    "direct.ad_videos.list": ("advideos", "AdVideos"),
    "direct.audience_targets.list": ("audiencetargets", "AudienceTargets"),
    "direct.bid_modifiers.list": ("bidmodifiers", "BidModifiers"),
    "direct.businesses.list": ("businesses", "Businesses"),
    "direct.changes.check": ("changes", None),
    "direct.changes.check_campaigns": ("changes", None),
    "direct.changes.check_dictionaries": ("changes", None),
    "direct.creatives.list": ("creatives", "Creatives"),
    "direct.dictionaries.get": ("dictionaries", None),
    "direct.feeds.list": ("feeds", "Feeds"),
    "direct.geo_regions.get": ("dictionaries", "GeoRegions"),
    "direct.keyword_bids.get": ("keywordbids", "KeywordBids"),
    "direct.keywords_research.deduplicate": ("keywordsresearch", None),
    "direct.keywords_research.has_search_volume": (
        "keywordsresearch",
        "HasSearchVolumeResults",
    ),
    "direct.leads.list": ("leads", "Leads"),
    "direct.negative_keyword_shared_sets.list": (
        "negativekeywordsharedsets",
        "NegativeKeywordSharedSets",
    ),
    "direct.reports.get": ("reports", "rows"),
    "direct.reports.submit": ("reports", None),
    "direct.retargeting_lists.list": ("retargetinglists", "RetargetingLists"),
    "direct.sitelinks.get": ("sitelinks", "SitelinksSets"),
    "direct.strategies.list": ("strategies", "Strategies"),
    "direct.turbo_pages.list": ("turbopages", "TurboPages"),
}

# Явный method для сервисов, где это не `get`.
READ_METHODS = {
    "direct.changes.check": "check",
    "direct.changes.check_campaigns": "checkCampaigns",
    "direct.changes.check_dictionaries": "checkDictionaries",
    "direct.geo_regions.get": "getGeoRegions",
    "direct.keywords_research.deduplicate": "deduplicate",
    "direct.keywords_research.has_search_volume": "hasSearchVolume",
}

# Действия каталога Atlas, у которых нет подтверждённого метода Direct API v5.
# Локальные мета-действия и заглушки не должны отдавать пустой «успех».
UNSUPPORTED_READS = {
    "direct.capabilities.list": (
        "Atlas-мета-действие; в Direct API v5 нет метода capabilities.list"
    ),
    "direct.reports.capabilities": (
        "Atlas-мета-действие; сервис Reports v5 не публикует справочник возможностей"
    ),
    "direct.session.context": (
        "Atlas-сессионный контекст; Direct API v5 не отдаёт его одним методом"
    ),
    "direct.write.capabilities": (
        "Atlas-мета-действие; в Direct API v5 нет метода write.capabilities"
    ),
    "direct.glossary.get": (
        "Локальный глоссарий Atlas; Direct API v5 не предоставляет glossary.get"
    ),
    "direct.glossary.terms": (
        "Локальный глоссарий Atlas; Direct API v5 не предоставляет glossary.terms"
    ),
    "direct.change_artifacts.upload": (
        "Локальное хранилище артефактов Atlas; Direct API v5 не принимает такие файлы"
    ),
}

# Короткие поля каталога Atlas -> SelectionCriteria Direct API.
CRITERIA_SHORTCUTS = {
    "direct.adgroups.list": {"campaign_ids": "CampaignIds", "ids": "Ids"},
    "direct.ads.list": {
        "campaign_ids": "CampaignIds",
        "ad_group_ids": "AdGroupIds",
        "ids": "Ids",
    },
    "direct.keywords.list": {
        "campaign_ids": "CampaignIds",
        "ad_group_ids": "AdGroupIds",
        "ids": "Ids",
    },
}

# Значения по умолчанию для get-методов, у которых каталог допускает
# короткий вход без FieldNames (Direct v5 требует FieldNames).
DEFAULT_FIELDS = {
    "direct.adgroups.list": ["Id", "Name", "CampaignId", "Status", "Type"],
    "direct.ads.list": ["Id", "CampaignId", "AdGroupId", "State", "Status", "Type"],
    "direct.keywords.list": [
        "Id",
        "Keyword",
        "AdGroupId",
        "CampaignId",
        "State",
        "Status",
    ],
}
DEFAULT_PAGE_LIMIT = 100

# Явные поля, которые Direct принимает как есть (без use_operator_units).
PASSTHROUGH_FIELDS = {
    "direct.campaigns.list": {
        "SelectionCriteria",
        "FieldNames",
        "Page",
        "UnifiedCampaignFieldNames",
    },
    "direct.bids.get": {"SelectionCriteria", "FieldNames", "Page", "ServingStatuses"},
}

# Локальный маркер отчёта: Direct Reports v5 не возвращает report_id, поэтому
# для повторного запроса храним исходные params. Это не выдуманный provider id.
_REPORTS: dict[str, dict] = {}
# Реестр живёт в памяти процесса: он ограничен по размеру, времени жизни и
# привязан к token_ref подключения, чтобы чужой report_id не читался.
REPORTS_MAX_ENTRIES = 100
REPORTS_TTL_SECONDS = 3600


def _reports_scope() -> str:
    from providers.yandex.live import ACTIVE_TOKEN_REF

    return ACTIVE_TOKEN_REF.get()


def _context_scope(context) -> str | None:
    """token_ref явного контекста; ``None`` — брать ambient-значение."""
    return None if context is None else context.token_ref


def _reports_put(report_id: str, entry: dict, scope: str | None = None) -> None:
    # Allow tests/compat shim to patch limits on providers.yandex.direct.
    import sys as _sys
    _shim = _sys.modules.get("providers.yandex.direct")
    _max = getattr(_shim, "REPORTS_MAX_ENTRIES", REPORTS_MAX_ENTRIES) if _shim else REPORTS_MAX_ENTRIES
    _ttl = getattr(_shim, "REPORTS_TTL_SECONDS", REPORTS_TTL_SECONDS) if _shim else REPORTS_TTL_SECONDS
    now = time.time()
    for key, value in list(_REPORTS.items()):
        if now >= float(value.get("expires_at", now)):
            _REPORTS.pop(key, None)
    entry["created_at"] = now
    entry["expires_at"] = now + _ttl
    entry["token_ref"] = _reports_scope() if scope is None else scope
    _REPORTS[report_id] = entry
    overflow = len(_REPORTS) - max(0, _max)
    if overflow > 0:
        oldest = sorted(_REPORTS, key=lambda key: _REPORTS[key]["created_at"])
        for key in oldest[:overflow]:
            _REPORTS.pop(key, None)


def _reports_get_stored(report_id, scope: str | None = None) -> dict | None:
    stored = _REPORTS.get(report_id)
    if stored is None:
        return None
    if (_reports_scope() if scope is None else scope) != stored.get("token_ref"):
        return None
    if time.time() >= float(stored.get("expires_at", 0)):
        _REPORTS.pop(report_id, None)
        return None
    return stored


def _error_message(value) -> str:
    if isinstance(value, dict):
        code = value.get("error_code") or value.get("code")
        detail = value.get("error_string") or value.get("message") or value
        return f"{code}: {detail}" if code else str(detail)
    if isinstance(value, list):
        return "; ".join(_error_message(item) for item in value)
    return str(value)


def _error_code_number(value) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _forbidden_details() -> dict:
    """Детали ошибки 58 без секретов: только код, client_id и ссылка на заявку."""
    details = {
        "provider_error_code": FORBIDDEN_ERROR_CODE,
        "application_request_url": APPLICATION_REQUEST_URL,
        "requestState": "sent",
        "stage": "provider",
    }
    try:
        from auth import oauth_apps

        client_id = (oauth_apps.get("direct") or {}).get("client_id")
    except Exception:
        # Реестр недоступен/не инициализирован — client_id просто не добавляем.
        client_id = None
    if client_id:
        details["client_id"] = client_id
    return details


def raise_on_error(payload: dict | str) -> None:
    """Direct отдаёт ошибки HTTP 200 в теле; не выдавать их за успех."""
    if not isinstance(payload, dict):
        return
    for key in ("error", "errors"):
        value = payload.get(key)
        if value:
            if isinstance(value, dict):
                code = value.get("error_code") or value.get("code")
            else:
                code = None
            if _error_code_number(code) == FORBIDDEN_ERROR_CODE:
                raise ProviderError(
                    "provider_forbidden",
                    redact(f"Direct API error {_error_message(value)}"),
                    retryable=False,
                    details=_forbidden_details(),
                )
            raise ProviderError(
                "provider_error",
                redact(f"Direct API error {_error_message(value)}"),
                retryable=False,
                details={"provider_error_code": code} if code is not None else None,
            )


def _parse_retry_after(value) -> int | float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return int(number) if number.is_integer() else number


def _tsv_rows(raw: str) -> list[dict]:
    """TSV отчёта: строка-заголовок отчёта, шапка колонок, затем данные.

    Direct Reports v5 начинает TSV со строки с названием отчёта (в кавычках,
    без табуляции). Если принять её за шапку, ``zip`` оставит только первую
    колонку и Impressions/Clicks/Cost потеряются. Шапка — первая строка,
    содержащая табуляцию; TSV без строки-заголовка парсится как раньше.
    """
    lines = [line for line in raw.splitlines() if line.strip()]
    if not lines:
        return []
    header_index = 0
    if "\t" not in lines[0] and len(lines) > 1 and "\t" in lines[1]:
        header_index = 1
    headers = lines[header_index].split("\t")
    rows = []
    for line in lines[header_index + 1:]:
        values = line.split("\t")
        rows.append(dict(zip(headers, values)))
    return rows


def _as_item_list(value) -> list:
    """Официальный Direct иногда отдаёт один объект, иногда массив."""
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


class DirectBackend:
    """Read-точка Direct API v5.

    Явный ``context`` (``ConnectionContext``) имеет приоритет над contextvars:
    из него берутся ``token_ref`` и ``account_ref`` (Client-Login). Без context
    поведение прежнее — токен и логин читаются из ``ACTIVE_*`` (или из
    конструктора), поэтому прямые вызовы и старые тесты продолжают работать.
    """

    accepts_context = True

    def __init__(self, *, token: str = "", client_login: str = ""):
        self._token = token
        self._client_login = client_login

    def _resolve_auth(self, context=None) -> tuple[str, str]:
        """Токен и Client-Login: явный контекст, конструктор или contextvars.

        Импорт внутри метода разрывает цикл providers.yandex.live -> direct.
        Пустой ``context.token_ref`` не подменяется ambient-значением: это
        ошибка конфигурации подключения, а не повод читать чужой аккаунт.
        """
        if context is not None:
            from providers.yandex.live import _token

            return _token(context.token_ref), context.account_ref
        if self._token:
            return self._token, self._client_login
        from providers.yandex.live import ACTIVE_CLIENT_LOGIN, ACTIVE_TOKEN_REF, _token

        return _token(ACTIVE_TOKEN_REF.get()), self._client_login or ACTIVE_CLIENT_LOGIN.get()

    def call(
        self,
        service: str,
        method: str,
        params: dict,
        *,
        auth: tuple[str, str] | None = None,
    ) -> dict:
        token, client_login = auth if auth is not None else (self._token, self._client_login)
        payload = request_json(
            direct_base() + service,
            data={"method": method, "params": params},
            token=token,
            client_login=client_login,
        )
        raise_on_error(payload)
        return payload

    def get(self, service: str, params: dict, *, auth: tuple[str, str] | None = None) -> dict:
        return self.call(service, "get", params, auth=auth)

    def reports(
        self,
        params: dict,
        *,
        auth: tuple[str, str] | None = None,
        context=None,
    ) -> dict | str:
        if auth is not None:
            token, client_login = auth
        elif context is not None:
            token, client_login = self._resolve_auth(context)
        else:
            token, client_login = self._token, self._client_login
        payload = request_json(
            direct_base() + "reports",
            data={"params": params},
            token=token,
            client_login=client_login,
        )
        raise_on_error(payload)
        return payload

    def _reports_request(
        self, params: dict, auth: tuple[str, str]
    ) -> tuple[dict | str, dict]:
        token, client_login = auth
        payload, meta = request_json(
            direct_base() + "reports",
            data={"params": params},
            token=token,
            client_login=client_login,
            with_meta=True,
        )
        raise_on_error(payload)
        return payload, meta

    @staticmethod
    def _report_id_from(payload: dict | str, meta: dict) -> str | None:
        report_id = None
        if isinstance(payload, dict):
            result = payload.get("result")
            if isinstance(result, dict):
                report_id = result.get("report_id") or result.get("ReportId")
            report_id = report_id or payload.get("report_id")
        headers = meta.get("headers") or {}
        report_id = report_id or headers.get("x-report-id")
        return str(report_id) if report_id else None

    @staticmethod
    def _retry_after(meta: dict) -> int | float | None:
        headers = meta.get("headers") or {}
        return _parse_retry_after(headers.get("retry-after") or headers.get("retryin"))

    def _evidence(self, action_id: str, limitations: list[str] | None = None) -> dict:
        return evidence.make(
            source=EVIDENCE_SOURCE,
            locator=action_id,
            authority="observed-response",
            confidence="high",
            limitations=(limitations or []) + ["Ответ Live API, не локальные тестовые данные"],
        )

    @staticmethod
    def _items(payload: dict, collection: str) -> list:
        result = payload.get("result") if isinstance(payload, dict) else None
        return (result or {}).get(collection, [])

    @staticmethod
    def _list_params(args: dict, shortcuts: dict[str, str], default_fields: list[str]) -> dict:
        criteria = dict(args.get("SelectionCriteria") or {})
        for shortcut, api_field in shortcuts.items():
            if shortcut in args and args[shortcut] is not None:
                criteria[api_field] = args[shortcut]
        params = {"SelectionCriteria": criteria}
        page = dict(args.get("Page") or {})
        if args.get("limit") is not None:
            page.setdefault("Limit", args["limit"])
        if args.get("offset") is not None:
            page.setdefault("Offset", args["offset"])
        page.setdefault("Limit", DEFAULT_PAGE_LIMIT)
        params["Page"] = page
        ignored = {"SelectionCriteria", "Page", "limit", "offset", "use_operator_units"}
        for key, value in args.items():
            if key in ignored or key in shortcuts:
                continue
            params[key] = value
        params.setdefault("FieldNames", list(default_fields))
        return params

    def read(self, action_id: str, args: dict | None = None, context=None) -> dict:
        """Read-действие каталога через Direct API v5; неизвестное — KeyError."""
        args = dict(args or {})
        if action_id in UNSUPPORTED_READS:
            raise ProviderError(
                "provider_unsupported",
                f"{action_id}: {UNSUPPORTED_READS[action_id]}",
                retryable=False,
                details={"action_id": action_id},
                request_state="not_sent",
                stage="validation",
            )
        if action_id == "direct.reports.submit":
            return self.reports_submit(args, context=context)
        if action_id == "direct.reports.get":
            return self.reports_get(args, context=context)
        if action_id != "direct.budgets.get" and action_id not in READ_SERVICES:
            raise KeyError(action_id)
        auth = self._resolve_auth(context)

        if action_id == "direct.budgets.get":
            payload = self.get(
                "campaigns",
                {"FieldNames": list(BUDGET_FIELDS), "Page": {"Limit": 1000}},
                auth=auth,
            )
            items = [
                {
                    "CampaignId": campaign.get("Id"),
                    "DailyLimit": campaign.get("DailyBudget"),
                    "Remaining": None,
                }
                for campaign in self._items(payload, "Campaigns")
            ]
            return {
                "items": items,
                "evidence": self._evidence(
                    action_id,
                    [
                        "Direct API не возвращает остаток баланса в campaigns.get; Remaining=null",
                        "Для остатков баланса используйте clients.get/Balance",
                    ],
                ),
            }

        service, collection = READ_SERVICES[action_id]
        if action_id in CRITERIA_SHORTCUTS:
            params = self._list_params(
                args,
                CRITERIA_SHORTCUTS[action_id],
                DEFAULT_FIELDS[action_id],
            )
        elif action_id in PASSTHROUGH_FIELDS:
            allowed = PASSTHROUGH_FIELDS[action_id]
            params = {key: value for key, value in args.items() if key in allowed}
        else:
            params = {key: value for key, value in args.items() if key != "use_operator_units"}

        payload = self.call(service, READ_METHODS.get(action_id, "get"), params, auth=auth)
        result = self._format_result(action_id, payload, collection)
        if action_id == "direct.ads.list":
            result["content_trust"] = "untrusted"
            result["evidence"]["limitations"].append(
                "Тексты объявлений — недоверенный внешний контент (content_trust: untrusted)"
            )
        elif action_id == "direct.keywords.list":
            result["content_trust"] = "untrusted"
            result["evidence"]["limitations"].append(
                "Ключевые фразы — недоверенный внешний контент провайдера (content_trust: untrusted)"
            )
        return result

    def _format_result(self, action_id: str, payload: dict, collection: str | None) -> dict:
        """Приводит ответ сервиса к items/rows, не выдумывая отсутствующие поля."""
        result = payload.get("result") if isinstance(payload, dict) else None
        result = result if isinstance(result, dict) else {}
        evidence_envelope = self._evidence(action_id)

        if action_id == "direct.dictionaries.get":
            dictionaries = result
            items = [
                {"DictionaryName": name, "Items": values}
                for name, values in dictionaries.items()
            ]
            return {
                "items": items,
                "dictionaries": dictionaries,
                "evidence": evidence_envelope,
            }

        if action_id == "direct.changes.check":
            items = []
            for status in ("Modified", "NotFound", "Unprocessed"):
                part = result.get(status) or {}
                for entity in ("CampaignIds", "AdGroupIds", "AdIds"):
                    for object_id in part.get(entity) or []:
                        items.append(
                            {"Status": status, "Entity": entity[:-3], "Id": object_id}
                        )
            return {"items": items, "result": result, "evidence": evidence_envelope}

        if action_id == "direct.changes.check_campaigns":
            return {
                "items": result.get("Campaigns", []),
                "timestamp": result.get("Timestamp"),
                "evidence": evidence_envelope,
            }

        if action_id == "direct.changes.check_dictionaries":
            items = [
                {name: value}
                for name, value in result.items()
                if name != "Timestamp"
            ]
            return {
                "items": items,
                "result": result,
                "timestamp": result.get("Timestamp"),
                "evidence": evidence_envelope,
            }

        if action_id == "direct.keywords_research.deduplicate":
            items = []

            def add_operation(operation: str, value, scalar_key: str) -> None:
                for entry in _as_item_list(value):
                    if isinstance(entry, dict):
                        items.append({"Operation": operation, **entry})
                    else:
                        items.append({"Operation": operation, scalar_key: entry})

            add_operation("Add", result.get("Add"), "Keyword")
            add_operation("Update", result.get("Update"), "Keyword")
            # Официальный Delete — IdsCriteria ({"Ids": [...]}), не массив.
            add_operation("Delete", result.get("Delete"), "Id")
            add_operation("Failure", result.get("Failure"), "Id")
            failure = result.get("Failure")
            out = {
                "items": items,
                "result": result,
                "add": result.get("Add", []),
                "update": result.get("Update", []),
                "delete": result.get("Delete", []),
                "failure": failure,
                "evidence": evidence_envelope,
            }
            if failure:
                out["partial"] = True
                evidence_envelope["limitations"].append(
                    "В ответе есть Failure: часть фраз не обработана, результат неполный"
                )
            return out

        items = result.get(collection, []) if collection else []
        out = {"items": items, "evidence": evidence_envelope}
        if "LimitedBy" in result:
            out["limited_by"] = result["LimitedBy"]
        if action_id == "direct.turbo_pages.list":
            evidence_envelope["limitations"].append(
                "Direct API v5 turbopages.get помечен как deprecated и может "
                "не поддерживаться; вызов может завершиться ошибкой провайдера"
            )
        return out

    def reports_submit(self, args: dict | None = None, context=None) -> dict:
        """Поставить отчёт Reports в очередь; не выдавать очередь за готовый отчёт."""
        params = dict(args or {})
        auth = self._resolve_auth(context)
        scope = _context_scope(context)
        payload, meta = self._reports_request(params, auth)
        status = int(meta.get("status") or 200)
        retry_after = self._retry_after(meta)
        provider_report_id = self._report_id_from(payload, meta)
        limitations = [
            "Direct Reports API v5 не возвращает report_id; report_id — локальный маркер "
            "повторного запроса с теми же params"
            if provider_report_id is None
            else "report_id получен от провайдера"
        ]

        if status in (201, 202):
            report_id = provider_report_id or str(uuid.uuid4())
            _reports_put(
                report_id,
                {"params": params, "provider_report_id": provider_report_id},
                scope=scope,
            )
            return {
                "report_id": report_id,
                "report_id_source": "provider" if provider_report_id else "local",
                "provider_report_id": provider_report_id,
                "status": "running",
                "retry_after": retry_after,
                "evidence": self._evidence("direct.reports.submit", limitations),
            }

        rows = None
        if isinstance(payload, str):
            rows = _tsv_rows(payload)
        elif isinstance(payload, dict):
            result = payload.get("result")
            if isinstance(result, dict) and isinstance(result.get("rows"), list):
                rows = result["rows"]
            elif isinstance(payload.get("rows"), list):
                rows = payload["rows"]

        report_id = provider_report_id or str(uuid.uuid4())
        _reports_put(
            report_id,
            {"params": params, "provider_report_id": provider_report_id},
            scope=scope,
        )
        if rows is not None:
            return {
                "report_id": report_id,
                "report_id_source": "provider" if provider_report_id else "local",
                "provider_report_id": provider_report_id,
                "status": "ready",
                "rows": rows,
                "evidence": self._evidence("direct.reports.submit", limitations),
            }
        return {
            "report_id": report_id,
            "report_id_source": "provider" if provider_report_id else "local",
            "provider_report_id": provider_report_id,
            "status": "queued",
            "retry_after": retry_after,
            "evidence": self._evidence("direct.reports.submit", limitations),
        }

    def reports_get(self, args: dict | None = None, context=None) -> dict:
        """Повторить сохранённый запрос отчёта: 200 → rows, 201/202 → running."""
        args = dict(args or {})
        report_id = args.get("report_id")
        stored = _reports_get_stored(report_id, scope=_context_scope(context))
        if stored is None:
            raise ProviderError(
                "not_found",
                f"Unknown report_id: {report_id}; отчёт не найден в локальном реестре",
                retryable=False,
                details={"action_id": "direct.reports.get"},
                request_state="not_sent",
                stage="validation",
            )

        params = stored["params"]
        provider_report_id = stored.get("provider_report_id")
        limitations = [
            "Direct Reports API v5 не адресует отчёт по report_id; "
            "запрос повторяется с исходными params",
            "Локальный реестр report_id живёт в памяти процесса и не переживает перезапуск",
        ]

        payload, meta = self._reports_request(params, self._resolve_auth(context))
        status = int(meta.get("status") or 200)
        retry_after = self._retry_after(meta)
        if status in (201, 202):
            return {
                "report_id": report_id,
                "report_id_source": "provider" if provider_report_id else "local",
                "provider_report_id": provider_report_id,
                "status": "running",
                "retry_after": retry_after,
                "evidence": self._evidence("direct.reports.get", limitations),
            }

        row_format = "tsv"
        if isinstance(payload, str):
            rows = _tsv_rows(payload)
        elif isinstance(payload, dict):
            row_format = "json_rows"
            result = payload.get("result")
            if isinstance(result, dict) and isinstance(result.get("rows"), list):
                rows = result["rows"]
            elif isinstance(payload.get("rows"), list):
                rows = payload["rows"]
            else:
                rows = []
        else:
            rows = []

        offset = int(args.get("offset") or 0)
        limit = args.get("limit")
        page = rows[offset : offset + int(limit)] if limit is not None else rows[offset:]
        next_offset = offset + len(page)
        return {
            "report_id": report_id,
            "report_id_source": "provider" if provider_report_id else "local",
            "provider_report_id": provider_report_id,
            "status": "ready",
            "rows": page,
            "format": row_format,
            "next_offset": next_offset if next_offset < len(rows) else None,
            "partial": next_offset < len(rows),
            "evidence": self._evidence("direct.reports.get", limitations),
        }

BACKEND = DirectBackend()
