"""Публичные страницы."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from flask import (Blueprint, Response, current_app, jsonify, redirect, render_template,
                   request, url_for)
from markupsafe import Markup

from billing.plans import PLANS, PLAN_FREE, PLAN_PRO
from billing.service import billing_enabled
from catalog import loader
from integrations import registry as integration_registry
from reports import public_data, public_status
from ui import markdown as ui_markdown
from webapp import charts
from webapp.markdown import md_render
from webapp.security import current_owner

bp = Blueprint("public", __name__)

MONTHS = ["янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"]
STATE_LABELS = {"operational": "Работает", "ok": "Работает", "degraded": "Деградация",
                "error": "Ошибка", "unknown": "Нет данных", "not_checked": "Не проверено",
                "outage": "Сбой", "demo": "Демо-данные",
                "blocked": "Ожидает доступ", "disabled": "Отключено"}


def _base() -> str:
    configured = current_app.config.get("PUBLIC_BASE") or ""
    return configured or request.url_root.rstrip("/")


def _pretty(iso: str) -> str:
    try:
        d = datetime.fromisoformat(iso[:10])
    except ValueError:
        return iso
    return f"{d.day} {MONTHS[d.month - 1]}"


def _relative(ts: str | None) -> str:
    if not ts:
        return "вызовов не было"
    try:
        then = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return "—"
    mins = int((datetime.now(timezone.utc) - then).total_seconds() // 60)
    if mins < 1:
        return "только что"
    if mins < 60:
        return f"{mins} мин назад"
    hours = mins // 60
    if hours < 24:
        return f"{hours} ч назад"
    return f"{hours // 24} дн назад"


def status_context() -> dict:
    snap = public_status.overview()
    days = snap["history"]["days"]

    def bars(states: dict) -> list[dict]:
        return [{"date": d, "state": states.get(d, "unknown"),
                 "label": STATE_LABELS.get(states.get(d, "unknown"), "")} for d in days]

    # Платформа: не заявляем "ok" без данных.
    has_any_data = bool(snap.get("since"))
    platform_state = "operational" if has_any_data else "not_checked"
    platform_label = STATE_LABELS[platform_state]
    platform = [
        {"name": "Веб-интерфейс", "note": "Кабинет и публичные страницы",
         "bars": bars(snap["history"]["platform"]), "state": platform_state,
         "state_label": platform_label},
        {"name": "MCP API", "note": "POST /mcp · Streamable HTTP",
         "bars": bars(snap["history"]["platform"]), "state": platform_state,
         "state_label": platform_label},
        {"name": "Status API", "note": "GET /healthz · JSON",
         "bars": bars(snap["history"]["platform"]), "state": platform_state,
         "state_label": platform_label},
    ]
    sources = []
    for s in snap["sources"]:
        last_ok = s.get("last_ok")
        last_err_class = s.get("last_error_class")
        mode = s.get("backend_mode") or ("live" if s.get("live") else "fixture")
        if s["state"] in {"not_checked", "unknown"}:
            metric = "нет данных в окне"
        elif s["state"] in {"degraded", "error"}:
            metric = f"ошибка: {last_err_class}" if last_err_class else "ошибка провайдера"
        elif s["state"] == "ok":
            metric = "последний успех: " + _relative(last_ok)
        elif s["state"] == "blocked":
            metric = "доступ не подтверждён"
        else:
            metric = "нет данных в окне"
        sources.append({
            "code": s.get("code"),
            "label": s["label"],
            "note": s["note"],
            "state": s["state"],
            "state_label": STATE_LABELS.get(s["state"], s["state"]),
            "metric": metric,
            "backend_mode": mode,
            "last_successful_read": last_ok or "—",
            "last_error_class": last_err_class or "—",
            "oauth_config_state": s.get("oauth_config_state") or "not_configured",
            "oauth_config_note": s.get("oauth_config_note") or "",
            "window_hours": s.get("window_hours") or snap.get("window_hours"),
            "bars": bars(snap["history"]["sources"].get(s["code"], {})),
        })
    active = None
    if snap.get("active") and snap["level"] == "degraded":
        a = snap["active"]
        active = {"title": a["title"], "start_time": a["start"][11:16],
                  "minutes": a["minutes"]}
    incidents = [{"date": _pretty(i["date"]), "title": i["title"],
                  "component": i["component"], "time": i["time"]}
                 for i in snap.get("recent") or []]
    since = _pretty(snap["since"]) if snap.get("since") else "—"
    return {"level": snap["level"], "title": snap["title"], "text": snap["text"],
            "updated": snap["updated"][:19].replace("T", " "), "platform": platform,
            "sources": sources, "active": active, "incidents": incidents,
            "since": since, "window_hours": snap.get("window_hours"),
            "base": _base()}


def _series_cards(totals: dict, labels: dict) -> list[dict]:
    whole = sum(totals.values()) or 1
    return [{"code": code, "label": labels[code],
             "total": f"{int(totals.get(code, 0)):,}".replace(",", " "),
             "share": round(totals.get(code, 0) / whole * 100, 1)}
            for code in labels]


def data_context() -> dict:
    data = public_data.overview()
    labels = data["labels"]
    colors = data["colors"]
    week_total = sum(data["week"].values()) or 1
    cards = [
        {"title": "Вызовов за 7 дней", "value": f"{week_total:,}".replace(",", " "),
         "hint": "MCP-вызовы с action_id интеграции"},
        {"title": "Активных действий", "value": f"{data['active_actions']:,}".replace(",", " "),
         "hint": "Уникальные action_id за 7 дней"},
        {"title": "Ошибок провайдера", "value": f"{data['errors_7d']:,}".replace(",", " "),
         "hint": "За 7 дней, без ошибок валидации"},
        {"title": "Подключённых аккаунтов", "value": f"{sum(data['accounts'].values()):,}".replace(",", " "),
         "hint": "Во всех интеграциях"},
    ]
    action_rows = []
    for i, (action, calls) in enumerate(data["top_actions"], 1):
        action_rows.append({"rank": i, "action": action, "calls": f"{calls:,}".replace(",", " "),
                            "share": round(calls / week_total * 100, 1)})
    rel_rows = []
    for code in sorted(labels, key=lambda c: data["week"][c], reverse=True):
        ok = data["reliability"][code]["ok"]
        fail = data["reliability"][code]["fail"]
        rel_rows.append({"label": labels[code], "ok": ok, "fail": fail,
                         "pct": round(ok / max(1, ok + fail) * 100, 1)})
    table_rows = []
    for row in data["table"]:
        table_rows.append({"date": row["date"],
                           "cells": [f"{row['sources'][c]:,}".replace(",", " ") for c in labels],
                           "total": f"{row['total']:,}".replace(",", " ")})
    calendar = [{"date": d["date"], "on": d["total"] > 0} for d in data["days"]]
    day_totals = {code: sum(row["sources"].get(code, 0) for row in data["days"])
                  for code in labels}
    return {
        "updated": data["updated"][:19].replace("T", " "),
        "summary": public_data.summary(data),
        "cards": cards,
        "labels": labels, "colors": colors,
        "svg_daily": Markup(charts.svg_stacked(data["days"], labels, colors, "area")),
        "svg_weekly": Markup(charts.svg_stacked(data["weekly"], labels, colors, "bars")),
        "svg_share": Markup(charts.svg_stacked(data["days"], labels, colors, "share")),
        "axis_daily": Markup(charts.axis_labels(data["days"], totals=True, count=5)),
        "axis_weekly": Markup(charts.axis_labels(data["weekly"], "week", totals=True, count=5)),
        "axis_share": Markup(charts.axis_labels(data["days"], totals=True, count=5)),
        "action_rows": action_rows,
        "rel_rows": rel_rows,
        "table_rows": table_rows,
        "column_labels": list(labels.values()),
        "calendar": calendar,
        "first_day": data.get("first_day") or "",
        "series_cards": _series_cards(day_totals, labels),
    }


FEATURE_LABELS = {
    "read": "Чтение данных",
    "reports": "Отчёты и аналитика",
    "write": "Изменения после подтверждения",
    "wordstat_paid": "Wordstat: семантика",
    "priority": "Приоритет",
    "export": "Экспорт отчётов",
    "agency_projects": "Клиентские проекты",
    "projects_3": "До 3 проектов",
    "projects_10": "До 10 проектов",
    "projects_50": "До 50 проектов",
}


def _number(value: int) -> str:
    return f"{value:,}".replace(",", " ")


def _feature_label(code: str) -> str:
    return FEATURE_LABELS.get(code, code.replace("_", " "))


def pricing_plans() -> list[dict]:
    """Карточки тарифов из единственного источника — `billing.plans.PLANS`."""
    cards = []
    for plan in PLANS.values():
        if not plan["active"]:
            continue
        limits = []
        for label, value in (("в день", plan["daily_units"]),
                             ("в неделю", plan["weekly_units"]),
                             ("в месяц", plan["monthly_units"])):
            if value is None:
                continue
            value_text = f"{_number(value)} units"
            limits.append({"value": value_text, "label": label,
                           "text": f"{value_text} {label}"})
        cards.append({
            "code": plan["code"],
            "name": plan["name"],
            "price": f"{_number(plan['price_rub'])} ₽",
            "period": ("навсегда" if plan["price_rub"] == 0
                       else f"за {plan['period_days']} дней"),
            "limits": limits,
            "daily_limit": limits[0]["text"] if limits else "",
            "features": [
                {"code": code, "label": _feature_label(code)}
                for code in plan["features"] if code != "unlimited_integrations"
            ],
            "unlimited_integrations": "unlimited_integrations" in plan["features"],
            "popular": plan["code"] == PLAN_PRO,
            "cta_label": "Начать бесплатно" if plan["price_rub"] == 0 else "Выбрать тариф",
        })
    return cards


def billing_cta() -> str:
    """Гость — вход с возвратом в кабинет, владелец — сразу в `/billing`."""
    if current_owner():
        return "/billing"
    return url_for("auth.login_page", next="/billing")


def _source_cards() -> list[dict]:
    """Источники для лендинга: подпись, краткое описание и пример действия."""
    actions = loader.load_actions()
    cards = []
    for descriptor in integration_registry.available():
        example = next(
            (action_id for action_id in sorted(actions) if action_id.startswith(descriptor.code + ".")),
            "",
        )
        cards.append({"code": descriptor.code, "label": descriptor.label,
                      "summary": descriptor.summary, "example": example})
    return cards


@bp.get("/")
def landing():
    plans = pricing_plans()
    return render_template("public/landing.html",
                           action_count=len(loader.load_actions()), base=_base(),
                           sources=_source_cards(),
                           plans=plans,
                           free_plan=next((p for p in plans if p["code"] == PLAN_FREE),
                                          plans[0]),
                           billing_enabled=billing_enabled(),
                           billing_cta=billing_cta())


@bp.get("/pricing")
def pricing():
    return render_template("public/pricing.html", plans=pricing_plans(),
                           billing_enabled=billing_enabled(),
                           billing_cta=billing_cta())


@bp.get("/docs")
def docs():
    from pathlib import Path

    text = (Path(current_app.root_path).parent / "docs" /
            "connecting-agents.md").read_text(encoding="utf-8")
    html, toc = md_render(text)
    return render_template("public/docs.html", body=Markup(html), toc=toc)




@bp.get("/status")
def status():
    return render_template("public/status.html", **status_context())


@bp.get("/oferta")
@bp.get("/privacy")
@bp.get("/cookies")
def legal():
    kind = request.path.strip("/")
    titles = {"oferta": "Оферта", "privacy": "Политика конфиденциальности",
              "cookies": "Информация о cookie"}
    texts = {
        "oferta": "Условия использования сервиса MAIS MCP. MVP предоставляется как есть; доступ к данным — только владельцу подключения.",
        "privacy": "Сервис хранит минимум данных: логин Яндекс, email, подключения и хеши API-токенов. Секреты провайдеров шифруются локально.",
        "cookies": "Используются только технические cookie сессии и локальные настройки аналитики. Токены в cookie не сохраняются.",
    }
    return render_template("public/legal.html", title=titles.get(kind, "Документ"),
                           text=texts.get(kind, ""))


@bp.get("/healthz")
def healthz():
    return jsonify({"status": "ok", "service": "mais-mcp", "version": "0.1.0"})


@bp.get("/metrics")
def metrics():
    """Prometheus text metrics (no secrets/PII)."""
    from mais_mcp.protocol import render_prometheus

    return Response(render_prometheus(), mimetype="text/plain; version=0.0.4; charset=utf-8")


@bp.get("/llms.txt")
def llms():
    return Response(ui_markdown.llms_index(loader.load_actions()),
                    mimetype="text/plain; charset=utf-8")


@bp.get("/index.md")
@bp.get("/<path:name>.md")
def markdown_pages(name: str = ""):
    path = "/" if not name or name == "index" else "/" + name
    internal = path in {"/dashboard", "/integrations", "/reports", "/projects", "/agent",
                        "/catalog", "/balance", "/status", "/users"} or path.startswith("/catalog/")
    owner = __import__("flask").session.get("owner") if internal else None
    if internal and not owner:
        return Response("# 401 Unauthorized\n\nВойдите через /login.\n",
                        mimetype="text/markdown; charset=utf-8", status=401)
    from mais_mcp.handlers import list_integrations
    integrations = (list_integrations({}, {"owner": owner})["integrations"] if internal else [])
    body = ui_markdown.page(path, owner, integrations, loader.load_actions())
    return Response(body, mimetype="text/markdown; charset=utf-8",
                    headers={"Access-Control-Allow-Origin": "*",
                             "Link": f'<{ui_markdown.canonical(path)}>; rel="canonical"'})

