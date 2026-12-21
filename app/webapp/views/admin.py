"""Суперпользовательские разделы."""

from __future__ import annotations

from urllib.parse import quote

from flask import (Blueprint, abort, jsonify, make_response, redirect,
                   render_template, request)

from auth import admins as admin_store
from auth import oauth_apps
from auth import users as user_store
from billing.plans import PLAN_FREE, PLANS
from billing.service import (GRACE_DAYS, STATUS_ACTIVE, STATUS_PAST_DUE,
                             admin_overview, expire_subscriptions,
                             usage_summary)
from mais_mcp import telemetry_health
from mais_mcp.audit import log_event
from reports import public_data
from storage import cabinet as cabinet_store
from storage import db
from webapp.security import admin_required, current_owner, real_owner
from webapp.views.cabinet import cabinet
from webapp.views.public import data_context

bp = Blueprint("admin", __name__, url_prefix="/admin")

BILLING_STATUS = {
    "active": ("Активна", "success"),
    "past_due": ("Ожидает оплаты", "warning"),
    "canceled": ("Отменена", "neutral"),
    "expired": ("Истекла", "neutral"),
}


def _last_activity(owner: str) -> str:
    """Последнее usage-событие владельца или пустая строка."""
    row = db.query_one(
        "SELECT MAX(at) AS at FROM usage_events WHERE owner=?", (owner,)
    )
    return (row["at"] if row is not None else "") or ""


# Текущий тариф каждого владельца — одним запросом. Порядок строк повторяет
# `billing.service._CURRENT_ROW_SQL`: active важнее past_due, затем поздний
# started_at и rowid. Строка без подписки в карту не попадает (Free на выводе,
# без записи в БД).
_CURRENT_PLANS_SQL = (
    "SELECT owner, plan_code FROM subscriptions WHERE status IN (?,?)"
    " ORDER BY owner, CASE status WHEN ? THEN 0 ELSE 1 END, started_at DESC,"
    " rowid DESC"
)


def _current_plans() -> dict[str, str]:
    """Карта owner → plan_code по действующим подпискам."""
    plans: dict[str, str] = {}
    rows = db.query(
        _CURRENT_PLANS_SQL, (STATUS_ACTIVE, STATUS_PAST_DUE, STATUS_ACTIVE)
    )
    for row in rows:
        # Первая строка владельца в заданном порядке — текущая подписка.
        plans.setdefault(row["owner"], row["plan_code"])
    return plans


def _connection_counts() -> dict[str, int]:
    """Число подключений по владельцам одним агрегатом."""
    return {
        row["owner"]: int(row["n"])
        for row in db.query(
            "SELECT owner, COUNT(*) AS n FROM connections GROUP BY owner"
        )
    }


def _last_activity_by_owner() -> dict[str, str]:
    """Последняя активность по владельцам одним агрегатом."""
    return {
        row["owner"]: row["at"] or ""
        for row in db.query(
            "SELECT owner, MAX(at) AS at FROM usage_events GROUP BY owner"
        )
    }


def _plan_name(code: str) -> str:
    """Человекочитаемое имя тарифа; неизвестный код трактуется как Free."""
    plan = PLANS.get(code) or PLANS[PLAN_FREE]
    return plan["name"]


@bp.get("")
@bp.get("/")
def index():
    return redirect("/admin/users", code=302)


@bp.get("/users")
@admin_required
def users():
    # Одна ленивая уборка истёкших подписок на страницу вместо вызова
    # `current_subscription` на каждого пользователя.
    expire_subscriptions()
    plans = _current_plans()
    connections = _connection_counts()
    activity = _last_activity_by_owner()
    owners = admin_store.all_owners()
    admin_set = {o.lower() for o in owners}
    rows = []
    for u in user_store.list_users():
        item = dict(u)
        owner = item.get("owner") or ""
        # Отсутствие текущей подписки — Free на выводе, без Free-строки в БД.
        plan_code = plans.get(owner, PLAN_FREE) if owner else PLAN_FREE
        item["is_admin"] = owner.lower() in admin_set
        item["plan"] = plan_code
        item["plan_name"] = _plan_name(plan_code)
        item["connections"] = connections.get(owner, 0) if owner else 0
        item["last_activity"] = activity.get(owner, "") if owner else ""
        rows.append(item)
    response = make_response(cabinet(
        current_owner(), "admin-users", "Пользователи", "admin/users.html",
        users=rows))
    response.headers["Cache-Control"] = "no-store"
    return response


def _connection_rows(owner: str) -> list[dict]:
    """Подключения для админ-карточки: без connection_id, token_ref и секретов."""
    rows = []
    for connection in cabinet_store.connections(owner):
        auth_type = connection.get("auth_type") or "manual"
        rows.append({
            "source": connection["source"],
            "source_label": connection.get("source_label") or connection["source"],
            "label": connection["label"],
            "auth_type": auth_type,
            "auth_label": "OAuth" if auth_type == "oauth" else "Вручную",
            "created_at": connection.get("created_at") or "—",
            "checked_at": connection.get("checked_at") or "—",
        })
    return rows


def _subscription_view(subscription: dict, plan: dict) -> dict:
    """Подписка для карточки: только поля, которые рендерит шаблон."""
    label, tone = BILLING_STATUS.get(
        subscription.get("status"), (subscription.get("status") or "—", "neutral")
    )
    return {
        "plan_name": plan["name"],
        "status_label": label,
        "status_tone": tone,
        "period_start": subscription.get("period_start") or "",
        "period_end_label": (subscription.get("period_end") or "")[:10] or "—",
    }


def _usage_view(summary: dict) -> dict:
    """Usage для карточки: только агрегаты, которые рендерит шаблон."""
    totals = summary.get("totals") or {}
    plan = summary.get("plan") or {}
    return {
        "totals": {
            "units": totals.get("units", 0),
            "calls": totals.get("calls", 0),
            "active_days": totals.get("active_days", 0),
        },
        "plan": {"name": plan.get("name") or _plan_name(PLAN_FREE)},
        "by_source": [
            {
                "label": row.get("label") or row.get("code") or "",
                "calls": row.get("calls", 0),
                "units": row.get("units", 0),
                "share": row.get("share", 0),
            }
            for row in summary.get("by_source") or []
        ],
    }


@bp.get("/users/<owner>")
@admin_required
def user_detail(owner: str):
    """Карточка пользователя для администратора (просмотр + контролируемый вход)."""
    try:
        owner = user_store.normalize_login(owner)
    except ValueError:
        abort(404)
    user = user_store.get(owner)
    if user is None:
        abort(404)
    summary = usage_summary(owner)
    response = make_response(cabinet(
        real_owner() or current_owner(), "admin-users", "Пользователь", "admin/user.html",
        user=user,
        is_admin=admin_store.is_admin(owner),
        connections=_connection_rows(owner),
        subscription=_subscription_view(summary["subscription"], summary["plan"]),
        usage=_usage_view(summary),
        last_activity=_last_activity(owner) or "—",
        can_impersonate=(real_owner() != owner),
    ))
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.post("/users/<owner>/impersonate")
@admin_required
def impersonate_user(owner: str):
    """Контролируемый вход администратора под пользователем (для поддержки/ИИ-агентов)."""
    from flask import session

    try:
        owner = user_store.normalize_login(owner)
    except ValueError:
        abort(404)
    user = user_store.get(owner)
    if user is None:
        abort(404)
    admin = real_owner() or current_owner()
    if not admin or not admin_store.is_admin(admin):
        abort(403)
    session.clear()
    session.permanent = True
    session["owner"] = owner
    session["impersonator"] = admin
    log_event("admin_impersonate_start", owner=admin, tool="admin", outcome=owner)
    return redirect("/integrations", code=303)


@bp.post("/impersonate/stop")
def stop_impersonation():
    """Вернуться в сессию администратора."""
    from flask import session

    admin = session.get("impersonator")
    if not admin or not admin_store.is_admin(admin):
        abort(403)
    session.clear()
    session.permanent = True
    session["owner"] = admin
    log_event("admin_impersonate_stop", owner=admin, tool="admin", outcome="returned")
    return redirect("/admin/users", code=303)


def _telemetry_view() -> dict:
    """Счётчики ошибок телеметрии для админ-страницы.

    Только числа и имя класса исключения: ни сообщений, ни owner, ни
    connection_id — блок не должен раскрывать пользовательские данные.
    """
    snapshot = telemetry_health.snapshot()
    return {
        "total": int(snapshot.get("total") or 0),
        "usage": int(snapshot.get("usage") or 0),
        "audit": int(snapshot.get("audit") or 0),
        "last_error_type": snapshot.get("last_error_type") or "—",
        "last_at": snapshot.get("last_at") or "—",
    }


@bp.get("/system")
@admin_required
def system():
    flash = ""
    if request.args.get("ok"):
        flash = "Изменения сохранены."
    elif request.args.get("error"):
        flash = request.args["error"]
    return cabinet(current_owner(), "admin-system", "Администраторы", "admin/system.html",
                   admins=admin_store.list_admins(), users=user_store.list_users(),
                   telemetry=_telemetry_view(), flash=flash)


@bp.post("/system/admins")
@admin_required
def system_admins():
    action = request.form.get("action")
    target = request.form.get("owner", "")
    try:
        if action == "add":
            admin_store.add_admin(target, current_owner())
        elif action == "remove":
            admin_store.remove_admin(target)
        return redirect("/admin/system?ok=1", code=303)
    except ValueError as exc:
        return redirect("/admin/system?error=" + quote(str(exc)), code=303)


# Статус приложения: origin реестра → человекочитаемая метка и тон бейджа.
OAUTH_ORIGIN_LABELS = {
    "db": ("настроено", "success"),
    "env": ("из env", "neutral"),
    "legacy": ("из env", "neutral"),
    "legacy_file": ("из файла", "neutral"),
    "disabled": ("выключено", "warning"),
    "none": ("не настроено", "neutral"),
}


OAUTH_APP_META = {
    "direct": {
        "display_name": "MAIS Direct",
        "recommended_scopes": ["direct:api", "login:info"],
        "scope_hints": {"direct:api": "доступ к API Директа", "login:info": "привязка согласия к владельцу сессии"},
        "app_type": "Доступ к API сервисов Яндекса",
        "docs_url": "https://yandex.ru/dev/direct/doc/ru/",
    },
    "metrica": {
        "display_name": "MAIS Metrica",
        "recommended_scopes": ["metrika:read", "login:info"],
        "scope_hints": {"metrika:read": "чтение статистики и настроек", "login:info": "привязка согласия к владельцу сессии"},
        "app_type": "Доступ к API сервисов Яндекса",
        "docs_url": "https://yandex.ru/dev/metrika/ru/",
    },
    "disk": {
        "display_name": "MAIS Disk",
        "recommended_scopes": ["yadisk:disk", "login:info"],
        "scope_hints": {"yadisk:disk": "доступ к Яндекс Диску", "login:info": "привязка согласия к владельцу сессии"},
        "app_type": "Доступ к API сервисов Яндекса",
        "docs_url": "https://yandex.ru/dev/disk-api/doc/ru/",
    },
    "audience": {
        "display_name": "MAIS Audience",
        "recommended_scopes": ["audience:read", "login:info"],
        "scope_hints": {"audience:read": "чтение сегментов аудитории", "login:info": "привязка согласия к владельцу сессии"},
        "app_type": "Доступ к API сервисов Яндекса",
        "docs_url": "https://yandex.ru/dev/audience/doc/ru/",
    },
    "mediametrica": {
        "display_name": "MAIS MediaMetrica",
        "recommended_scopes": ["mediametrika:read", "mediametrika:write", "login:info"],
        "scope_hints": {
            "mediametrika:read": "чтение кампаний и отчётов Медиаметрики",
            "mediametrika:write": "зарезервировано (MVP только чтение)",
            "login:info": "привязка согласия к владельцу сессии",
        },
        "app_type": "Доступ к API сервисов Яндекса",
        "docs_url": "https://yandex.ru/dev/admetrica/",
    },
}


def _oauth_app_rows() -> list[dict]:
    """Приложения OAuth по источникам для шаблона админки."""
    from integrations import settings as integration_settings

    rows = []
    for app in oauth_apps.all_apps():
        meta = OAUTH_APP_META.get(app["source"], {})
        origin = app.get("origin") or "none"
        configured = bool(app.get("configured"))
        if configured and origin == "db":
            status_label, status_tone = "настроено", "success"
        elif configured and origin == "env":
            status_label, status_tone = "из env", "neutral"
        elif origin == "disabled":
            status_label, status_tone = "выключено", "warning"
        elif origin == "db" and not configured:
            status_label, status_tone = "секрет не читается", "warning"
        else:
            status_label, status_tone = "не настроено", "neutral"
        oauth_flow = integration_settings.effective_oauth_flow(app["source"])
        rows.append({
            **app,
            "source_label": oauth_apps.SOURCE_LABELS.get(app["source"], app["source"]),
            "display_name": meta.get("display_name", oauth_apps.SOURCE_LABELS.get(app["source"], app["source"])),
            "recommended_scopes": meta.get("recommended_scopes", []),
            "scope_hints": meta.get("scope_hints", {}),
            "app_type": meta.get("app_type", "Доступ к API сервисов Яндекса"),
            "docs_url": meta.get("docs_url", ""),
            "oauth_flow": oauth_flow["value"],
            "oauth_flow_source": oauth_flow["source"],
            "status_label": status_label,
            "status_tone": status_tone,
            "is_legacy": False,
            "scope_list": app.get("scopes", "").split(),
        })
    return rows

def _oauth_error(source: str, exc: ValueError) -> str:
    """Ошибка сохранения для flash: без секрета и без эха пользовательских данных."""
    text = str(exc)
    if text.startswith("Unknown scope"):
        return f"Недопустимый scope для «{oauth_apps.SOURCE_LABELS[source]}»."
    if text.startswith("client_id is required"):
        return "Укажите Client ID для включённого приложения."
    if text.startswith("scopes are required"):
        return "Выберите хотя бы один scope для включённого приложения."
    if text.startswith("login:info is required"):
        return ("Для включённого приложения обязателен scope login:info — "
                "без него нельзя сверить владельца согласия.")
    if text.startswith("secret is required"):
        return "Укажите секрет для включённого приложения."
    if text.startswith("client_id changed"):
        return "Сменился Client ID — введите секрет нового приложения."
    if text.startswith("existing secret cannot be decrypted"):
        return "Сохранённый секрет не читается текущим ключом — введите новый секрет."
    return f"Не удалось сохранить: {text}"


def _oauth_change_names(before: dict, after: dict, *, secret_set: bool) -> list[str]:
    """Имена изменившихся полей для аудита. Значения (кроме 0/1) не попадают."""
    changes: list[str] = []
    if before.get("client_id") != after.get("client_id"):
        changes.append("client_id")
    if secret_set:
        changes.append("secret=set")
    if bool(before.get("enabled")) != bool(after.get("enabled")):
        changes.append(
            f"enabled={int(bool(before.get('enabled')))}"
            f"->{int(bool(after.get('enabled')))}"
        )
    if before.get("scopes") != after.get("scopes"):
        changes.append("scopes")
    return changes


def _probe_yandex_oauth_app(*, source: str, client_id: str, client_secret: str, redirect_uri: str) -> dict:
    import json as _json
    import urllib.parse as _up
    import urllib.request as _ur
    import urllib.error as _ue
    if not client_id:
        return {"ok": False, "stage": "client_id", "message": "Укажите Client ID."}
    if len(client_id) != 32 or any(c not in "0123456789abcdef" for c in client_id.lower()):
        return {"ok": False, "stage": "client_id", "message": "Client ID должен быть 32-символьным hex (как в Яндекс OAuth)."}
    if not client_secret:
        return {"ok": False, "stage": "client_secret", "message": "Укажите Client secret для проверки пары."}
    data = _up.urlencode({
        "grant_type": "authorization_code",
        "code": "__mais_mcp_probe_invalid_code__",
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri or "",
    }).encode()
    req = _ur.Request("https://oauth.yandex.ru/token", data=data, headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        body = _ur.urlopen(req, timeout=15).read().decode("utf-8", errors="ignore")
    except _ue.HTTPError as e:
        body = e.read().decode("utf-8", errors="ignore")
    except Exception as e:
        return {"ok": False, "stage": "network", "message": f"Не удалось связаться с Яндекс OAuth: {e}"}
    try:
        payload = _json.loads(body)
    except Exception:
        payload = {"raw": body[:200]}
    err = str(payload.get("error") or "")
    desc = str(payload.get("error_description") or "")
    if err in ("invalid_grant", "bad_verification_code"):
        return {"ok": True, "stage": "credentials", "message": "Client ID и Client secret приняты Яндекс OAuth (пара корректна). Scopes/доступы подтвердятся при первом подключении пользователя."}
    if err == "invalid_client":
        text = (desc or "").lower()
        if "client_id" in text or "application" in text:
            return {"ok": False, "stage": "client_id", "message": "Яндекс OAuth отклонил Client ID. Проверьте ID приложения."}
        return {"ok": False, "stage": "credentials", "message": "Яндекс OAuth отклонил пару Client ID/Client secret. Проверьте secret."}
    if err == "unauthorized_client":
        return {"ok": False, "stage": "credentials", "message": "Приложение не авторизовано для этого запроса. Проверьте тип приложения и настройки."}
    if err in ("invalid_request", "redirect_uri_mismatch"):
        return {"ok": True, "stage": "credentials", "message": "Credentials приняты, но есть замечание к redirect/request. Проверьте Redirect URI в настройках Яндекс OAuth."}
    if err:
        return {"ok": False, "stage": "credentials", "message": f"Яндекс OAuth: {err}. {desc}".strip()}
    return {"ok": False, "stage": "unknown", "message": "Неожиданный ответ Яндекс OAuth при проверке."}


@bp.get("/oauth-apps")
@admin_required
def oauth_apps_page():
    flash = ""
    if request.args.get("ok"):
        flash = "Изменения сохранены."
    elif request.args.get("error"):
        flash = request.args["error"]
    apps = _oauth_app_rows()
    configured_count = sum(1 for a in apps if a.get("configured"))
    response = make_response(cabinet(
        current_owner(), "admin-oauth-apps", "Яндекс: OAuth-приложения", "admin/oauth_apps.html",
        apps=apps,
        allowed={source: oauth_apps.allowed_scopes(source)
                 for source in oauth_apps.SOURCES},
        callback=oauth_apps.callback_url(),
        configured_count=configured_count,
        total_count=len(apps),
        flash=flash))
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.post("/oauth-apps/<source>/test")
@admin_required
def oauth_apps_test(source: str):
    if source not in oauth_apps.SOURCES:
        return {"ok": False, "message": "Неизвестный источник."}, 404
    payload = request.get_json(silent=True) or request.form
    client_id = (payload.get("client_id") or "").strip()
    client_secret = (payload.get("client_secret") or "").strip()
    redirect_uri = oauth_apps.callback_url()
    if not client_secret:
        saved = oauth_apps.get(source)
        if saved.get("client_id") == client_id and saved.get("client_secret"):
            client_secret = saved.get("client_secret") or ""
    result = _probe_yandex_oauth_app(source=source, client_id=client_id, client_secret=client_secret, redirect_uri=redirect_uri)
    status = 200 if result.get("ok") else 400
    return result, status


@bp.post("/oauth-apps/<source>")
@admin_required
def oauth_apps_save(source: str):
    from integrations import settings as integration_settings

    if source not in oauth_apps.SOURCES:
        abort(404)
    scopes = request.form.getlist("scopes")
    if oauth_apps.allowed_scopes(source) is None:
        extra = request.form.get("extra_scopes", "")
        if extra:
            scopes = [*scopes, *extra.split()]
    secret = (request.form.get("secret") or "").strip() or None
    before = oauth_apps.get(source)
    oauth_flow = (request.form.get("oauth_flow") or "").strip()
    try:
        # Validate oauth_flow before persisting app config.
        if oauth_flow:
            if oauth_flow not in integration_settings.allowed_keys().get("oauth_flow", set()):
                raise ValueError(
                    f"Invalid value for oauth_flow: {oauth_flow!r} (allowed: code_flow, web_redirect)"
                )
        after = oauth_apps.save(
            source,
            client_id=request.form.get("client_id", ""),
            secret=secret,
            scopes=scopes,
            enabled=request.form.get("enabled") == "1",
            updated_by=current_owner() or "",
        )
        if oauth_flow:
            integration_settings.set(source, "oauth_flow", oauth_flow, updated_by=current_owner() or "")
    except ValueError as exc:
        return redirect(
            "/admin/oauth-apps?error=" + quote(_oauth_error(source, exc)), code=303
        )
    changes = _oauth_change_names(before, after, secret_set=bool(secret))
    if oauth_flow:
        changes.append("oauth_flow")
    outcome = f"{source}:{','.join(changes)}" if changes else source
    log_event("oauth_app_updated", owner=current_owner(), tool="admin", outcome=outcome)
    return redirect("/admin/oauth-apps?ok=1", code=303)


def _plugin_rows() -> list[dict]:
    """Интеграции/плагины для админ-страницы (без секретов)."""
    from integrations import settings as integration_settings
    from integrations.runtime import get_registry

    reg = get_registry()
    rows: list[dict] = []
    for code in reg.ordered_codes():
        plugin = reg.get(code)
        manifest = plugin.manifest
        auth = manifest.auth

        status = plugin.status or "loaded"
        status_label = {
            "loaded": "Загружен",
            "degraded": "Деградирован",
            "misconfigured": "Некорректная конфигурация",
            "disabled": "Отключён",
        }.get(status, status)
        status_tone = {
            "loaded": "success",
            "degraded": "warning",
            "misconfigured": "danger",
            "disabled": "neutral",
        }.get(status, "neutral")
        if not manifest.available and status == "loaded":
            status = "disabled"
            status_label = "Отключён"
            status_tone = "neutral"

        oauth_flow = None
        config_rows = integration_settings.effective_config_for_ui(code)
        if manifest.oauth:
            oauth_flow = integration_settings.effective_oauth_flow(code)

        rows.append({
            "code": code,
            "title": manifest.title,
            "label": manifest.label,
            "version": plugin.info.version,
            "api_version": plugin.info.api_version,
            "oauth": bool(manifest.oauth),
            "auth_kind": auth.kind,
            "requires_connection": bool(manifest.requires_connection),
            "provides": list(plugin.info.provides),
            "dependencies": list(plugin.info.dependencies),
            "requires": list(plugin.info.requires),
            "available": bool(manifest.available),
            "status": status,
            "status_label": status_label,
            "status_tone": status_tone,
            "oauth_flow": oauth_flow,
            "config_rows": config_rows,
            "config_highlights": integration_settings.effective_config(code),
            "source_path": str(plugin.path),
        })
    return rows


@bp.post("/plugins/<code>/settings/<key>/reset")
@admin_required
def plugin_setting_reset(code: str, key: str):
    from integrations import settings as integration_settings

    try:
        integration_settings.reset_setting(code, key)
    except ValueError as exc:
        return redirect("/admin/plugins?error=" + quote(str(exc)), code=303)
    log_event("integration_setting_reset", owner=current_owner(), tool="admin", outcome=f"{code}:{key}")
    return redirect("/admin/plugins?ok=1", code=303)


@bp.get("/plugins")
@admin_required
def plugins():
    flash = ""
    if request.args.get("ok"):
        flash = "Изменения сохранены."
    elif request.args.get("error"):
        flash = request.args["error"]
    response = make_response(cabinet(
        current_owner(), "admin-plugins", "Плагины", "admin/plugins.html",
        plugins=_plugin_rows(), flash=flash))
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.get("/logs")
@admin_required
def logs():
    return cabinet(current_owner(), "admin-logs", "Системные логи", "admin/logs.html")


@bp.get("/data")
@admin_required
def data():
    return cabinet(current_owner(), "data", "Данные", "admin/data.html", **data_context())


@bp.get("/data.json")
@admin_required
def data_json():
    data = public_data.overview()
    return jsonify({"updated": data["updated"], "totals": data["totals"],
                    "week": data["week"], "prev_week": data["prev_week"],
                    "reliability": data["reliability"], "top_actions": data["top_actions"],
                    "weekly": data["weekly"], "days": data["days"],
                    "accounts": data["accounts"], "summary": public_data.summary(data)})


def _num(value) -> str:
    """Целое с разделителями разрядов как на остальных страницах."""
    return f"{int(value or 0):,}".replace(",", " ")


def _money(value) -> str:
    """Рубли (уже не копейки) без ложной точности для целых сумм."""
    number = float(value or 0)
    if number.is_integer():
        return f"{_num(int(number))} ₽"
    return f"{number:,.2f}".replace(",", " ").replace(".", ",") + " ₽"


def _billing_admin_rows(overview: dict) -> list[dict]:
    """Строки таблицы: логин владельца, тариф, статус, период и usage."""
    rows = []
    for item in overview["owners"]:
        label, tone = BILLING_STATUS.get(
            item["status"], (item["status"] or "—", "neutral")
        )
        # Неизвестный/удалённый тариф сервис трактует как Free (fail-closed).
        plan = PLANS.get(item["plan"]) or PLANS[PLAN_FREE]
        rows.append({
            "owner": item["owner"],
            "plan_name": plan["name"],
            "status_label": label,
            "status_tone": tone,
            "period_end": (item["period_end"] or "")[:10] or "—",
            "usage_30d": _num(item["usage_30d"]),
        })
    return rows


def _billing_admin_context() -> dict:
    overview = admin_overview()
    cards = [
        {"title": "Активные платные", "value": _num(overview["active_paid"]),
         "hint": "Действующий оплаченный период"},
        {"title": "Free", "value": _num(overview["free"]),
         "hint": "Не входит в выручку"},
        {"title": "MRR", "value": _money(overview["mrr_rub"]),
         "hint": "Сумма цен активных платных тарифов"},
        {"title": "Ожидают оплаты", "value": _num(overview["past_due"]),
         "hint": f"Grace-период: {GRACE_DAYS} дн."},
        {"title": "Оплаты за 30 дней", "value": _money(overview["payments_30d"]),
         "hint": "Только успешные платежи"},
    ]
    return {
        "overview": overview,
        "cards": cards,
        "rows": _billing_admin_rows(overview),
    }


@bp.get("/billing")
@admin_required
def billing():
    response = make_response(cabinet(
        current_owner(), "admin-billing", "Подписки и выручка", "admin/billing.html",
        **_billing_admin_context()))
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.get("/billing.json")
@admin_required
def billing_json():
    """Агрегаты без PII: логины владельцев, без почты, токенов и платёжных id."""
    response = jsonify(admin_overview())
    response.headers["Cache-Control"] = "no-store"
    return response
