"""JSON API кабинета."""

from __future__ import annotations

import re

from flask import Blueprint, jsonify, request

from mais_mcp.audit import log_event
from mais_mcp.errors import ToolError
from storage import cabinet as store
from webapp.security import current_owner, is_impersonating

bp = Blueprint("api", __name__, url_prefix="/api")


def _fail(status: int, message: str):
    return jsonify({"error": message}), status


@bp.get("/integrations")
def list_integrations():
    owner = current_owner()
    if not owner:
        return _fail(401, "unauthorized")
    rows = store.connections(owner)
    return jsonify({"integrations": [
        {k: r.get(k) for k in ("connection_id", "source", "label", "account_ref",
                               "site_id", "auth_type", "expires_at", "validation_state",
                               "validation_message", "checked_at", "created_at")}
        for r in rows]})


@bp.post("/integrations")
def add_integration():
    owner = current_owner()
    if not owner:
        return _fail(401, "unauthorized")
    data = request.get_json(silent=True) or {}
    try:
        cid = store.add_connection(owner, data.get("source", ""), data.get("label", ""), data)
        log_event("cabinet", owner=owner, tool="integration.create", connection_id=cid, outcome="ok")
        return jsonify({"ok": True, "id": cid})
    except ValueError as exc:
        return _fail(400, str(exc))


@bp.get("/integrations/<ident>")
def get_integration(ident: str):
    """Карточка подключения для формы редактирования: только там нужен context_md."""
    owner = current_owner()
    if not owner:
        return _fail(401, "unauthorized")
    try:
        row = store.connection_context(owner, ident)
    except ValueError as exc:
        return _fail(404, str(exc))
    keys = ("connection_id", "source", "label", "account_ref", "site_id", "auth_type",
            "expires_at", "validation_state", "validation_message", "checked_at",
            "shared_account_id", "goals", "context_md")
    return jsonify({k: row.get(k) for k in keys})


@bp.patch("/integrations/<ident>")
def update_integration(ident: str):
    owner = current_owner()
    if not owner:
        return _fail(401, "unauthorized")
    try:
        store.update_connection(owner, ident, request.get_json(silent=True) or {})
        return jsonify({"ok": True})
    except ValueError as exc:
        return _fail(400, str(exc))


@bp.delete("/integrations/<ident>")
def delete_integration(ident: str):
    owner = current_owner()
    if not owner:
        return _fail(401, "unauthorized")
    if is_impersonating():
        return _fail(403, "Опасное действие запрещено в режиме impersonation")
    try:
        store.delete_connection(owner, ident)
        return jsonify({"ok": True})
    except ValueError as exc:
        return _fail(400, str(exc))


@bp.post("/integrations/<ident>/verify")
def verify_integration(ident: str):
    owner = current_owner()
    if not owner:
        return _fail(401, "unauthorized")
    try:
        return jsonify(store.verify_connection(owner, ident))
    except ValueError as exc:
        return _fail(400, str(exc))
    except Exception as exc:  # noqa: BLE001 — наружу только безопасный текст
        from providers.yandex.common import redact

        return _fail(502, redact(str(exc)) or "Проверка не удалась")


@bp.post("/callibri/verify")
def callibri_verify():
    owner = current_owner()
    if not owner:
        return _fail(401, "unauthorized")
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or data.get("user_email") or "").strip()
    token = (data.get("token") or "").strip()
    label = (data.get("label") or "Callibri").strip()[:80]
    if not re.fullmatch(r"[A-Za-z0-9@._+-]{3,120}", email) or not token:
        return _fail(400, "Укажите email и API-токен Callibri")
    from integrations import registry
    from providers.callibri.live import fetch_sites
    from providers.yandex.common import ProviderError, redact

    descriptor = registry.get("callibri")
    verification = descriptor.verification
    if verification is None:
        return _fail(500, "Callibri verification is not configured")
    if verification.action != "callibri.sites.list":
        return _fail(500, f"Unsupported verification action: {verification.action}")
    select_field = verification.select
    try:
        sites = fetch_sites(email, token)
    except ProviderError as exc:
        return _fail(502, redact(str(exc)))
    clean = [{"site_id": int(s.get(select_field, 0)),
              "sitename": s.get("sitename") or "",
              "domains": s.get("domains") or "",
              "active": str(s.get("active", "")).lower() == "true"}
             for s in sites if str(s.get(select_field, "")).isdigit()]
    if not clean:
        return _fail(400, "Доступ подтверждён, но проектов не найдено")
    token_ref = store.create_callibri_pending(owner, email, token, label, clean)
    log_event("callibri_verify", owner=owner, tool="callibri.verify", outcome="ok")
    return jsonify({"ok": True, "token_ref": token_ref, "sites": clean})


@bp.post("/callibri/connect")
def callibri_connect():
    owner = current_owner()
    if not owner:
        return _fail(401, "unauthorized")
    data = request.get_json(silent=True) or {}
    token_ref = (data.get("token_ref") or "").strip()
    site_raw = str(data.get("site_id") or "").strip()
    if not re.fullmatch(r"callibri-[a-f0-9]{10}", token_ref) or not site_raw.isdigit():
        return _fail(400, "Некорректные данные подключения")
    from integrations import registry

    verification = registry.get("callibri").verification
    if verification is None or verification.select != "site_id":
        return _fail(500, "Callibri verification is not configured")
    try:
        connection_id = store.connect_callibri_pending(owner, token_ref, int(site_raw))
    except ValueError as exc:
        return _fail(400, str(exc))
    log_event("callibri_connect", owner=owner, tool="callibri.connect",
              connection_id=connection_id, outcome="ok")
    return jsonify({"ok": True, "id": connection_id})


@bp.get("/tokens")
def list_tokens():
    owner = current_owner()
    if not owner:
        return _fail(401, "unauthorized")
    return jsonify({"tokens": [
        {k: r.get(k) for k in ("token_id", "name", "prefix", "created_at", "expires_at", "scope")}
        for r in store.tokens(owner)]})


@bp.post("/tokens")
def create_token():
    owner = current_owner()
    if not owner:
        return _fail(401, "unauthorized")
    if is_impersonating():
        return _fail(403, "Опасное действие запрещено в режиме impersonation")
    data = request.get_json(silent=True) or {}
    days = data.get("days")
    scope = data.get("scope")
    try:
        created = store.create_token(
            owner,
            data.get("name", ""),
            int(days) if days not in (None, "") else None,
            scope=scope,
        )
        log_event("cabinet", owner=owner, tool="token.create", outcome="ok")
        return jsonify({**created, "ok": True})
    except ToolError as exc:
        return jsonify({"error": exc.as_dict()}), 400
    except ValueError as exc:
        return _fail(400, str(exc))


@bp.delete("/tokens/<ident>")
def revoke_token(ident: str):
    owner = current_owner()
    if not owner:
        return _fail(401, "unauthorized")
    if is_impersonating():
        return _fail(403, "Опасное действие запрещено в режиме impersonation")
    try:
        store.revoke_token(owner, ident)
        return jsonify({"ok": True})
    except ValueError as exc:
        return _fail(400, str(exc))


@bp.get("/projects")
def list_projects():
    owner = current_owner()
    if not owner:
        return _fail(401, "unauthorized")
    return jsonify({"projects": store.projects(owner)})


@bp.get("/projects/<ident>")
def get_project(ident: str):
    """Карточка проекта с полным контекстом (список его не читает)."""
    owner = current_owner()
    if not owner:
        return _fail(401, "unauthorized")
    try:
        item = store.project(owner, ident)
    except ValueError as exc:
        return _fail(404, str(exc))
    keys = ("project_id", "name", "description", "account_ids", "created_at",
            "updated_at", "context_md")
    return jsonify({k: item.get(k) for k in keys})


@bp.post("/projects")
def create_project():
    owner = current_owner()
    if not owner:
        return _fail(401, "unauthorized")
    data = request.get_json(silent=True) or {}
    try:
        pid = store.create_project(owner, data.get("name", ""), data.get("description", ""),
                                   data.get("context_md", ""), data.get("account_ids") or [])
        return jsonify({"ok": True, "id": pid})
    except ValueError as exc:
        return _fail(400, str(exc))


@bp.delete("/projects/<ident>")
def delete_project(ident: str):
    owner = current_owner()
    if not owner:
        return _fail(401, "unauthorized")
    if is_impersonating():
        return _fail(403, "Опасное действие запрещено в режиме impersonation")
    try:
        store.delete_project(owner, ident)
        return jsonify({"ok": True})
    except ValueError as exc:
        return _fail(400, str(exc))


@bp.post("/feedback")
def create_feedback():
    owner = current_owner()
    if not owner:
        return _fail(401, "unauthorized")
    data = request.get_json(silent=True) or {}
    try:
        fid = store.create_feedback(owner, data.get("kind", "bug"), data.get("title", ""),
                                    data.get("happened", ""), data.get("expected", ""),
                                    data.get("actual", ""))
        return jsonify({"ok": True, "id": fid})
    except ValueError as exc:
        return _fail(400, str(exc))


@bp.post("/settings")
def update_settings():
    owner = current_owner()
    if not owner:
        return _fail(401, "unauthorized")
    if is_impersonating():
        return _fail(403, "Опасное действие запрещено в режиме impersonation")
    data = request.get_json(silent=True) or {}
    store.save_settings(owner, data.get("display_name", ""), data.get("timezone", ""))
    return jsonify({"ok": True})
