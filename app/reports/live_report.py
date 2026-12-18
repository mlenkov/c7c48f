"""Сквозной недельный отчёт по источникам.

Период по умолчанию — последняя завершённая календарная неделя (пн–вс, UTC);
его можно задать явно через ``weekly(owner, period={"from": ..., "to": ...})``.

Режим каждого источника берётся из ``MAIS_MCP_PROVIDER_BACKEND`` и
``MAIS_MCP_LIVE_SOURCES``. В live-режиме отчёт никогда не подменяет ответ
провайдера фикстурой: без credential/при внешнем блокере источник получает
``kind="blocked"``, при сбое — ``kind="error"``. Отчёт Direct, который провайдер
ещё готовит, получает ``kind="pending"`` с ``retry_after``: это не данные, и
такой отчёт не попадает в кэш. Фикстура возвращается только при
``backend=fixture`` и всегда снабжена явной пометкой.

Недостающее или нечисловое значение метрики — это неизвестность (``None``), а не
ноль: сумма по нему тоже неизвестна, и KPI показывает «—».
"""

from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timedelta, timezone

from auth.store import STORE
from mais_mcp.handlers import execute_action as handler_execute

DEMO_COUNTER = 12345678
DEMO_GOAL_ID = 258951409
DEFAULT_CACHE_TTL = 60
CALLIBRI_PAGE_LIMIT = 5000

# Неделя отчёта — календарная (пн–вс) в UTC. Провайдеры считают дни в часовом
# поясе аккаунта, поэтому границы недели — допущение отчёта, а не факт провайдера.
PERIOD_LABEL = "последняя полная неделя (пн–вс, UTC)"
PERIOD_LIMITATION = (
    "Границы недели — UTC; Директ и Метрика считают дни в часовом поясе аккаунта"
)

# Статусы отчёта Direct, означающие «ещё готовится», а не данные.
PENDING_STATUSES = frozenset({"running", "queued", "pending"})

_CACHE: dict[tuple[str, str, str], tuple[float, dict]] = {}
_CACHE_LOCK = threading.Lock()

SOURCE_LABELS = {
    "metrica": "Яндекс Метрика",
    "direct": "Яндекс Директ",
    "callibri": "Callibri",
}

# Ошибки, которые означают «доступа ещё нет», а не сбой работающего источника.
_BLOCKER_MARKERS = (
    "not configured",
    "yandex_folder_id",
    "encryption key",
    "credential",
    "error 58",
    "незавершенная регистрация",
    "незавершённая регистрация",
    "permissiondenied",
    "0 счётчиков",
)
# Коды, которые всегда означают отсутствие доступа.
_BLOCKER_CODES = {"reauth_required", "forbidden"}
# Коды, для которых текст ошибки решает, блокер это или сбой. Ошибки валидации
# (например, «counter_id is required») в это множество не входят: это не доступ.
_PROVIDER_CODES = {
    "provider_unavailable",
    "provider_error",
    "provider_unsupported",
    "quota_exceeded",
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def last_completed_week(now: datetime | None = None) -> dict:
    """Последняя завершённая календарная неделя (пн–вс) в UTC.

    В воскресенье текущая неделя ещё не закончилась, поэтому берётся
    предыдущая: окно всегда заканчивается в воскресенье до текущего дня.
    """
    today = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).date()
    end = today - timedelta(days=today.weekday() + 1)
    start = end - timedelta(days=6)
    return {"from": start.isoformat(), "to": end.isoformat()}


def _normalize_period(period: dict | None) -> dict:
    if not period:
        return last_completed_week()
    return {"from": str(period["from"]), "to": str(period["to"])}


def _config() -> tuple[str, set[str]]:
    backend = os.environ.get("MAIS_MCP_PROVIDER_BACKEND", "fixture")
    live = {x.strip() for x in os.environ.get("MAIS_MCP_LIVE_SOURCES", "").split(",") if x.strip()}
    return backend, live


def _is_live(source: str, backend: str, live_sources: set[str]) -> bool:
    return backend == "live" or source in live_sources


def _metrica_connection(owner: str) -> dict | None:
    for c in STORE.connections_for(owner, "metrica"):
        if str(c.get("account_ref")) == str(DEMO_COUNTER):
            return c
    conns = STORE.connections_for(owner, "metrica")
    return conns[0] if conns else None


def _direct_connection(owner: str) -> dict | None:
    conns = STORE.connections_for(owner, "direct")
    return conns[0] if conns else None


def _callibri_connection(owner: str) -> dict | None:
    conns = STORE.connections_for(owner, "callibri")
    return conns[0] if conns else None


def _read(owner: str, action_id: str, connection_id: str | None, arguments: dict) -> dict:
    STORE.mark_knowledge(owner, action_id)
    return handler_execute(
        {
            "action_id": action_id,
            "connection_id": connection_id,
            "mode": "read",
            "input": arguments,
        },
        {"owner": owner},
    )


def _total(rows: list[dict], key: str):
    """Сумма числовых значений по ключу.

    Пустой список даёт ``0`` (пустой отчёт — честный ноль). Отсутствующее
    (``None``, пустая ячейка) или нечисловое значение делает сумму
    неизвестной — ``None``, а не ноль: выдумывать значение нельзя.
    """
    values: list[float] = []
    for row in rows:
        raw = row.get(key)
        if raw is None or raw == "":
            return None
        try:
            values.append(float(raw))
        except (TypeError, ValueError):
            return None
    value = sum(values, 0.0)
    return int(value) if value.is_integer() else value


def _entry(kind: str, label: str, **fields) -> dict:
    return {"kind": kind, "label": label, **fields}


def _blocked(label: str, reason: str, *, code: str | None = None) -> dict:
    return _entry(
        "blocked",
        label,
        reason=reason,
        code=code,
        retryable=False,
        limitations=[f"{label}: {reason}"],
    )


def _fixture_empty(label: str) -> dict:
    reason = "fixture backend: нет подключения, данные не от провайдера"
    return _entry("fixture", label, reason=reason, limitations=[reason])


def _is_blocker(code: str, message: str) -> bool:
    """«Доступа ещё нет» — только для провайдерных кодов и явных блокеров."""
    if code in _BLOCKER_CODES:
        return True
    if code not in _PROVIDER_CODES:
        return False
    lowered = message.lower()
    return any(marker in lowered for marker in _BLOCKER_MARKERS)


def _error_details(exc: Exception) -> tuple[str, bool, str]:
    code = str(getattr(exc, "code", "") or "provider_error")
    details = getattr(exc, "details", {}) or {}
    retryable = bool(details.get("retryable", getattr(exc, "retryable", False)))
    message = str(getattr(exc, "message", "") or str(exc) or exc.__class__.__name__)
    return code, retryable, message


def _failure(label: str, exc: Exception) -> dict:
    code, retryable, message = _error_details(exc)
    if _is_blocker(code, message):
        return _blocked(label, message, code=code)
    return _entry(
        "error",
        label,
        reason=message,
        code=code,
        retryable=retryable,
        limitations=[f"{label}: {message}"],
    )


def _legacy_error(out: dict, label: str) -> dict | None:
    error = out.get("error") if isinstance(out, dict) else None
    if not error:
        return None
    if isinstance(error, dict):
        code = str(error.get("code") or "provider_error")
        message = str(error.get("message") or code)
        retryable = bool(error.get("retryable", False))
    else:
        code, message, retryable = "provider_error", str(error), False
    if _is_blocker(code, message):
        return _blocked(label, message, code=code)
    return _entry("error", label, reason=message, code=code, retryable=retryable,
                  limitations=[f"{label}: {message}"])


def _pending(label: str, report_id: str | None, result: dict, evidence: dict | None) -> dict:
    """Отчёт ещё готовится у провайдера: данных нет, повторить через retry_after."""
    retry_after = result.get("retry_after")
    if isinstance(retry_after, bool) or not isinstance(retry_after, (int, float)):
        retry_after = None
    status = result.get("status")
    if retry_after is None:
        wait = "повторите запрос позже"
    else:
        wait = f"повторите через {int(retry_after)} с"
    reason = (
        f"Direct: отчёт ещё готовится у провайдера (status={status}); {wait}"
    )
    return _entry(
        "pending",
        label,
        reason=reason,
        report_id=report_id,
        retry_after=retry_after,
        retryable=True,
        evidence=evidence,
        limitations=[reason],
    )


def _kpi_limitations(label: str, totals: dict, rows: list) -> list[str]:
    limitations: list[str] = []
    if not rows:
        limitations.append(f"{label}: отчёт за период пуст (0 строк)")
    for key, value in totals.items():
        if value is None:
            limitations.append(
                f"{label}: сумма «{key}» недоступна — в ответе провайдера есть "
                "строки без числового значения"
            )
    return limitations


def _metrica_report(owner: str, live: bool, window: dict) -> dict:
    label = SOURCE_LABELS["metrica"]
    conn = _metrica_connection(owner)
    if conn is None:
        return (_blocked(label, "Метрика: нет подключения (нужен OAuth-токен и счётчик)")
                if live else _fixture_empty(label))
    counter = DEMO_COUNTER
    if conn and str(conn.get("account_ref") or "").isdigit():
        counter = int(conn["account_ref"])
    arguments = {
        "counter_id": counter,
        "date_from": window["from"],
        "date_to": window["to"],
    }
    if counter == DEMO_COUNTER:
        arguments["goal_id"] = DEMO_GOAL_ID
    else:
        arguments["goal_name"] = "lead"
    try:
        out = _read(owner, "metrica.reports.get",
                    conn["connection_id"] if conn else None, arguments)
    except Exception as exc:  # noqa: BLE001 — любая ошибка становится состоянием
        return _failure(label, exc)
    legacy = _legacy_error(out, label)
    if legacy:
        return legacy
    rows = (out.get("result") or {}).get("rows") or []
    visits = _total(rows, "Visits")
    leads = _total(rows, "Goals")
    result = _entry(
        "live" if live else "fixture",
        label,
        visits=visits,
        leads=leads,
        counter_id=counter,
        rows=rows,
        evidence=out.get("evidence"),
    )
    if not live:
        result["reason"] = "fixture backend: данные не от провайдера"
        result["limitations"] = [result["reason"]]
    else:
        result["limitations"] = _kpi_limitations(label, {"Visits": visits, "Goals": leads}, rows)
    return result


def _direct_report(owner: str, live: bool, window: dict) -> dict:
    label = SOURCE_LABELS["direct"]
    conn = _direct_connection(owner)
    if conn is None:
        return (_blocked(label, "Direct: нет подключения (нужен OAuth-токен)")
                if live else _fixture_empty(label))
    connection_id = conn["connection_id"]
    try:
        submitted = _read(
            owner, "direct.reports.submit", connection_id,
            {
                "SelectionCriteria": {"DateFrom": window["from"], "DateTo": window["to"]},
                "FieldNames": ["Date", "Clicks", "Cost"],
                "ReportName": "mais-mcp-weekly",
                "ReportType": "CAMPAIGN_PERFORMANCE_REPORT",
                "DateRangeType": "CUSTOM_DATE",
                "Format": "TSV",
                "IncludeVAT": "YES",
            },
        )
        legacy = _legacy_error(submitted, label)
        if legacy:
            return legacy
        submitted_result = submitted.get("result") or {}
        got = _read(owner, "direct.reports.get", connection_id,
                    {"report_id": submitted_result.get("report_id")})
    except Exception as exc:  # noqa: BLE001
        return _failure(label, exc)
    legacy = _legacy_error(got, label)
    if legacy:
        return legacy
    result_data = got.get("result") or {}
    # Отчёт без строк — не данные: он либо готовится, либо ответ непонятен.
    status = result_data.get("status")
    if status in PENDING_STATUSES:
        return _pending(label, result_data.get("report_id"), result_data, got.get("evidence"))
    if status is not None and status != "ready":
        reason = f"Direct: отчёт вернул неизвестный статус «{status}», данные не получены"
        return _entry(
            "error",
            label,
            reason=reason,
            code="provider_error",
            retryable=False,
            evidence=got.get("evidence"),
            limitations=[reason],
        )
    if "rows" not in result_data:
        reason = "Direct: в ответе отчёта нет строк (rows) и статуса — данные не получены"
        return _entry(
            "error",
            label,
            reason=reason,
            code="provider_error",
            retryable=False,
            evidence=got.get("evidence"),
            limitations=[reason],
        )
    rows = result_data.get("rows") or []
    cost = _total(rows, "Cost")
    clicks = _total(rows, "Clicks")
    result = _entry(
        "live" if live else "fixture",
        label,
        cost=cost,
        clicks=clicks,
        rows=rows,
        evidence=got.get("evidence"),
    )
    if not live:
        result["reason"] = "fixture backend: данные не от провайдера"
        result["limitations"] = [result["reason"]]
    else:
        result["limitations"] = _kpi_limitations(label, {"Cost": cost, "Clicks": clicks}, rows)
    return result


def _callibri_report(owner: str, live: bool, window: dict) -> dict:
    label = SOURCE_LABELS["callibri"]
    conn = _callibri_connection(owner)
    if conn is None:
        return (_blocked(label, "Callibri: нет подключения (нужны email, токен и site_id)")
                if live else _fixture_empty(label))
    arguments = {
        "date_from": window["from"], "date_to": window["to"], "limit": CALLIBRI_PAGE_LIMIT,
    }
    connection_id = conn["connection_id"]
    try:
        # Звонки и лиды — разные действия: calls.list после фильтрации содержит
        # только звонки, поэтому лиды берутся из leads.list.
        calls = _read(owner, "callibri.calls.list", connection_id, dict(arguments))
        leads = _read(owner, "callibri.leads.list", connection_id, dict(arguments))
    except Exception as exc:  # noqa: BLE001
        return _failure(label, exc)
    for out in (calls, leads):
        legacy = _legacy_error(out, label)
        if legacy:
            return legacy
    calls_data = calls.get("result") or {}
    leads_data = leads.get("result") or {}
    call_items = calls_data.get("items") or []
    lead_items = leads_data.get("items") or []
    calls_total = calls_data.get("total", len(call_items))
    leads_total = leads_data.get("total", len(lead_items))
    limitations: list[str] = []
    if calls_data.get("partial"):
        limitations.append(
            f"Callibri: звонки собраны не полностью ({len(call_items)} из {calls_total})"
        )
    if leads_data.get("partial"):
        limitations.append(
            f"Callibri: лиды собраны не полностью ({len(lead_items)} из {leads_total}) — "
            "дневной ряд по лидам может быть неполным"
        )
    result = _entry(
        "live" if live else "fixture",
        label,
        total=calls_total,
        leads=leads_total,
        items=call_items,
        lead_items=lead_items,
        evidence=calls.get("evidence"),
        evidence_leads=leads.get("evidence"),
        content_trust=leads.get("content_trust") or calls.get("content_trust"),
    )
    if not live:
        result["reason"] = "fixture backend: данные не от провайдера"
        result["limitations"] = [result["reason"]]
    else:
        result["limitations"] = limitations
    return result


def _lead_series(metrica: dict, callibri: dict) -> list[dict]:
    """Лиды по дням: Метрика (достижения цели) + Callibri (лиды из leads.list)."""
    buckets: dict[str, dict] = {}

    def slot(day: str) -> dict:
        return buckets.setdefault(
            day, {"date": day, "sources": {"metrica": 0, "callibri": 0}}
        )

    for row in metrica.get("rows") or []:
        if row.get("Goals") is None:
            # День без значения метрики не показываем как ноль.
            continue
        day = str(row.get("Date") or "")[:10]
        if day:
            slot(day)["sources"]["metrica"] += int(float(row["Goals"] or 0))
    for item in callibri.get("lead_items", callibri.get("items")) or []:
        day = str(item.get("date") or item.get("call_date") or item.get("start_time") or "")[:10]
        if day and item.get("is_lid"):
            slot(day)["sources"]["callibri"] += 1
    return [buckets[day] for day in sorted(buckets)]


def cache_ttl() -> int:
    """TTL кэша отчёта в секундах; 0 отключает кэш."""
    raw = os.environ.get("MAIS_MCP_REPORT_CACHE_TTL", str(DEFAULT_CACHE_TTL))
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return DEFAULT_CACHE_TTL


def clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def _cache_key(owner: str, window: dict) -> tuple[str, str, str]:
    return (owner, window["from"], window["to"])


def weekly_cached(owner: str, *, refresh: bool = False, period: dict | None = None) -> dict:
    """Недельный отчёт с коротким TTL-кэшем.

    ``refresh`` обходит кэш. Отчёт, в котором есть источник ``pending``
    (провайдер ещё готовит данные), не кэшируется: следующий запрос снова
    спрашивает провайдера.
    """
    ttl = cache_ttl()
    key = _cache_key(owner, _normalize_period(period))
    if ttl > 0 and not refresh:
        with _CACHE_LOCK:
            hit = _CACHE.get(key)
        if hit is not None and (time.monotonic() - hit[0]) < ttl:
            return hit[1]
    report = weekly(owner, period=period)
    if ttl > 0 and not report.get("pending"):
        with _CACHE_LOCK:
            _CACHE[key] = (time.monotonic(), report)
    return report


def weekly(owner: str, period: dict | None = None) -> dict:
    """Отчёт за последнюю завершённую неделю или за явный ``period``."""
    backend, live_sources = _config()
    window = _normalize_period(period)
    metrica = _metrica_report(owner, _is_live("metrica", backend, live_sources), window)
    direct = _direct_report(owner, _is_live("direct", backend, live_sources), window)
    callibri = _callibri_report(owner, _is_live("callibri", backend, live_sources), window)
    sources = {"metrica": metrica, "direct": direct, "callibri": callibri}
    limitations: list[str] = []
    if any(source["kind"] == "live" for source in sources.values()):
        limitations.append(PERIOD_LIMITATION)
    for source in sources.values():
        for item in source.get("limitations") or []:
            if item not in limitations:
                limitations.append(item)
    return {
        "period": dict(window),
        "period_label": PERIOD_LABEL,
        "generated_at": _now_iso(),
        "metrica": metrica,
        "direct": direct,
        "callibri": callibri,
        "pending": any(source["kind"] == "pending" for source in sources.values()),
        "limitations": limitations,
        "series": _lead_series(metrica, callibri),
        "error": next(
            ({"code": source.get("code"), "reason": source.get("reason"),
              "retryable": source.get("retryable")}
             for source in sources.values() if source["kind"] == "error"),
            None,
        ),
    }
