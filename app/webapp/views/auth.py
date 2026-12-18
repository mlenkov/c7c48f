"""Вход и выход, OAuth Яндекс ID."""

from __future__ import annotations

import hmac
import os
import secrets
import time
from urllib.parse import urlparse

from flask import (Blueprint, current_app, make_response, redirect, render_template, request,
                   session)

from auth import users as user_store
from auth import yandex as yandex_auth
from auth.api_tokens import verify as verify_api_token
from auth.secrets import SecretStore, generate_key
from storage import app_config
from webapp.security import current_owner

try:
    from mais_mcp.audit import log_event as _audit_log_event
except Exception:  # pragma: no cover - audit must not break login
    _audit_log_event = None

bp = Blueprint("auth", __name__)

_LOGIN_THROTTLE_LIMIT = 5
_LOGIN_THROTTLE_WINDOW = 60.0
_LOGIN_THROTTLE_MAX_BACKOFF = 900.0
_LOGIN_THROTTLE: dict[tuple[str, str], dict] = {}


def check_login_throttle(owner: str) -> tuple[bool, int]:
    """Rate limit for password login (5 attempts / window per IP+login).

    Returns (allowed, retry_after_seconds).
    """
    ip = _login_client_ip(request)
    return _login_throttle_check((ip, (owner or "").strip().lower()))


def _login_throttle_check(key: tuple[str, str]) -> tuple[bool, int]:
    """Return (allowed, retry_after_seconds).

    Token bucket / sliding window: allow first LIMIT attempts per WINDOW seconds
    per (IP, login). On overflow, block with exponential backoff.
    """
    now = time.monotonic()
    st = _LOGIN_THROTTLE.get(key)
    if st is None:
        st = {"attempts": [], "blocked_until": 0.0, "violations": 0}
        _LOGIN_THROTTLE[key] = st
    window_start = now - _LOGIN_THROTTLE_WINDOW
    st["attempts"] = [t for t in st["attempts"] if t > window_start]
    if st["blocked_until"] > now:
        return False, max(1, int(st["blocked_until"] - now + 0.999))
    if len(st["attempts"]) >= _LOGIN_THROTTLE_LIMIT:
        st["violations"] = int(st.get("violations", 0)) + 1
        backoff = min(
            _LOGIN_THROTTLE_WINDOW * (2 ** (st["violations"] - 1)),
            _LOGIN_THROTTLE_MAX_BACKOFF,
        )
        st["blocked_until"] = now + backoff
        st["attempts"] = []  # reset window after lockout is issued
        return False, max(1, int(backoff + 0.999))
    st["attempts"].append(now)
    if len(_LOGIN_THROTTLE) > 10000:
        _prune_login_throttle(now)
    return True, 0


def _prune_login_throttle(now: float) -> None:
    stale = []
    for k, st in _LOGIN_THROTTLE.items():
        attempts = [t for t in st.get("attempts", []) if t > now - _LOGIN_THROTTLE_WINDOW]
        blocked = float(st.get("blocked_until", 0.0))
        if not attempts and blocked <= now:
            stale.append(k)
        else:
            st["attempts"] = attempts
    for k in stale:
        _LOGIN_THROTTLE.pop(k, None)


def _login_client_ip(req) -> str:
    # Do not trust X-Forwarded-For by default (spoofable). remote_addr is the
    # stable peer address seen by the app; deployments behind a trusted proxy
    # should normalize remote_addr at the proxy layer.
    return (req.remote_addr or "unknown").strip() or "unknown"

LOGIN_COOKIE = "mais_login_next"
SETUP_COOKIE = "mais_setup_ok"


def _setup_secret() -> str:
    env = (os.environ.get("MAIS_MCP_SETUP_SECRET") or "").strip()
    if env:
        return env
    try:
        return str(app_config.load().get("setup_secret") or "").strip()
    except Exception:
        return ""


def setup_required() -> bool:
    # Первый запуск: только когда БД пустая И задан setup secret.
    return user_store.count_users() == 0 and setup_configured()


def setup_configured() -> bool:
    return bool(_setup_secret())


def _setup_token() -> str:
    # HMAC over static marker using app secret key.
    key = (current_app.config.get("SECRET_KEY") or "").encode("utf-8")
    msg = b"mais-setup-ok"
    return hmac.new(key, msg, "sha256").hexdigest()


def setup_verified(req) -> bool:
    cookie = req.cookies.get(SETUP_COOKIE, "")
    if not cookie:
        return False
    return hmac.compare_digest(cookie, _setup_token())


def _clean_next(value: str | None) -> str:
    """Только локальный путь: защита от open redirect."""
    if not value:
        return ""
    value = value.strip()
    if len(value) > 500 or "\\" in value or any(ch in value for ch in "\r\n\t"):
        return ""
    parsed = urlparse(value)
    if parsed.scheme or parsed.netloc:
        return ""
    if not value.startswith("/") or value.startswith("//"):
        return ""
    if value.startswith(("/login", "/logout", "/auth/")):
        return ""
    return value


def _no_store(response):
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.get("/login")
def login_page():
    if install_required() and request.args.get("skip_setup") != "1":
        return redirect("/setup", code=302)
    next_url = _clean_next(request.args.get("next"))
    required = setup_required()
    verified = setup_verified(request) if required else False
    show_local = request.args.get("mode") == "local" or (required and not verified)
    response = make_response(render_template(
        "public/login.html",
        next_url=next_url,
        setup_required=required,
        setup_configured=setup_configured(),
        setup_verified=verified,
        setup_error="",
        show_local=show_local,
        yandex_configured=yandex_login_configured(),
    ))
    _no_store(response)
    if request.args.get("reset") == "1":
        # Сбрасываем закешированные браузером 301 со старых версий приложения.
        response.headers["Clear-Site-Data"] = '"cache"'
    return response


@bp.post("/setup/verify")
def setup_verify():
    next_url = _clean_next(request.form.get("next") or request.args.get("next"))
    required = setup_required()
    configured = setup_configured()
    provided = (request.form.get("setup_secret") or "").strip()
    ok = required and configured and hmac.compare_digest(provided, _setup_secret())
    if ok:
        response = redirect(f"/login?next={next_url}" if next_url else "/login", code=303)
        response.set_cookie(SETUP_COOKIE, _setup_token(), httponly=True, samesite="Lax",
                            max_age=600, path="/", secure=bool(current_app.config.get("PREFERRED_URL_SCHEME") == "https"))
        return _no_store(response)
    error = "Setup secret не настроен на сервере." if required and not configured else "Неверный setup secret."
    response = make_response(render_template(
        "public/login.html",
        next_url=next_url,
        setup_required=required,
        setup_configured=configured,
        setup_verified=False,
        setup_error=error,
    ), 400)
    return _no_store(response)


@bp.get("/login/token")
def token_page():
    next_url = _clean_next(request.args.get("next"))
    return _no_store(make_response(
        render_template("public/token_login.html", next_url=next_url)))


@bp.post("/login/password")
def login_password():
    next_url = _clean_next(request.form.get("next") or request.args.get("next"))
    login = (request.form.get("login") or "").strip()
    password = request.form.get("password") or ""
    ip = _login_client_ip(request)
    login_norm = login.lower()
    allowed, retry_after = check_login_throttle(login_norm)
    if not allowed:
        if _audit_log_event is not None:
            try:
                _audit_log_event(
                    "login_throttled",
                    owner=login_norm,
                    tool="login_password",
                    outcome="throttled",
                    input_data={"ip": ip, "login": login_norm},
                )
            except Exception:
                pass
        response = make_response(render_template(
            "public/login.html", next_url=next_url,
            setup_required=setup_required(),
            setup_configured=setup_configured(),
            setup_verified=setup_verified(request) if setup_required() else False,
            setup_error="Слишком много попыток входа. Попробуйте позже.",
            show_local=True,
            yandex_configured=yandex_login_configured(),
        ), 429)
        response.headers["Retry-After"] = str(retry_after)
        return _no_store(response)
    user = user_store.verify_password(login, password)
    if not user:
        return _no_store(make_response(render_template(
            "public/login.html", next_url=next_url,
            setup_required=setup_required(),
            setup_configured=setup_configured(),
            setup_verified=setup_verified(request) if setup_required() else False,
            setup_error="Неверный логин или пароль.",
            show_local=True,
            yandex_configured=yandex_login_configured(),
        ), 401))
    session.clear()
    session.permanent = True
    session["owner"] = user["owner"]
    return redirect(next_url or "/integrations", code=303)


@bp.post("/login")
@bp.post("/login/token")
def login_submit():
    next_url = _clean_next(request.form.get("next") or request.args.get("next"))
    token = request.form.get("token", "")
    owner = verify_api_token(token)
    if not owner:
        return _no_store(make_response(
            render_template("public/login.html", next_url=next_url), 401))
    session.clear()
    session.permanent = True
    session["owner"] = owner
    return redirect(next_url or "/integrations", code=303)


@bp.post("/logout")
def logout():
    session.clear()
    return redirect("/login?reset=1", code=303)


def install_required() -> bool:
    cfg = app_config.load()
    has_keys = bool((os.environ.get("MAIS_MCP_TOKEN_ENCRYPTION_KEY") or cfg.get("token_encryption_key")) and (os.environ.get("MAIS_MCP_SECRET_KEY") or os.environ.get("FLASK_SECRET_KEY") or cfg.get("secret_key")))
    # Мастер установки только для совсем свежей установки без ключей и пользователей.
    return (not has_keys) and user_store.count_users() == 0


def yandex_login_configured() -> bool:
    try:
        from auth import yandex as yandex_auth
        app = yandex_auth.app_credentials()
        return bool(app.get("client_id") and app.get("client_secret"))
    except Exception:
        return bool(os.environ.get("MAIS_MCP_YANDEX_CLIENT_ID") and os.environ.get("MAIS_MCP_YANDEX_CLIENT_SECRET"))


def setup_next_step() -> str:
    if install_required():
        return "owner"
    cfg = app_config.load()
    if cfg.get("setup_stage") == "yandex" and not yandex_login_configured():
        return "yandex"
    return ""


@bp.get("/setup")
def setup_page():
    step = setup_next_step()
    if step == "yandex":
        return redirect("/setup/yandex", code=302)
    cfg = app_config.load()
    installed = step == ""
    default_base = str(cfg.get("public_base") or "").strip()
    if not default_base:
        default_base = request.host_url.rstrip("/")
    return _no_store(make_response(render_template(
        "public/setup.html",
        installed=installed,
        cfg=cfg,
        public_base=default_base,
        admin_login="owner",
        admin_email="",
        admin_name="",
        error="",
    )))


@bp.post("/setup")
def setup_submit():
    if not install_required():
        return redirect("/login", code=303)
    form = request.form
    admin_login = (form.get("admin_login") or "").strip().lower()
    admin_name = (form.get("admin_name") or "").strip()
    admin_email = (form.get("admin_email") or "").strip()
    password = form.get("password") or ""
    password2 = form.get("password2") or ""
    public_base = (form.get("public_base") or "").strip().rstrip("/")
    setup_secret = (form.get("setup_secret") or "").strip()
    error = ""
    try:
        if not setup_secret:
            setup_secret = secrets.token_urlsafe(24)
        if password != password2:
            raise ValueError("Пароли не совпадают.")
        owner = user_store.normalize_login(admin_login)
        cfg = app_config.load()
        if not (os.environ.get("MAIS_MCP_TOKEN_ENCRYPTION_KEY") or cfg.get("token_encryption_key")):
            cfg["token_encryption_key"] = generate_key()
        if not (os.environ.get("MAIS_MCP_SECRET_KEY") or os.environ.get("FLASK_SECRET_KEY") or cfg.get("secret_key")):
            cfg["secret_key"] = secrets.token_hex(32)
        if public_base:
            cfg["public_base"] = public_base
        if setup_secret:
            cfg["setup_secret"] = setup_secret
        app_config.save(cfg)
        # Make sure secrets module sees generated key in this process
        os.environ.setdefault("MAIS_MCP_TOKEN_ENCRYPTION_KEY", str(cfg.get("token_encryption_key") or ""))
        os.environ.setdefault("MAIS_MCP_SECRET_KEY", str(cfg.get("secret_key") or ""))
        if public_base:
            os.environ.setdefault("MAIS_MCP_PUBLIC_BASE", public_base)
        cfg["setup_stage"] = "yandex"
        app_config.save(cfg)
        # Применяем ключи в текущем процессе (важно при установке без рестарта).
        current_app.config["SECRET_KEY"] = str(cfg.get("secret_key") or current_app.config.get("SECRET_KEY") or "")
        current_app.config["PUBLIC_BASE"] = str(cfg.get("public_base") or current_app.config.get("PUBLIC_BASE") or "")
        existing = user_store.get(owner)
        if not existing:
            user_store.upsert(owner, email=admin_email, name=admin_name, make_owner=True)
        user_store.set_password(owner, password)
        # auto-login as owner
        session.clear()
        session.permanent = True
        session["owner"] = owner
        return redirect("/setup/yandex", code=303)
    except Exception as exc:
        error = str(exc) or "Ошибка установки"
    return _no_store(make_response(render_template(
        "public/setup.html",
        installed=False,
        cfg=app_config.load(),
        public_base=public_base,
        admin_login=admin_login,
        admin_email=admin_email,
        admin_name=admin_name,
        error=error,
    ), 400))


@bp.get("/setup/yandex")
def setup_yandex_page():
    cfg = app_config.load()
    owner = session.get("owner")
    if not owner or not user_store.is_owner(owner):
        return redirect("/login?mode=local&next=/setup/yandex", code=302)
    default_base = str(cfg.get("public_base") or request.host_url.rstrip("/")).strip().rstrip("/")
    redirect_uri = f"{default_base}/auth/yandex/callback" if default_base else ""
    configured = yandex_login_configured()
    return _no_store(make_response(render_template(
        "public/setup_yandex.html",
        client_id="",
        redirect_uri=redirect_uri,
        public_base=default_base,
        error="",
        configured=configured,
    )))


def _probe_yandex_app(client_id: str, client_secret: str, redirect_uri: str) -> dict:
    """Проверка пары client_id/client_secret без пользовательского логина.

    Используем token endpoint с заведомо неверным code. Если credentials пары
    приняты, Яндекс обычно возвращает invalid_grant (код неверный). Если пара
    неверна — invalid_client/unauthorized_client.
    """
    import json as _json
    import urllib.parse as _up
    import urllib.request as _ur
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
        resp = _ur.urlopen(req, timeout=15)
        body = resp.read().decode("utf-8", errors="ignore")
    except _ur.HTTPError as e:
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
        return {"ok": True, "stage": "credentials", "message": "Client ID и Client secret приняты Яндекс OAuth (пара корректна). Scopes проверяются при первом входе."}
    if err == "invalid_client":
        # может быть и неверный id, и неверный secret
        text = (desc or "").lower()
        if "client_id" in text or "application" in text:
            return {"ok": False, "stage": "client_id", "message": "Яндекс OAuth отклонил Client ID. Проверьте ID приложения."}
        return {"ok": False, "stage": "credentials", "message": "Яндекс OAuth отклонил пару Client ID/Client secret. Проверьте secret."}
    if err == "unauthorized_client":
        return {"ok": False, "stage": "credentials", "message": "Приложение не авторизовано для этого запроса. Проверьте тип приложения и настройки."}
    if err in ("invalid_request", "redirect_uri_mismatch"):
        return {"ok": True, "stage": "credentials", "message": "Credentials приняты, но есть замечание к redirect/request. Проверьте Redirect URI в Яндекс OAuth."}
    if err:
        return {"ok": False, "stage": "credentials", "message": f"Яндекс OAuth: {err}. {desc}".strip()}
    return {"ok": False, "stage": "unknown", "message": "Неожиданный ответ Яндекс OAuth при проверке."}


@bp.post("/setup/yandex/test")
def setup_yandex_test():
    owner = session.get("owner")
    if not owner or not user_store.is_owner(owner):
        return {"ok": False, "message": "Нужна авторизация owner."}, 403
    payload = request.get_json(silent=True) or request.form
    client_id = (payload.get("client_id") or "").strip()
    client_secret = (payload.get("client_secret") or "").strip()
    cfg = app_config.load()
    public_base = (payload.get("public_base") or cfg.get("public_base") or request.host_url.rstrip("/")).strip().rstrip("/")
    redirect_uri = (payload.get("redirect_uri") or "").strip() or f"{public_base}/auth/yandex/callback"
    # If secret not provided, try saved one (for re-check)
    if not client_secret:
        try:
            from auth import yandex as yandex_auth
            creds = yandex_auth.app_credentials()
            if creds.get("client_id") == client_id:
                client_secret = creds.get("client_secret") or ""
        except Exception:
            pass
    result = _probe_yandex_app(client_id, client_secret, redirect_uri)
    status = 200 if result.get("ok") else 400
    return result, status


@bp.post("/setup/yandex")
def setup_yandex_submit():
    cfg = app_config.load()
    owner = session.get("owner")
    if not owner or not user_store.is_owner(owner):
        return redirect("/login?mode=local&next=/setup/yandex", code=302)
    client_id = (request.form.get("client_id") or "").strip()
    client_secret = (request.form.get("client_secret") or "").strip()
    public_base = (request.form.get("public_base") or cfg.get("public_base") or request.host_url.rstrip("/")).strip().rstrip("/")
    redirect_uri = (request.form.get("redirect_uri") or "").strip() or f"{public_base}/auth/yandex/callback"
    if public_base:
        cfg["public_base"] = public_base
        app_config.save(cfg)
        current_app.config["PUBLIC_BASE"] = public_base
    if not redirect_uri and public_base:
        redirect_uri = f"{public_base}/auth/yandex/callback"
    if not client_id:
        return _no_store(make_response(render_template(
            "public/setup_yandex.html", client_id=client_id, redirect_uri=redirect_uri,
            public_base=public_base, error="Укажите Client ID приложения Яндекс OAuth.", configured=False), 400))
    if len(client_id) != 32 or any(c not in "0123456789abcdef" for c in client_id.lower()):
        return _no_store(make_response(render_template(
            "public/setup_yandex.html", client_id=client_id, redirect_uri=redirect_uri,
            public_base=public_base, error="Client ID должен быть 32-символьным hex (как в Яндекс OAuth).", configured=False), 400))
    try:
        from auth import yandex as yandex_auth
        key = yandex_auth._key()
        store = SecretStore(yandex_auth.LOGIN_APP_REF, key)
        store.put("client_id", client_id)
        if client_secret:
            store.put("client_secret", client_secret)
        else:
            existing = store.get("client_secret")
            if not existing:
                raise ValueError("Укажите Client secret.")
        store.put("redirect_uri", redirect_uri)
        cfg["yandex_login_skipped"] = False
        cfg["setup_stage"] = "done"
        app_config.save(cfg)
        return redirect("/integrations", code=303)
    except Exception as exc:
        return _no_store(make_response(render_template(
            "public/setup_yandex.html", client_id=client_id, redirect_uri=redirect_uri,
            public_base=public_base, error=str(exc), configured=False), 400))


@bp.get("/auth/yandex/start")
def yandex_start():
    if setup_required() and not setup_verified(request):
        return redirect("/login?reset=1", code=303)
    state = yandex_auth.state()
    next_url = _clean_next(request.args.get("next"))
    response = redirect(yandex_auth.authorize_url(state), code=303)
    response.set_cookie("mais_oauth_state", state, httponly=True, samesite="Lax",
                        max_age=600, path="/")
    if next_url:
        response.set_cookie(LOGIN_COOKIE, next_url, httponly=True, samesite="Lax",
                            max_age=600, path="/")
    return response


@bp.get("/auth/yandex/callback")
def yandex_callback():
    code = request.args.get("code", "")
    state = request.args.get("state", "")
    stored = request.cookies.get("mais_oauth_state", "")
    digest = yandex_auth.code_hash(code) if code else ""
    agent = request.headers.get("User-Agent", "")[:160]
    next_url = _clean_next(request.cookies.get(LOGIN_COOKIE))

    def finish(owner: str, yandex_login: str | None = None, *, replay: bool = False):
        known_login = session.get("yandex_login", "") if yandex_login is None else yandex_login
        if replay and session.get("owner") != owner:
            # Повтор чужого кода не должен оставить в сессии логин другого
            # аккаунта: владелец берётся из оставшегося кода, логин очищается.
            known_login = ""
        session.clear()
        session.permanent = True
        session["owner"] = owner
        if known_login:
            session["yandex_login"] = known_login
        response = redirect(next_url or "/integrations", code=303)
        response.delete_cookie("mais_oauth_state", path="/")
        response.delete_cookie(LOGIN_COOKIE, path="/")
        return response

    def fail(message: str, event: str, detail: str = ""):
        yandex_auth.log_attempt(event, code=digest[:12], detail=detail, ua=agent)
        body = make_response(render_template("public/error.html", code=400,
                                             message=message), 400)
        body.delete_cookie("mais_oauth_state", path="/")
        body.delete_cookie(LOGIN_COOKIE, path="/")
        return _no_store(body)

    error = request.args.get("error", "")[:200]
    if error:
        description = request.args.get("error_description", "")[:200]
        return fail(
            f"Яндекс не дал доступ: {description or error}. "
            "Выберите аккаунт и разрешите вход.",
            "oauth_error", detail=error)

    if not code:
        return fail("Вход через Яндекс не вернул код. Начните вход заново.", "missing_code")

    if not stored:
        if session.get("owner"):
            yandex_auth.log_attempt("no_state_but_session", code=digest[:12], ua=agent)
            return finish(session["owner"])
        return fail("Ссылка входа устарела. Вернитесь на страницу входа и попробуйте снова.",
                    "state_missing")

    if not secrets.compare_digest(state, stored):
        return fail("Ссылка входа устарела: параметр state не совпал. Попробуйте снова.",
                    "state_mismatch")

    owner = yandex_auth.code_owner(digest)
    replayed = bool(owner)
    yandex_login: str | None = None
    if owner:
        yandex_auth.log_attempt("replay", code=digest[:12], owner=owner, ua=agent)
    else:
        yandex_login = ""
        try:
            if setup_required() and not setup_verified(request):
                return fail("Первый запуск: подтвердите setup secret на странице входа.", "setup_required")
            token = yandex_auth.exchange(code)
            info = yandex_auth.user_info(token)
            login_raw = info.get("login") or ""
            if login_raw:
                try:
                    yandex_login = user_store.normalize_login(login_raw)
                except ValueError:
                    yandex_login = ""
            owner = yandex_auth.owner_for(info)
            user_store.upsert(
                owner,
                email=info.get("default_email") or info.get("email") or "",
                name=info.get("real_name") or info.get("display_name") or "",
                make_owner=setup_required() and setup_verified(request),
            )
        except yandex_auth.YandexAuthError as exc:
            detail = str(exc)[:240]
            if "invalid_grant" in detail:
                return fail("Код входа уже использован или устарел. Вернитесь на страницу "
                            "входа и попробуйте снова. (invalid_grant)", "invalid_grant", detail)
            return fail("Не удалось войти через Яндекс. Попробуйте ещё раз.", "exchange_error",
                        detail)
        except Exception as exc:  # noqa: BLE001
            return fail("Не удалось войти через Яндекс. Попробуйте ещё раз.",
                        "unexpected_error", repr(exc)[:240])
        yandex_auth.remember_code(digest, owner)
        yandex_auth.log_attempt("success", code=digest[:12], owner=owner, ua=agent)

    return finish(owner, yandex_login, replay=replayed)
