"""OAuth провайдеров Яндекса."""

from __future__ import annotations

from flask import Blueprint, redirect, render_template, request, session

from auth import oauth_apps, yandex_provider
from auth.users import normalize_login
from mais_mcp.audit import log_event
from storage import cabinet as store
from webapp.security import current_owner, login_redirect

bp = Blueprint("oauth_provider", __name__, url_prefix="/oauth/yandex-provider")


@bp.get("/start")
def start():
    owner = current_owner()
    if not owner:
        return login_redirect()
    source = request.args.get("source", "direct")
    if not store.oauth_available(source):
        labels = ", ".join(
            store.SOURCES[code]["label"]
            for code in store.SOURCE_ORDER
            if store.oauth_available(code)
        )
        message = (f"OAuth поддерживается только для: {labels}."
                   if labels else "OAuth-источники не настроены.")
        return render_template("public/error.html", code=400, message=message), 400
    if not oauth_apps.configured(source):
        return render_template("public/error.html", code=503,
                               message=f"OAuth для источника {source} сейчас недоступен. "
                                       "Подключите его через токен или обратитесь "
                                       "к администратору."), 503
    if not oauth_apps.web_redirect(source):
        # API-приложение без Web-платформы: используем локальную страницу
        # кода подтверждения (не прямой редирект на Яндекс, чтобы не попасть
        # в callback без state при redirect-URI, настроенном в приложении).
        return redirect(f"/oauth/yandex-provider/code?source={source}", code=302)
    state = store.create_oauth_state(owner, source, request.args.get("integration_id"))
    return redirect(yandex_provider.authorize_url(source, state), code=302)


@bp.get("/code")
def code_page():
    owner = current_owner()
    if not owner:
        return login_redirect()
    source = request.args.get("source", "direct")
    if oauth_apps.web_redirect(source):
        return render_template("public/error.html", code=400,
                               message=f"Источник {source} использует OAuth-callback, "
                                       "а не код подтверждения."), 400
    if not oauth_apps.configured(source):
        return render_template("public/error.html", code=503,
                               message=f"OAuth для источника {source} не настроен."), 503
    from webapp.navigation import page_context

    return render_template(
        "cabinet/direct_code.html",
        **page_context(owner, "integrations"),
        source=source,
        label=store.SOURCES.get(source, {}).get("label", source),
        authorize_url=yandex_provider.code_authorize_url(source),
    )


@bp.post("/code")
def code_submit():
    owner = current_owner()
    if not owner:
        return login_redirect()
    source = request.form.get("source", "direct")
    code = (request.form.get("code") or "").strip()
    label = (request.form.get("label") or "").strip()
    if oauth_apps.web_redirect(source):
        return render_template("public/error.html", code=400,
                               message="Этот источник подключается через OAuth-callback."), 400
    if not code:
        return render_template("public/error.html", code=400,
                               message="Вставьте код подтверждения, который показал Яндекс."), 400
    try:
        data = yandex_provider.exchange_code(code, source)
        login_name = yandex_provider.login_for(data["access_token"])
        expected = session.get("yandex_login") or owner
        try:
            normalized_login = store.enforce_oauth_owner_binding(owner, login_name, expected=expected)
        except store.OwnerBindingError as exc:
            log_event("oauth_reject", owner=owner, tool="yandex_provider",
                      outcome=f"{source}:owner_binding:{exc.source}")
            if exc.source == "unknown":
                return render_template("public/error.html", code=502,
                                       message="Яндекс не вернул логин аккаунта: "
                                               "принадлежность не подтверждена. "
                                               "Начните подключение заново."), 502
            return render_template("public/error.html", code=403,
                                   message="Аккаунт Яндекса не совпадает с владельцем "
                                           "сессии."), 403
    except yandex_provider.ProviderOAuthError as exc:
        from providers.yandex.common import redact

        log_event("oauth_reject", owner=owner, tool="yandex_provider",
                  outcome=f"{source}:code_exchange")
        return render_template("public/error.html", code=502,
                               message=f"Не удалось подключить: {redact(str(exc))}"), 502
    except Exception as exc:  # noqa: BLE001
        from providers.yandex.common import redact

        log_event("oauth_reject", owner=owner, tool="yandex_provider",
                  outcome=f"{source}:code_error")
        return render_template("public/error.html", code=502,
                               message=f"Не удалось получить данные аккаунта: {redact(str(exc))}"), 502
    expires = store._expiry(data.get("expires_in"))
    try:
        connection_id = store.add_oauth_connection(
            owner, source, normalized_login, data["access_token"], data.get("refresh_token") or "", expires,
            expected_login=expected,
        )
    except store.OwnerBindingError as exc:
        log_event("oauth_reject", owner=owner, tool="yandex_provider",
                  outcome=f"{source}:owner_binding:{exc.source}")
        return render_template("public/error.html", code=403,
                               message="Аккаунт Яндекса не совпадает с владельцем сессии."), 403
    if label:
        store.update_connection(owner, connection_id, {"name": label})
    log_event("oauth_connect", owner=owner, tool="yandex_provider", outcome=source)
    return redirect("/integrations?connected=" + source, code=303)


@bp.get("/callback")
def callback():
    owner = current_owner()
    if not owner:
        return login_redirect()
    error = request.args.get("error", "")[:200]
    if error:
        # Ошибку согласия показываем отдельно и не расходуем state.
        detail = (request.args.get("error_description") or error)[:200]
        return render_template("public/error.html", code=400,
                               message=f"Яндекс не дал доступ: {detail}. "
                                       "Выберите аккаунт и разрешите доступ."), 400
    code = request.args.get("code", "")
    state = request.args.get("state", "")
    row = store.pop_oauth_state(state, owner) if state else None
    if not code or row is None:
        # Нет state: устаревшая ссылка или код подтверждения (Direct code-flow)
        # ошибочно попал в callback. Направляем на повторное подключение.
        return render_template("public/error.html", code=400,
                               message="OAuth state истёк или не совпал. "
                                       "Если вы подключаете Директ по коду подтверждения, "
                                       "вставьте код на странице подключения (не открывайте "
                                       "ссылку callback). Начните подключение заново на "
                                       "странице «Интеграции»."), 400
    try:
        source = row["source"]
        data = yandex_provider.exchange(code, source)
        login_name = yandex_provider.login_for(data["access_token"])
        # Привязка к владельцу сессии: чужой Яндекс-аккаунт нельзя подключить
        # ни новым connection, ни переподключением существующего. Админ — не
        # исключение: правило одинаково для всех ролей.
        expected = session.get("yandex_login") or owner
        try:
            normalized_login = store.enforce_oauth_owner_binding(owner, login_name, expected=expected)
        except store.OwnerBindingError as exc:
            if exc.source == "unknown":
                # Без логина принадлежность аккаунта не доказана: не создаём связь.
                log_event("oauth_reject", owner=owner, tool="yandex_provider",
                          outcome=f"{source}:unknown_login")
                return render_template("public/error.html", code=502,
                                       message="Яндекс не вернул логин аккаунта: "
                                               "у OAuth-приложения нет доступа login:info. "
                                               "Согласие уже использовано: начните подключение "
                                               "заново на странице «Интеграции»."), 502
            log_event("oauth_reject", owner=owner, tool="yandex_provider",
                      outcome=f"{source}:owner_mismatch")
            return render_template("public/error.html", code=403,
                                   message="Аккаунт Яндекса не совпадает с владельцем "
                                           "сессии."), 403
        expires = store._expiry(data.get("expires_in"))
        # exchange уже разрешил приложение; повторное чтение реестра — только
        # для моков/совместимости, где metadata-ключ не вернулся.
        oauth_client_id = (data.pop(yandex_provider.RESULT_CLIENT_ID, "")
                           or oauth_apps.get(source)["client_id"])
        if row.get("integration_id"):
            refresh_token = data.get("refresh_token") or ""
            if not refresh_token:
                # Переподключение может не вернуть новый refresh_token — не теряем старый.
                refresh_token = store.oauth_tokens(row["integration_id"]).get("refresh_token") or ""
            store.update_oauth_tokens(row["integration_id"], owner, data["access_token"],
                                      refresh_token, expires,
                                      oauth_client_id=oauth_client_id,
                                      login=normalized_login, expected_login=expected)
        else:
            store.add_oauth_connection(owner, source, normalized_login, data["access_token"],
                                       data.get("refresh_token") or "", expires,
                                       oauth_client_id=oauth_client_id,
                                       expected_login=expected)
        log_event("oauth_connect", owner=owner, tool="yandex_provider", outcome=row["source"])
    except yandex_provider.ProviderOAuthError as exc:
        from providers.yandex.common import redact

        return render_template("public/error.html", code=502,
                               message=f"Не удалось подключить: {redact(str(exc))}"), 502
    except (ValueError, KeyError) as exc:
        from providers.yandex.common import redact

        return render_template("public/error.html", code=400,
                               message=f"Не удалось подключить: {redact(str(exc))}"), 400
    return redirect("/integrations?connected=" + row["source"], code=303)
