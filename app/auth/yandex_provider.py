"""OAuth провайдеров Яндекса (Директ, Метрика, Диск, Аудитории).

Приложение выбирается по `source` из реестра `auth/oauth_apps.py`; callback
общий для всех приложений. Секреты не логируются; токены шифруются Fernet
в SecretStore.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from auth import oauth_apps

AUTHORIZE_URL = "https://oauth.yandex.ru/authorize"
TOKEN_URL = "https://oauth.yandex.ru/token"
INFO_URL = "https://login.yandex.ru/info"

# Публичный client_id, которым выдан токен. `exchange` возвращает его в ответе,
# чтобы callback не читал реестр повторно; в SecretStore/БД этот ключ не попадает.
RESULT_CLIENT_ID = "_oauth_client_id"


class ProviderOAuthError(RuntimeError):
    pass


def _app(source: str, client_id: str = "") -> dict:
    """Приложение источника; сохранённый client_id — пока он резолвится.

    Непустой id обязан резолвиться точным совпадением: в приложение самого
    источника, либо (если включено и настроено) в другое настроенное приложение
    реестра. Иначе — `ProviderOAuthError` без обращения к Яндексу.
    """
    app = oauth_apps.get(source)
    if not client_id:
        return app
    if app["origin"] == "disabled":
        raise ProviderOAuthError(
            f"OAuth-приложение источника {source} отключено: переподключите источник."
        )
    if app["configured"] and app["client_id"] == client_id:
        return app
    if app["configured"]:
        for candidate_source in oauth_apps.SOURCES:
            if candidate_source == source:
                continue
            candidate = oauth_apps.get(candidate_source)
            if candidate["configured"] and candidate["client_id"] == client_id:
                return candidate
    raise ProviderOAuthError(
        f"Сохранённое OAuth-приложение источника {source} больше недоступно: "
        "переподключите источник."
    )


def _require_configured(source: str, app: dict) -> dict:
    if not app["configured"]:
        raise ProviderOAuthError(
            f"OAuth для источника {source} не настроен: сохраните client_id и секрет."
        )
    return app


def redirect_uri() -> str:
    return oauth_apps.callback_url()


def configured(source: str) -> bool:
    return oauth_apps.configured(source)


def authorize_url(source: str, state: str, login_hint: str | None = None) -> str:
    app = _require_configured(source, _app(source))
    params = {
        "response_type": "code",
        "client_id": app["client_id"],
        "redirect_uri": redirect_uri(),
        "scope": app["scopes"],
        "state": state,
        "force_confirm": "yes",
    }
    if login_hint:
        params["login_hint"] = login_hint
    return f"{AUTHORIZE_URL}?{urllib.parse.urlencode(params)}"


def code_authorize_url(source: str) -> str:
    """Authorize URL для потока кода: без redirect_uri (API-приложение)."""
    app = _require_configured(source, _app(source))
    params = {
        "response_type": "code",
        "client_id": app["client_id"],
        "scope": app["scopes"],
        "force_confirm": "yes",
    }
    return f"{AUTHORIZE_URL}?{urllib.parse.urlencode(params)}"


def _post(data: dict) -> dict:
    request = urllib.request.Request(
        TOKEN_URL,
        data=urllib.parse.urlencode(data).encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise ProviderOAuthError(f"Яндекс отклонил запрос токена (HTTP {exc.code})") from exc
    except (urllib.error.URLError, ValueError) as exc:
        raise ProviderOAuthError("Не удалось связаться с OAuth Яндекс") from exc


def exchange(code: str, source: str) -> dict:
    app = _require_configured(source, _app(source))
    data = _post({
        "grant_type": "authorization_code",
        "code": code,
        "client_id": app["client_id"],
        "client_secret": app["client_secret"],
        "redirect_uri": redirect_uri(),
    })
    if not data.get("access_token"):
        raise ProviderOAuthError("В ответе Яндекса нет access_token")
    data[RESULT_CLIENT_ID] = app["client_id"]
    return data


def exchange_code(code: str, source: str) -> dict:
    """Обмен кода подтверждения на токен без redirect_uri."""
    app = _require_configured(source, _app(source))
    data = _post({
        "grant_type": "authorization_code",
        "code": code,
        "client_id": app["client_id"],
        "client_secret": app["client_secret"],
    })
    if not data.get("access_token"):
        raise ProviderOAuthError("В ответе Яндекса нет access_token")
    data[RESULT_CLIENT_ID] = app["client_id"]
    return data


def refresh(refresh_token: str, source: str, client_id: str = "") -> dict:
    try:
        if client_id:
            app = _require_configured(source, _app(source, client_id))
        else:
            # Старые подключения не знают своего приложения. Выключенная строка
            # реестра — жёсткая блокировка: legacy-файл её не обходит. Иначе
            # пока файл жив, именно он выдал refresh-токен — пробуем его
            # первым; только если файла уже нет, берём приложение источника.
            source_app = oauth_apps.get(source)
            if source_app["origin"] == "disabled":
                raise ProviderOAuthError(
                    f"OAuth-приложение источника {source} отключено: "
                    "переподключите источник."
                )
            app = oauth_apps.legacy_file_app(source) or source_app
            app = _require_configured(source, app)
    except ValueError as exc:
        # Wordstat/Callibri не входят в OAuth-реестр; старые OAuth-строки
        # переподключаются токеном, а не молчаливым ValueError.
        raise ProviderOAuthError(
            f"Источник {source} не использует OAuth: переподключите его через токен."
        ) from exc
    data = _post({
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": app["client_id"],
        "client_secret": app["client_secret"],
    })
    if not data.get("access_token"):
        raise ProviderOAuthError("Не удалось обновить токен: переподключите источник.")
    data[RESULT_CLIENT_ID] = app["client_id"]
    return data


def login_for(access_token: str) -> str:
    request = urllib.request.Request(
        INFO_URL + "?format=json",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            data = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, ValueError):
        return "unknown"
    if not isinstance(data, dict):
        # Список/строка вместо объекта: не роняем callback через AttributeError.
        raise ProviderOAuthError("Яндекс вернул некорректный ответ /info")
    return data.get("login") or data.get("default_email") or "unknown"
