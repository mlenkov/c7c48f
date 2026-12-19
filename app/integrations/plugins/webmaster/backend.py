"""Клиент Yandex Webmaster API v4 (read-only).

Токен передаётся только в заголовке OAuth и никогда не попадает в ответы/логи.
Если токен не передан явно, он лениво берётся из live-контекста
(`providers.yandex.live`) по token_ref подключения.
"""

from __future__ import annotations

import urllib.parse

from mais_mcp import evidence
from providers.yandex.common import ProviderError, request_json

BASE = "https://api.webmaster.yandex.net/v4"
EVIDENCE_SOURCE = "live://yandex-webmaster"

READ_ACTIONS = {
    "webmaster.user.get": "user_get",
    "webmaster.hosts.list": "hosts_list",
    "webmaster.host.info": "host_info",
}


def _invalid(message: str, field: str | None = None) -> ProviderError:
    """Ошибка входных данных до отправки запроса в провайдер."""
    return ProviderError(
        "invalid_input",
        message,
        retryable=False,
        details={"field": field} if field else None,
        request_state="not_sent",
        stage="validation",
    )


def _token(token_ref: str) -> str:
    """Токен из зашифрованного SecretStore (через yandex.live)."""
    from providers.yandex.live import _token as resolve

    return resolve(token_ref)


def _user_id_arg(args: dict, action_id: str) -> int:
    value = args.get("user_id")
    if value is None or value == "" or isinstance(value, bool):
        raise _invalid(f"user_id is required for {action_id}", "user_id")
    if isinstance(value, float) and not value.is_integer():
        raise _invalid(f"user_id must be a positive integer for {action_id}", "user_id")
    try:
        user_id = int(value)
    except (TypeError, ValueError):
        raise _invalid(
            f"user_id must be a positive integer for {action_id}", "user_id"
        ) from None
    if user_id < 1:
        raise _invalid(f"user_id must be a positive integer for {action_id}", "user_id")
    return user_id


def _host_id_arg(args: dict, action_id: str) -> str:
    value = args.get("host_id")
    if not isinstance(value, str) or not value.strip():
        raise _invalid(f"host_id is required for {action_id}", "host_id")
    return value.strip()


class WebmasterBackend:
    """Read-точка Yandex Webmaster API v4.

    Явный ``context`` (``ConnectionContext``) имеет приоритет над contextvars:
    токен читается по ``context.token_ref``. Без context поведение прежнее —
    явный токен конструктора или ``ACTIVE_TOKEN_REF``.
    """

    accepts_context = True

    def __init__(self, *, token: str = ""):
        self._token = token

    def _resolve_token(self, context=None) -> str:
        if context is not None:
            return _token(context.token_ref)
        if self._token:
            return self._token
        from providers.yandex.live import ACTIVE_TOKEN_REF

        return _token(ACTIVE_TOKEN_REF.get())

    def _get(self, path: str, *, params: dict | None = None, context=None) -> dict:
        data = request_json(
            BASE + path,
            token=self._resolve_token(context),
            auth_header="OAuth",
            params=params,
            data=None,
        )
        return data if isinstance(data, dict) else {}

    def _evidence(self, url: str, limitations: list[str] | None = None) -> dict:
        ev = evidence.make(
            source=EVIDENCE_SOURCE,
            locator=url,
            authority="observed-response",
            confidence="high",
            limitations=(limitations or []) + [
                "Ответ Live API Яндекс Вебмастера, не локальные тестовые данные"
            ],
        )
        ev["url"] = url
        return ev

    def user_get(self, args: dict | None = None, context=None) -> dict:
        path = "/user"
        url = BASE + path
        data = self._get(path, context=context)
        return {
            "user": data,
            "evidence": self._evidence(url),
        }

    def hosts_list(self, args: dict | None = None, context=None) -> dict:
        args = dict(args or {})
        user_id = _user_id_arg(args, "webmaster.hosts.list")
        path = f"/user/{user_id}/hosts"
        url = BASE + path
        data = self._get(path, context=context)
        hosts = data.get("hosts")
        items = hosts if isinstance(hosts, list) else []
        return {
            "user_id": user_id,
            "items": items,
            "evidence": self._evidence(url),
        }

    def host_info(self, args: dict | None = None, context=None) -> dict:
        args = dict(args or {})
        user_id = _user_id_arg(args, "webmaster.host.info")
        host_id = _host_id_arg(args, "webmaster.host.info")
        encoded_host = urllib.parse.quote(host_id, safe=":")
        path = f"/user/{user_id}/hosts/{encoded_host}"
        url = BASE + path
        data = self._get(path, context=context)
        return {
            "user_id": user_id,
            "host_id": host_id,
            "host": data,
            "evidence": self._evidence(url),
        }

    def read(self, action_id: str, args: dict | None = None, context=None) -> dict:
        """Read-действие каталога Вебмастера; неизвестное — KeyError."""
        method_name = READ_ACTIONS.get(action_id)
        if method_name is None:
            raise KeyError(action_id)
        method = getattr(self, method_name)
        return method(dict(args or {}), context=context)


BACKEND = WebmasterBackend()
