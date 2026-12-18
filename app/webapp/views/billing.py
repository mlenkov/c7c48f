"""Billing: страница тарифа/лимитов и callback платёжного провайдера.

`GET /billing` и `GET /billing.json` показывают только активность владельца
сессии. `POST /billing/callback/alfabank` без CSRF (как `/mcp`): вызывает
банк, а не браузер. Тело callback не логируется и не считается
доказательством оплаты — статус перепроверяется через API Альфа-Банка.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime
from urllib.parse import quote

from flask import Blueprint, abort, jsonify, make_response, redirect, request
from markupsafe import Markup

from billing.alfabank import CALLBACK_REJECT_CODES, AlfaBankProvider
from billing.limits import MSK
from billing.notifications import mark_read, unread
from billing.payments import PaymentError, payment_by_id, payload_sha256
from billing.plans import PLANS
from billing.service import account_balance, apply_payment, billing_enabled, payments_for, usage_summary
from reports import public_data
from webapp import charts
from webapp.extensions import csrf
from webapp.security import current_owner, is_admin, login_required
from webapp.views.cabinet import cabinet

bp = Blueprint("billing", __name__)

log = logging.getLogger(__name__)

NOT_CONFIGURED = {"status": "not_configured"}
INVALID = {"status": "invalid"}
ERROR = {"status": "error"}

MONTHS = ["янв", "фев", "мар", "апр", "мая", "июн",
          "июл", "авг", "сен", "окт", "ноя", "дек"]
PAYMENT_STATUS = {
    "succeeded": ("Оплачен", "success"),
    "pending": ("Ожидает", "warning"),
    "refunded": ("Возвращён", "neutral"),
    "failed": ("Ошибка", "warning"),
}
PLAN_STATUS = {
    "active": ("Активна", "success"),
    "past_due": ("Ожидает оплаты", "warning"),
}


def _num(value) -> str:
    """Целое с разделителями разрядов как в остальных страницах."""
    return f"{int(value or 0):,}".replace(",", " ")


def _rub(kopecks) -> str:
    """Копейки из БД в рубли без потери точности."""
    value = int(kopecks or 0)
    if value % 100 == 0:
        return f"{_num(value // 100)} ₽"
    return f"{value / 100:,.2f}".replace(",", " ").replace(".", ",") + " ₽"


def _date(iso: str | None, with_time: bool = False) -> str:
    """Дата ISO в UTC → «5 дек 2026» (или с временем по MSK)."""
    if not iso:
        return "—"
    try:
        value = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return "—"
    local = value.astimezone(MSK)
    label = f"{local.day} {MONTHS[local.month - 1]} {local.year}"
    return f"{label}, {local:%H:%M}" if with_time else label


def _plan_name(code: str) -> str:
    plan = PLANS.get(code)
    return plan["name"] if plan else code or "—"


def _limit_rows(summary: dict) -> list[dict]:
    """Meter-полосы: значения, процент и метка сброса для показа."""
    rows = []
    for limit in summary["limits"]:
        rows.append({
            "window": limit["window"],
            "label": limit["label"],
            "used": limit["used"],
            "limit": limit["limit"],
            "pct": limit["pct"],
            "used_text": _num(limit["used"]),
            "limit_text": _num(limit["limit"]),
            "remaining_text": _num(limit["remaining"]),
            "reset_label": _date(limit["reset_at"], with_time=True),
        })
    return rows


def _renewal(subscription: dict) -> tuple[str, str]:
    """Дата окончания оплаченного периода и что произойдёт дальше.

    Автоматического списания нет: оплаченный период просто заканчивается в
    указанную дату, а продолжение возможно только после новой оплаты.
    """
    period_end = subscription.get("period_end")
    pending = subscription.get("pending_plan_code") or ""
    if not period_end:
        if pending:
            return "Бессрочно", (
                f"выбран тариф «{_plan_name(pending)}»: активируется после оплаты"
            )
        return "Бессрочно", "тариф Free не продлевается"
    if subscription.get("cancel_at_period_end"):
        if pending:
            return _date(period_end), (
                f"переход на «{_plan_name(pending)}» — только после оплаты"
                " в конце периода"
            )
        return _date(period_end), "продление отключено: по окончании — Free"
    if subscription.get("status") == "past_due":
        grace = subscription.get("grace_until") or ""
        return _date(period_end), f"ожидает оплаты до {_date(grace)}"
    return _date(period_end), (
        "оплачен до этой даты; продолжение — только после новой оплаты,"
        " автоматического списания нет"
    )


def _payment_rows(payments: list[dict]) -> list[dict]:
    rows = []
    for payment in payments:
        status = payment.get("status") or ""
        label, tone = PAYMENT_STATUS.get(status, (status or "—", "neutral"))
        rows.append({
            "date": _date(payment.get("paid_at") or payment.get("created_at")),
            "plan": _plan_name(payment.get("plan_code") or ""),
            "amount": _rub(payment.get("amount_rub")),
            "status": label,
            "tone": tone,
            "kind": "Подписка" if (payment.get("kind") or "") == "subscription" else "Платёж",
            "invoice_url": "/billing/invoices/"
            + quote(str(payment["payment_id"]), safe=""),
        })
    return rows


def billing_context(owner: str) -> dict:
    """Контекст `/billing`: агрегаты владельца, лимиты, график и платежи."""
    summary = usage_summary(owner)
    plan = summary["plan"]
    subscription = summary["subscription"]
    limits = _limit_rows(summary)
    totals = summary["totals"]

    daily = next((row for row in limits if row["window"] == "daily"), None)
    price = (plan.get("price_rub") or 0)
    plan_hint = ("бесплатно" if price <= 0
                 else f"{_num(price)} ₽ за {plan.get('period_days') or 30} дней")
    renewal, renewal_hint = _renewal(subscription)
    status_label, status_tone = PLAN_STATUS.get(
        subscription.get("status"), ("Неизвестно", "neutral")
    )
    if subscription.get("cancel_at_period_end") and status_tone == "success":
        status_label, status_tone = "Не продлится", "warning"

    cards = [
        {"title": "Использовано за 30 дней", "value": _num(totals["units"]),
         "hint": f"{_num(totals['calls'])} вызовов · "
                 f"{_num(totals['active_days'])} активных дней"},
        {"title": "Осталось сегодня",
         "value": daily["remaining_text"] if daily else "—",
         "hint": (f"лимит {daily['limit_text']} units, сброс {daily['reset_label']}"
                  if daily else "дневного лимита нет")},
        {"title": "Тариф", "value": plan["name"], "hint": plan_hint},
        {"title": "Продление", "value": renewal, "hint": renewal_hint},
    ]

    chart_labels = [row["code"] for row in summary["by_source"] if row["units"] > 0]
    colors = {code: public_data.COLORS.get(code, "#71717a") for code in chart_labels}
    labels = {row["code"]: row["label"] for row in summary["by_source"]}
    series_cards = [
        {"code": row["code"], "label": row["label"], "total": _num(row["units"]),
         "share": row["share"]}
        for row in summary["by_source"] if row["units"] > 0
    ]
    # Пустое состояние согласовано с карточкой вызовов: показываем график,
    # если вызовы были, даже когда все они нулевые (status/reconcile).
    has_usage = totals["calls"] > 0
    payment_rows = _payment_rows(payments_for(owner))
    credit = account_balance(owner)
    cards.append(
        {
            "title": "Доступный кредит",
            "value": _rub(credit),
            "hint": (
                "остаток оплаченного периода; будет применён к следующей"
                " оплате — списания пока нет"
                if credit
                else "будет применён к следующей оплате, когда появится инициация платежа"
            ),
        }
    )

    return {
        "plan": plan,
        "plan_status_label": status_label,
        "plan_status_tone": status_tone,
        "plan_hint": plan_hint,
        "renewal": renewal,
        "renewal_hint": renewal_hint,
        "cards": cards,
        "limits": limits,
        "chart_labels": chart_labels,
        "chart_labels_text": labels,
        "svg_daily": Markup(charts.svg_stacked(
            summary["days"], chart_labels, colors, "area")),
        "axis_daily": Markup(charts.axis_labels(
            summary["days"], totals=True, count=5)),
        "series_cards": series_cards,
        "has_usage": has_usage,
        "action_rows": summary["by_action"],
        "source_rows": summary["by_source"],
        "payment_rows": payment_rows,
        "payments_count": len(payment_rows),
        "unread_notifications": unread(owner),
    }


@bp.get("/billing")
@login_required
def billing_page():
    owner = current_owner()
    response = make_response(cabinet(
        owner, "billing", "Тариф и лимиты", "cabinet/billing.html",
        **billing_context(owner)))
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.get("/billing.json")
@login_required
def billing_page_json():
    """Owner-scoped JSON: те же агрегаты, без секретов и чужих данных.

    `payments[].amount_rub` — целые копейки (историческое имя колонки);
    рядом идёт явный `amount_unit: "kopecks"`.
    """
    owner = current_owner()
    payload = usage_summary(owner)
    payload["payments"] = payments_for(owner)
    response = jsonify(payload)
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.post("/billing/notifications/read")
@login_required
def notifications_read():
    """Пометить уведомления владельца прочитанными (баннер исчезнет).

    GET `/billing` намеренно ничего не меняет: отметка — явное действие.
    """
    mark_read(current_owner())
    return redirect("/billing", code=303)


@bp.get("/billing/invoices/<payment_id>")
@login_required
def invoice(payment_id: str):
    """HTML-чек об оплате: только владелец платежа или админ.

    Сумма, дата, тариф и статус. PDF и данные карты в этой волне не
    поддерживаются; `external_id`, хеши callback и провайдерские секреты
    на страницу не попадают.
    """
    owner = current_owner()
    payment = payment_by_id(payment_id)
    # Чужой платёж неотличим от несуществующего: не подтверждаем его
    # существование другой стороне (IDOR-оракул).
    if payment is None or (payment.get("owner") != owner and not is_admin()):
        if payment is not None:
            log.info(
                "invoice access denied owner=%s payment=%s", owner, payment_id
            )
        abort(404)
    status = payment.get("status") or ""
    label, tone = PAYMENT_STATUS.get(status, (status or "—", "neutral"))
    document = {
        "number": payment["payment_id"],
        "amount": _rub(payment.get("amount_rub")),
        "date": _date(payment.get("paid_at") or payment.get("created_at")),
        "plan": _plan_name(payment.get("plan_code") or ""),
        "status": label,
        "tone": tone,
        "kind": "Подписка" if (payment.get("kind") or "") == "subscription" else "Платёж",
    }
    response = make_response(cabinet(
        owner, "billing", "Чек об оплате", "cabinet/invoice.html",
        document=document))
    response.headers["Cache-Control"] = "no-store"
    return response


def _callback_body() -> tuple[dict | None, str]:
    """Тело callback и SHA-256 исходных байт; само тело дальше не хранится."""
    raw = request.get_data(cache=True)
    payload = request.get_json(silent=True)
    if isinstance(payload, dict):
        body = payload
    elif request.form:
        body = request.form.to_dict()
    else:
        body = None
    digest = payload_sha256(raw if raw else body or "")
    return body, digest


def _client_ip() -> str:
    """IP клиента: `X-Forwarded-For` доверяем только за loopback-прокси."""
    remote = request.remote_addr or ""
    try:
        import ipaddress

        trusted_proxy = bool(remote) and ipaddress.ip_address(remote).is_loopback
    except ValueError:
        trusted_proxy = False
    if trusted_proxy:
        forwarded = request.headers.get("X-Forwarded-For", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return remote


def _callback_ip_allowed() -> bool:
    """Необязательный allowlist IP банка (`ALFABANK_CALLBACK_IPS`)."""
    allowed = {
        item.strip()
        for item in os.environ.get("ALFABANK_CALLBACK_IPS", "").split(",")
        if item.strip()
    }
    if not allowed:
        return True
    return _client_ip() in allowed


@bp.post("/billing/callback/alfabank")
@csrf.exempt
def alfabank_callback():
    if not billing_enabled():
        return jsonify({"status": "disabled"}), 503
    provider = AlfaBankProvider.from_env()
    if provider is None:
        return jsonify(NOT_CONFIGURED), 503
    if not _callback_ip_allowed():
        log.info("alfabank callback rejected: ip is not allowed")
        return jsonify(INVALID), 403

    body, raw_sha256 = _callback_body()
    if not body:
        return jsonify(INVALID), 400
    try:
        event = provider.verify_callback(dict(request.headers), body)
    except PaymentError as exc:
        status = 400 if exc.code in CALLBACK_REJECT_CODES else 500
        log.info("alfabank callback rejected code=%s", exc.code)
        return jsonify(INVALID if status == 400 else ERROR), status
    except Exception:
        log.exception("alfabank callback verification failed")
        return jsonify(ERROR), 500
    # Для идемпотентности и аудита храним только хеш исходных байт callback.
    event["raw_sha256"] = raw_sha256

    try:
        result = apply_payment(event)
    except Exception:
        log.exception(
            "alfabank callback apply failed order_id=%s", event.get("external_id")
        )
        return jsonify(ERROR), 500

    log.info(
        "alfabank callback order_id=%s applied=%s reason=%s",
        event.get("external_id"),
        result.get("applied"),
        result.get("reason") or "",
    )
    if result.get("applied"):
        return jsonify({"status": "ok"}), 200
    reason = result.get("reason")
    if reason == "duplicate":
        return jsonify({"status": "duplicate"}), 200
    if reason == "not_succeeded":
        return jsonify({"status": "ignored", "reason": reason}), 200
    if reason == "activation_failed":
        # Деньги списаны, но подписка не активирована: пусть банк повторит.
        return jsonify(ERROR), 500
    return jsonify({"status": "invalid", "reason": reason}), 400
