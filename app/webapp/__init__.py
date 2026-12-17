"""Фабрика Flask-приложения MAIS MCP."""

from __future__ import annotations

import os
import secrets
from datetime import datetime, timezone

from flask import Flask, g, render_template

from webapp.config import ROOT, Config
from webapp.extensions import csrf


def _csp_strict() -> bool:
    return os.environ.get("MAIS_MCP_CSP_STRICT", "0").lower() in ("1", "true", "yes", "on")


def _csp_nonce() -> str:
    nonce = getattr(g, "csp_nonce", None)
    if not nonce:
        nonce = secrets.token_urlsafe(16)
        g.csp_nonce = nonce
    return nonce


def _build_csp(nonce: str, *, strict: bool) -> str:
    # script-src: strict rollout removes unsafe-inline and requires per-request nonce.
    # Transitional mode keeps unsafe-inline for staged rollout (MAIS_MCP_CSP_STRICT=0).
    script_src = f"'self' 'nonce-{nonce}'" if strict else "'self' 'unsafe-inline'"
    # style-src keeps unsafe-inline temporarily (tech debt, see DECISIONS T-6.1/A14).
    return "; ".join([
        "default-src 'self'",
        f"script-src {script_src}",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: https:",
        "font-src 'self' data:",
        "connect-src 'self'",
        "frame-ancestors 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "object-src 'none'",
    ])


def create_app(config_object: type = Config) -> Flask:
    app = Flask(__name__, static_folder=str(ROOT / "static"),
                template_folder="templates")
    app.config.from_object(config_object)
    csrf.init_app(app)

    from webapp.views.admin import bp as admin_bp
    from webapp.views.api import bp as api_bp
    from webapp.views.auth import bp as auth_bp
    from webapp.views.billing import bp as billing_bp
    from webapp.views.cabinet import bp as cabinet_bp
    from webapp.views.mcp import bp as mcp_bp
    from webapp.views.oauth import bp as oauth_bp
    from webapp.views.public import bp as public_bp

    for blueprint in (public_bp, auth_bp, cabinet_bp, admin_bp, api_bp, oauth_bp,
                      mcp_bp, billing_bp):
        app.register_blueprint(blueprint)

    @app.before_request
    def ensure_csp_nonce():
        _csp_nonce()

    @app.context_processor
    def inject_site():
        return {"site_name": "MAIS MCP",
                "current_year": datetime.now(timezone.utc).year,
                "csp_nonce": _csp_nonce()}

    @app.after_request
    def security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers["X-Frame-Options"] = "DENY"
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
        response.headers["Content-Security-Policy"] = _build_csp(
            _csp_nonce(), strict=_csp_strict())
        return response

    @app.errorhandler(403)
    def forbidden(_):
        return render_template("public/error.html", code=403,
                               message="Доступно только суперпользователям"), 403

    @app.errorhandler(404)
    def not_found(_):
        return render_template("public/error.html", code=404,
                               message="Страница не найдена"), 404

    @app.errorhandler(500)
    def server_error(_):
        return render_template("public/error.html", code=500,
                               message="Внутренняя ошибка"), 500

    return app
