"""Аутентификация и авторизация кабинета."""

from __future__ import annotations

from functools import wraps
from urllib.parse import quote

from flask import abort, redirect, request, session

from auth import admins as admin_store


def current_owner() -> str | None:
    return session.get("owner")


def real_owner() -> str | None:
    """Реальный владелец сессии (админ при impersonation, иначе owner)."""
    return session.get("impersonator") or session.get("owner")


def is_impersonating() -> bool:
    return bool(session.get("impersonator") and session.get("owner"))


def login_redirect():
    """Редирект на вход с возвратом. 302 + no-store: 301 браузеры кешируют навсегда."""
    target = request.full_path if request.query_string else request.path
    if target.endswith("?"):
        target = target[:-1]
    response = redirect(f"/login?next={quote(target, safe='')}&reset=1", code=302)
    response.headers["Cache-Control"] = "no-store"
    return response


def is_admin() -> bool:
    owner = real_owner()
    return bool(owner and admin_store.is_admin(owner))


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_owner():
            return login_redirect()
        return view(*args, **kwargs)
    return wrapped


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not real_owner():
            return login_redirect()
        # Имперсонация: доступ к admin-маршрутам разрешён только реальному админу.
        admin = session.get("impersonator") or session.get("owner")
        if not admin or not admin_store.is_admin(admin):
            abort(403)
        return view(*args, **kwargs)
    return wrapped
