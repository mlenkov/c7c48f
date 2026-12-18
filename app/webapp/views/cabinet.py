"""Разделы личного кабинета."""

from __future__ import annotations

from flask import Blueprint, current_app, render_template, request
from markupsafe import Markup

from auth import oauth_apps
from catalog import loader
from integrations import registry
from reports import live_report, public_data
from storage import cabinet as store
from webapp import charts
from webapp.navigation import page_context
from webapp.security import current_owner, login_required

bp = Blueprint("cabinet", __name__)

SOURCE_SUMMARY = registry.source_summaries()


def cabinet(owner: str, active: str, title: str, template: str, **context):
    return render_template(template, title=title,
                           **page_context(owner, active), **context)


@bp.get("/integrations")
@login_required
def integrations():
    owner = current_owner()
    grouped = store.connections_by_source(owner)
    oauth_ready = {
        code: store.oauth_available(code) and oauth_apps.configured(code)
        for code in store.SOURCE_ORDER
    }
    groups = []
    for code in store.SOURCE_ORDER:
        rows = grouped.get(code, [])
        builtin = not registry.get(code).requires_connection
        if not rows and not builtin:
            continue
        meta = store.SOURCES[code]
        issues = sum(1 for r in rows
                     if (r.get("validation_state") or "") in ("failed", "reauth_required"))
        unchecked = sum(1 for r in rows if (r.get("validation_state") or "unchecked") == "unchecked")
        groups.append({
            "code": code, "label": meta["label"], "category": meta["category"],
            "oauth": store.oauth_available(code),
            "code_flow": oauth_ready[code] and not oauth_apps.web_redirect(code),
            "issues": issues, "unchecked": unchecked, "builtin": builtin,
            "rows": [{"id": r["connection_id"], "label": r["label"],
                      "account_ref": r.get("account_ref") or "",
                      "message": r.get("validation_message") or "",
                      "auth_type": r.get("auth_type") or "manual",
                      "expires_at": r.get("expires_at") or "",
                      "validation_state": r.get("validation_state") or "unchecked",
                      "checked_at": r.get("checked_at") or ""} for r in rows],
        })
    sources = [{"code": c, "label": store.SOURCES[c]["label"],
                "category": store.SOURCES[c]["category"],
                "oauth": oauth_ready[c],
                "code_flow": oauth_ready[c] and not oauth_apps.web_redirect(c),
                "auth_kind": registry.get(c).auth.kind,
                "connect_flow": registry.get(c).auth.connect_flow,
                "auth_fields": [
                    {"key": f.key, "label": f.label, "type": f.type,
                     "required": f.required, "secret": f.secret,
                     "inputmode": f.inputmode}
                    for f in registry.get(c).auth.fields
                ]} for c in store.SOURCE_ORDER]
    categories = sorted({s["category"] for s in sources})
    diagnostics = []
    for code in store.SOURCE_ORDER:
        rows = grouped.get(code, [])
        diagnostics.append({"label": store.SOURCES[code]["label"], "accounts": len(rows),
                            "check": "—" if not rows else "частично",
                            "issues": sum(1 for r in rows
                                          if (r.get("validation_state") or "") != "verified")})
    connected = (request.args.get("connected") or "").strip()
    connected_source = next((s for s in sources if s["code"] == connected), None)
    connected_rows = (grouped.get(connected) or []) if connected else []
    connected_row_id = connected_rows[-1]["connection_id"] if connected_rows else ""
    base = (current_app.config.get("PUBLIC_BASE") or request.url_root).rstrip("/")
    mcp_url = base + "/mcp"
    return cabinet(owner, "integrations", "Интеграции", "cabinet/integrations.html",
                   total=sum(len(v) for v in grouped.values()), groups=groups,
                   sources=sources, diagnostics=diagnostics,
                   categories=categories,
                   connected_source=connected_source,
                   connected_row_id=connected_row_id,
                   mcp_url=mcp_url)


@bp.get("/projects")
@login_required
def projects():
    owner = current_owner()
    rows = [{"id": p["project_id"], "name": p["name"], "description": p["description"] or "—",
             "count": len(p["account_ids"])} for p in store.projects(owner)]
    connections = [{"id": c["connection_id"], "label": c["label"],
                    "source_label": c["source_label"]} for c in store.connections(owner)]
    return cabinet(owner, "projects", "Проекты", "cabinet/projects.html",
                   projects=rows, connections=connections)


@bp.get("/agent")
@login_required
def agent():
    owner = current_owner()
    tokens = [{"id": t["token_id"], "name": t["name"], "prefix": t["prefix"],
               "created": t["created_at"][:19].replace("T", " "),
               "expires": t["expires_label"]} for t in store.tokens(owner)]
    base = current_app.config.get("PUBLIC_BASE") or request.url_root.rstrip("/")
    return cabinet(owner, "agent", "Подключения", "cabinet/agent.html",
                   tokens=tokens, stats=store.token_stats(owner, ""), base_url=base)


@bp.get("/catalog")
@login_required
def catalog():
    owner = current_owner()
    grouped = store.connections_by_source(owner)
    sources = [{"code": c, "label": store.SOURCES[c]["label"],
                "summary": SOURCE_SUMMARY.get(c, ""), "connected": bool(grouped.get(c)),
                "count": len(grouped.get(c, []))} for c in store.SOURCE_ORDER]
    actions = []
    for action_id, data in sorted(loader.load_actions().items()):
        actions.append({"id": action_id, "description": data.get("description", ""),
                        "tags": (data.get("tags") or [])[:4], "source": data.get("source", "")})
    return cabinet(owner, "catalog", "Каталог действий", "cabinet/catalog.html",
                   sources=sources, actions=actions)


@bp.get("/activity")
@login_required
def activity():
    owner = current_owner()
    events = [{"at": (e["at"] or "").replace("T", " ").replace("Z", ""),
               "tool": e.get("tool") or "—", "event": e.get("event") or "—",
               "action_id": e.get("action_id") or "—", "mode": e.get("mode") or "—",
               "outcome": e.get("outcome") or "—"} for e in store.activity(owner, 50)]
    return cabinet(owner, "activity", "Журнал активности", "cabinet/activity.html",
                   events=events)


# Состояния источника в отчёте (reports/live_report.py). pending — провайдер
# ещё готовит данные (отчёт Direct): это не live-данные и не ошибка.
REPORT_STATE_LABELS = {
    "live": "Live", "fixture": "Демо", "blocked": "Ожидает доступ", "error": "Ошибка",
    "pending": "Готовится",
}
REPORT_STATE_TONES = {
    "live": "success", "fixture": "neutral", "blocked": "warning", "error": "error",
    "pending": "warning",
}
REPORT_SERIES = {"metrica": "Метрика", "callibri": "Callibri"}


def _fmt(value) -> str:
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        value = int(value) if value.is_integer() else value
    if isinstance(value, int):
        return f"{value:,}".replace(",", " ")
    return str(value)


def _kpi(source: dict, key: str) -> str:
    """Число KPI или «—»: неизвестное значение не подменяется нулём."""
    value = _metric_value(source, key)
    return "—" if value is None else _fmt(value)


def _report_value(code: str, source: dict) -> str:
    # Числа показываем только для данных провайдера или помеченной фикстуры;
    # blocked/error/pending — это состояния, а не значения.
    if source.get("kind") not in ("live", "fixture"):
        return "—"
    if code == "metrica":
        return f"{_kpi(source, 'visits')} визитов · {_kpi(source, 'leads')} лидов"
    if code == "direct":
        return f"{_kpi(source, 'cost')} ₽ · {_kpi(source, 'clicks')} кликов"
    return f"{_kpi(source, 'total')} звонков · {_kpi(source, 'leads')} лидов"


def _metric_value(source: dict, key: str):
    """Значение KPI или None, если его нельзя показывать как факт."""
    state = source.get("kind")
    if state not in ("live", "fixture"):
        return None
    value = source.get(key)
    if value is None:
        return None
    if state == "fixture" and not value:
        return None
    return value


def _card_value(source: dict, key: str, template: str) -> str:
    value = _metric_value(source, key)
    return "—" if value is None else template.format(_fmt(value))


def _metric_hint(template: str, source: dict, key: str) -> str:
    """Подпись к карточке: неизвестная метрика не подменяется нулём."""
    return template.format(_kpi(source, key))


def _report_cards(report: dict) -> list[dict]:
    metrica, direct, callibri = report["metrica"], report["direct"], report["callibri"]

    def card(title: str, source: dict, value: str, hint: str) -> dict:
        state = source.get("kind", "unknown")
        suffix = source.get("reason") if state in ("blocked", "error", "pending") else hint
        return {"title": title, "value": value,
                "hint": f"{REPORT_STATE_LABELS.get(state, state)} · {suffix or '—'}"}

    return [
        card("Визиты Метрики", metrica, _card_value(metrica, "visits", "{}"),
             _metric_hint("цель: {} лидов", metrica, "leads")),
        card("Расход Директа", direct, _card_value(direct, "cost", "{} ₽"),
             _metric_hint("клики: {}", direct, "clicks")),
        card("Звонки Callibri", callibri, _card_value(callibri, "total", "{}"),
             _metric_hint("лиды: {}", callibri, "leads")),
        {"title": "Период",
         "value": f"{report['period']['from']} — {report['period']['to']}",
         "hint": report.get("period_label") or "недельный срез"},
    ]


@bp.get("/reports")
@login_required
def reports():
    owner = current_owner()
    refresh = request.args.get("refresh") == "1"
    report = live_report.weekly_cached(owner, refresh=refresh)
    labels = REPORT_SERIES
    colors = {code: public_data.COLORS[code] for code in labels}
    series = report.get("series") or []
    totals = {code: sum(row["sources"].get(code, 0) for row in series) for code in labels}
    whole = sum(totals.values()) or 1
    series_cards = [
        {"code": code, "label": labels[code],
         "total": _fmt(totals[code]),
         "share": round(totals[code] / whole * 100, 1)}
        for code in labels
    ]
    rows = [
        {"code": code, "label": source["label"],
         "state": source.get("kind", "unknown"),
         "state_label": REPORT_STATE_LABELS.get(source.get("kind"), source.get("kind")),
         "tone": REPORT_STATE_TONES.get(source.get("kind"), "neutral"),
         "value": _report_value(code, source),
         "note": source.get("reason") or (
             "данные провайдера" if source.get("kind") == "live"
             else "локальная фикстура, не данные провайдера")}
        for code, source in (("metrica", report["metrica"]),
                             ("direct", report["direct"]),
                             ("callibri", report["callibri"]))
    ]
    return cabinet(
        owner, "reports", "Недельный отчёт", "cabinet/reports.html",
        report=report, rows=rows, cards=_report_cards(report),
        series_labels=labels, series_colors=colors,
        svg_leads=Markup(charts.svg_stacked(series, list(labels), colors, "bars")),
        svg_share=Markup(charts.svg_stacked(series, list(labels), colors, "share")),
        axis_leads=Markup(charts.axis_labels(series, totals=True, count=5)),
        series_cards=series_cards, has_series=bool(series),
        generated=report["generated_at"][:19].replace("T", " "),
    )


@bp.get("/feedback")
@login_required
def feedback():
    owner = current_owner()
    items = [{"kind": i["kind"], "title": i["title"], "happened": i["happened"],
              "created_at": (i["created_at"] or "")[:19].replace("T", " ")}
             for i in store.feedback(owner)]
    return cabinet(owner, "feedback", "Обратная связь", "cabinet/feedback.html",
                   items=items)


@bp.get("/settings")
@login_required
def settings():
    owner = current_owner()
    return cabinet(owner, "settings", "Настройки", "cabinet/settings.html",
                   s=store.settings(owner),
                   timezones=["Europe/Moscow", "Europe/Kaliningrad", "Asia/Yekaterinburg",
                              "Asia/Novosibirsk"])
