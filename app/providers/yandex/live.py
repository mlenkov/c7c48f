"""Живые адаптеры Яндекс API.

Токены читаются только из зашифрованного SecretStore; в ответы и логи не попадают.
Выбор бэкенда: MAIS_MCP_PROVIDER_BACKEND=fixture|live (по умолчанию fixture).

Известные внешние блокеры на 2026-11-30:
- Direct API v5 error 58 «Незавершенная регистрация» — нужна заявка приложения
  в интерфейсе Директа и её подтверждение Яндексом;
- в аккаунте demo-owner 0 счётчиков Метрики;
- Wordstat API требует folder ID и API-ключ Yandex Cloud.
Эти условия не обходятся кодом.
"""

from __future__ import annotations

import contextvars
import os
import threading
import time
from pathlib import Path

ACTIVE_TOKEN_REF = contextvars.ContextVar("mais_mcp_token_ref", default="yandex-direct-token")
ACTIVE_CLIENT_LOGIN = contextvars.ContextVar("mais_mcp_client_login", default="")

from auth.secrets import SecretStore
from mais_mcp import evidence
from providers.yandex.common import ProviderUnavailable, request_json
from providers.yandex.direct import DirectBackend, _tsv_rows
from providers.yandex.wordstat import WordstatBackend

ROOT = Path(__file__).resolve().parents[2]
KEY_FILE = ROOT / ".secrets" / "encryption.key"
METRICA_MGMT = "https://api-metrika.yandex.net/management/v1"
METRICA_STAT = "https://api-metrika.yandex.net/stat/v1/data"
DEFAULT_CAMPAIGN_FIELDS = ["Id", "Name", "Status", "Type", "Strategy", "StartDate"]


def _key() -> str:
    env = os.environ.get("MAIS_MCP_TOKEN_ENCRYPTION_KEY")
    if env:
        return env
    if KEY_FILE.is_file():
        return KEY_FILE.read_text(encoding="utf-8").strip()
    return ""


_TOKEN_TTL_SECONDS = 60
_token_cache: dict[str, tuple[float, float, str]] = {}
_token_lock = threading.Lock()


def _token(name: str) -> str:
    """Токен из SecretStore с кэшем на 60 с; файл изменился — перечитать."""
    path = ROOT / ".secrets" / f"{name}.enc"
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = 0.0
    now = time.monotonic()
    with _token_lock:
        cached = _token_cache.get(name)
        if cached and cached[0] == mtime and now - cached[1] < _TOKEN_TTL_SECONDS:
            return cached[2]
    key = _key()
    if not key:
        raise ProviderUnavailable("Token encryption key is not configured")
    value = SecretStore(path, key).get("access_token")
    if not value:
        raise ProviderUnavailable(f"Provider token '{name}' is not configured")
    with _token_lock:
        if len(_token_cache) >= 256:
            oldest = min(_token_cache, key=lambda k: _token_cache[k][1])
            _token_cache.pop(oldest, None)
        _token_cache[name] = (mtime, now, value)
    return value


def clear_token_cache() -> None:
    with _token_lock:
        _token_cache.clear()


class LiveBackend:
    def _direct(self, service: str, params: dict):
        return DirectBackend(
            token=_token(ACTIVE_TOKEN_REF.get()),
            client_login=ACTIVE_CLIENT_LOGIN.get(),
        ).get(service, params)

    def _direct_reports(self, params: dict):
        return DirectBackend(
            token=_token(ACTIVE_TOKEN_REF.get()),
            client_login=ACTIVE_CLIENT_LOGIN.get(),
        ).reports(params)

    def _metrica(self, path: str, params: dict | None = None):
        return request_json(
            METRICA_MGMT + path, token=_token(ACTIVE_TOKEN_REF.get()),
            auth_header="OAuth", params=params, data=None,
        )

    def _ev(self, locator: str, limitations: list[str] | None = None) -> dict:
        return evidence.make(
            source="live://yandex-api",
            locator=locator,
            authority="observed-response",
            confidence="high",
            limitations=(limitations or []) + ["Ответ Live API, не локальные тестовые данные"],
        )

    def campaigns_list(self, args: dict) -> dict:
        params = {
            key: args[key]
            for key in ("FieldNames", "SelectionCriteria", "Page", "UnifiedCampaignFieldNames")
            if key in args
        }
        params.setdefault("SelectionCriteria", {})
        params.setdefault("FieldNames", list(DEFAULT_CAMPAIGN_FIELDS))
        params.setdefault("Page", {"Limit": args.get("limit", 50)})
        data = self._direct("campaigns", params)
        return {"items": data.get("result", {}).get("Campaigns", []), "evidence": self._ev("direct.campaigns")}

    def ads_list(self, args: dict) -> dict:
        criteria = {}
        if args.get("campaign_id"):
            criteria["CampaignIds"] = [args["campaign_id"]]
        params = {
            "SelectionCriteria": criteria,
            "FieldNames": ["Id", "CampaignId", "Title", "Text", "State"],
        }
        params["Page"] = args.get("Page") or {"Limit": args.get("limit", 50)}
        data = self._direct("ads", params)
        return {
            "items": data.get("result", {}).get("Ads", []),
            "evidence": self._ev("direct.ads", ["Тексты объявлений — недоверенный внешний контент"]),
            "content_trust": "untrusted",
        }

    def reports_get(self, args: dict) -> dict:
        raw = self._direct_reports({
            "SelectionCriteria": {"DateFrom": args["date_from"], "DateTo": args["date_to"]},
            "FieldNames": ["Date", "Impressions", "Clicks", "Cost"],
            "ReportName": "mais-mcp-report",
            "ReportType": "CAMPAIGN_PERFORMANCE_REPORT",
            "DateRangeType": "CUSTOM_DATE",
            "Format": "TSV",
            "IncludeVAT": "YES",
            "ProcessingMode": "auto",
        })
        rows = _tsv_rows(raw) if isinstance(raw, str) else []
        return {
            "rows": rows,
            "period": {"from": args["date_from"], "to": args["date_to"]},
            "evidence": self._ev("direct.reports", ["Отчёт Direct в формате TSV; поля Cost — строки"]),
        }

    def budgets_get(self, args: dict) -> dict:
        data = self._direct("campaigns", {
            "SelectionCriteria": {},
            "FieldNames": ["Id", "Name", "DailyBudget", "DailyBudgetMode"],
            "Page": {"Limit": 1000},
        })
        items = [
            {"CampaignId": c.get("Id"), "DailyLimit": c.get("DailyBudget"), "Remaining": None}
            for c in data.get("result", {}).get("Campaigns", [])
        ]
        return {
            "items": items,
            "evidence": self._ev("direct.budgets", [
                "Direct API не возвращает остаток баланса в campaigns.get; Remaining=null",
                "Для остатков баланса используйте clients.get/Balance",
            ]),
        }

    def counters_list(self, args: dict) -> dict:
        data = self._metrica("/counters")
        return {"items": data.get("counters", []), "evidence": self._ev("metrica.counters")}

    def goals_list(self, args: dict) -> dict:
        counter_id = args.get("counter_id")
        if not counter_id:
            raise ProviderUnavailable("counter_id is required for live goals.list")
        data = self._metrica(f"/counter/{counter_id}/goals")
        return {"items": data.get("goals", []), "evidence": self._ev("metrica.goals")}

    def reports_get_metrica(self, args: dict) -> dict:
        goal = args.get("goal_name", "lead")
        goal_id = args.get("goal_id")
        if not goal_id and str(goal).isdigit():
            goal_id = int(goal)
        if not goal_id:
            goals = self.goals_list({"counter_id": args["counter_id"]})["items"]
            match = next((g for g in goals if g.get("name") == goal), None)
            if match:
                goal_id = match.get("id")
        goal_metric = f"ym:s:goal{goal_id}reaches" if goal_id else f"ym:s:goal{goal}reaches"
        data = request_json(
            METRICA_STAT, token=_token(ACTIVE_TOKEN_REF.get()), auth_header="OAuth",
            data=None,
            params={
                "ids": args["counter_id"],
                "metrics": f"ym:s:visits,{goal_metric}",
                "dimensions": "ym:s:date",
                "date1": args["date_from"], "date2": args["date_to"],
                "limit": 10000,
            },
        )
        rows = []
        for item in data.get("data", []):
            dims = item.get("dimensions", [])
            metrics = item.get("metrics", [])
            rows.append({
                "Date": dims[0].get("name") if dims else None,
                "Visits": metrics[0] if metrics else 0,
                "Goals": metrics[1] if len(metrics) > 1 else 0,
                "GoalName": goal,
            })
        return {
            "rows": rows, "goal_name": goal,
            "evidence": self._ev("metrica.reports", [
                "Маппинг цели lead задаётся контекстом проекта и не подтверждён провайдером",
            ]),
        }

    def regions_tree_get(self, args: dict) -> dict:
        return WordstatBackend().regions_tree(args)

    def regions_resolve(self, args: dict) -> dict:
        tree = self.regions_tree_get({})["regions"]
        name = args.get("name", "").lower()
        hits = []
        for rid, info in (tree if isinstance(tree, dict) else {}).items():
            if name in str(info.get("name", "")).lower():
                hits.append({"region_id": rid, "name": info.get("name"), "path": info.get("path")})
        return {"regions": hits, "evidence": self._ev("wordstat.regions.resolve")}

    def simulated_write(self, args: dict) -> dict:
        return {
            "status": "applied",
            "artifact": {"simulated": True, "provider_call": False, **args},
            "evidence": self._ev("simulated_write", ["Реальная запись не выполнялась"]),
        }


BACKEND = LiveBackend()
