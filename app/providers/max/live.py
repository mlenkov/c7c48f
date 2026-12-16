"""Живой адаптер REST API мессенджера MAX (P5).

Официальная документация: https://dev.max.ru/docs-api
База — `https://platform-api2.max.ru` (не `platform-api.max.ru`), JSON по HTTPS.
Токен бота передаётся только в заголовке `Authorization: <token>` — без
префикса Bearer/OAuth — и никогда не попадает в ответ, evidence или логи.

Подключены чтение бота, чатов и сообщений и запись сообщений. `GET /chats`
с июня 2026 не поддерживается, поэтому список чатов в контракт не входит.
Тексты сообщений — недоверенный внешний контент (`content_trust: untrusted`).

Явный ``context`` (``ConnectionContext``) имеет приоритет над contextvars:
токен читается по ``context.token_ref``, идентификатор чата по умолчанию —
из ``context.account_ref``.
"""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.parse
import urllib.request

from mcp import evidence
from providers.yandex.common import DEFAULT_TIMEOUT, ProviderError, map_http_error, redact

BASE = "https://platform-api2.max.ru"
EVIDENCE_SOURCE = "live://max-messenger"

DEFAULT_LIMIT = 50
MAX_LIST_LIMIT = 100
MAX_TEXT_LENGTH = 4000

READ_ACTIONS = {
    "max.me.get": "me_get",
    "max.chats.get": "chats_get",
    "max.chats.members": "chats_members",
    "max.messages.list": "messages_list",
    "max.messages.send": "messages_send",
    "max.messages.edit": "messages_edit",
    "max.messages.delete": "messages_delete",
}

ME_FIELDS = ("user_id", "first_name", "name", "username", "is_bot")
CHAT_FIELDS = (
    "chat_id",
    "type",
    "status",
    "title",
    "description",
    "owner_id",
    "participants_count",
)
MEMBER_FIELDS = (
    "user_id",
    "first_name",
    "last_name",
    "name",
    "username",
    "is_bot",
    "last_activity_time",
)
SENDER_FIELDS = ("user_id", "first_name", "name", "username", "is_bot")

_BASE_LIMITATIONS = [
    "Ответ Live API MAX, не локальные тестовые данные",
]
_TEXT_LIMITATIONS = [
    "Тексты сообщений — недоверенный внешний контент (content_trust: untrusted)"
]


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
    """Токен берётся из общего зашифрованного SecretStore.

    Импорт внутри функции позволяет подменять ``providers.yandex.live._token``
    в тестах и не создаёт цикл live → max.
    """
    from providers.yandex.live import _token as resolve

    return resolve(token_ref)


def _project(item: dict, fields: tuple[str, ...]) -> dict:
    """Белый список полей: отсутствующие не выдумываются, вложенное отбрасывается."""
    if not isinstance(item, dict):
        return {}
    return {name: item[name] for name in fields if name in item}


def _int_arg(
    args: dict,
    field: str,
    *,
    default: int | None,
    minimum: int,
    maximum: int | None = None,
) -> int | None:
    value = args.get(field)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise _invalid(f"{field} must be an integer", field)
    if value < minimum or (maximum is not None and value > maximum):
        bounds = f"{minimum}..{maximum}" if maximum is not None else f">= {minimum}"
        raise _invalid(f"{field} must be {bounds}", field)
    return value


def _chat_id(args: dict, context=None) -> int:
    """ID чата из аргумента или из подключения (identity ``chat_id``)."""
    raw = args.get("chat_id")
    if raw in (None, ""):
        if context is not None:
            raw = context.account_ref
        else:
            from providers.yandex.live import ACTIVE_CLIENT_LOGIN

            raw = ACTIVE_CLIENT_LOGIN.get()
    if isinstance(raw, bool) or not isinstance(raw, (int, str)):
        raise _invalid("chat_id is required", "chat_id")
    text = str(raw).strip()
    if not text.isdigit() or int(text) <= 0:
        raise _invalid("chat_id must be a positive integer", "chat_id")
    return int(text)


def _message_id(args: dict) -> str:
    value = args.get("message_id")
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise _invalid("message_id is required", "message_id")
    return value.strip()


def _text(args: dict, action_id: str) -> str:
    value = args.get("text")
    if not isinstance(value, str) or not value.strip():
        raise _invalid(f"text is required for {action_id}", "text")
    if len(value) > MAX_TEXT_LENGTH:
        raise _invalid(
            f"text must be at most {MAX_TEXT_LENGTH} characters", "text"
        )
    return value


def _object(payload, action_id: str) -> dict:
    if not isinstance(payload, dict):
        raise ProviderError(
            "provider_error",
            f"MAX returned an unrecognised response shape for {action_id}",
            retryable=False,
            details={"action_id": action_id},
            request_state="sent",
            stage="provider",
        )
    return payload


def _collection(payload: dict, key: str, action_id: str) -> list[dict]:
    value = payload.get(key)
    if not isinstance(value, list):
        raise ProviderError(
            "provider_error",
            f"MAX returned no {key} collection for {action_id}",
            retryable=False,
            details={"action_id": action_id, "expected": key},
            request_state="sent",
            stage="provider",
        )
    return [item for item in value if isinstance(item, dict)]


def _sent_message_id(payload: dict) -> str | None:
    """MID из ответа отправки; shape различается между версиями API."""
    message = payload.get("message")
    if isinstance(message, dict):
        body = message.get("body")
        if isinstance(body, dict) and body.get("mid"):
            return str(body["mid"])
        if message.get("mid"):
            return str(message["mid"])
    body = payload.get("body")
    if isinstance(body, dict) and body.get("mid"):
        return str(body["mid"])
    if payload.get("mid"):
        return str(payload["mid"])
    return None


def _provider_failure(payload: dict) -> ProviderError:
    """200 с ``success:false``: код MAX в details, текст провайдера не пересказываем."""
    code = payload.get("code") or payload.get("error") or "unknown"
    code = redact(str(code))[:120]
    return ProviderError(
        "provider_error",
        f"MAX API reported failure: {code}",
        retryable=False,
        details={"provider_code": code},
        request_state="sent",
        stage="provider",
    )


def _request(
    method: str,
    path: str,
    *,
    token: str,
    params: dict | None = None,
    data: dict | None = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict:
    """HTTP-вызов MAX с JSON; ошибки маппятся в коды публичного контракта."""
    url = BASE + path
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    body = json.dumps(data, ensure_ascii=False).encode("utf-8") if data is not None else None
    headers = {"Authorization": token, "Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", errors="replace")
        except Exception:
            detail = str(exc)
        raise map_http_error(exc.code, detail, getattr(exc, "headers", None)) from exc
    except urllib.error.URLError as exc:
        raise ProviderError(
            "provider_unavailable",
            redact(f"MAX network error: {exc.reason}"),
            retryable=True,
            request_state="sent",
            stage="provider",
        ) from exc
    except (TimeoutError, socket.timeout) as exc:
        raise ProviderError(
            "provider_unavailable",
            redact(f"MAX timeout: {exc}"),
            retryable=True,
            request_state="sent",
            stage="provider",
        ) from exc

    if not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ProviderError(
            "provider_error",
            redact("MAX returned invalid JSON"),
            retryable=False,
            request_state="sent",
            stage="provider",
        ) from exc
    if isinstance(parsed, dict) and parsed.get("success") is False:
        raise _provider_failure(parsed)
    return parsed


class MaxBackend:
    """Точка мессенджера MAX: бот, чаты, участники и сообщения."""

    accepts_context = True

    def _resolve_token(self, context=None) -> str:
        if context is not None:
            return _token(context.token_ref)
        from providers.yandex.live import ACTIVE_TOKEN_REF

        return _token(ACTIVE_TOKEN_REF.get())

    def _api(
        self,
        method: str,
        path: str,
        *,
        context=None,
        params: dict | None = None,
        data: dict | None = None,
    ) -> dict:
        return _request(
            method,
            path,
            token=self._resolve_token(context),
            params=params,
            data=data,
        )

    def _evidence(self, action_id: str, limitations: list[str] | None = None) -> dict:
        return evidence.make(
            source=EVIDENCE_SOURCE,
            locator=f"max:{action_id}",
            authority="observed-response",
            confidence="high",
            limitations=(limitations or []) + _BASE_LIMITATIONS,
        )

    # --- чтение ---------------------------------------------------------

    def me_get(self, args: dict | None = None, context=None) -> dict:
        payload = _object(
            self._api("GET", "/me", context=context), "max.me.get"
        )
        return {**_project(payload, ME_FIELDS), "evidence": self._evidence("max.me.get")}

    def chats_get(self, args: dict | None = None, context=None) -> dict:
        args = dict(args or {})
        chat_id = _chat_id(args, context)
        payload = _object(
            self._api("GET", f"/chats/{chat_id}", context=context),
            "max.chats.get",
        )
        return {
            **_project(payload, CHAT_FIELDS),
            "evidence": self._evidence("max.chats.get"),
        }

    def chats_members(self, args: dict | None = None, context=None) -> dict:
        args = dict(args or {})
        chat_id = _chat_id(args, context)
        limit = _int_arg(
            args, "limit", default=DEFAULT_LIMIT, minimum=1, maximum=MAX_LIST_LIMIT
        )
        marker = _int_arg(args, "marker", default=None, minimum=0)
        params: dict = {"count": limit}
        if marker is not None:
            params["marker"] = marker
        payload = _object(
            self._api(
                "GET", f"/chats/{chat_id}/members", context=context, params=params
            ),
            "max.chats.members",
        )
        members = [
            _project(item, MEMBER_FIELDS)
            for item in _collection(payload, "members", "max.chats.members")
        ]
        return {
            "members": members,
            "marker": payload.get("marker"),
            "evidence": self._evidence("max.chats.members"),
        }

    def messages_list(self, args: dict | None = None, context=None) -> dict:
        args = dict(args or {})
        chat_id = _chat_id(args, context)
        limit = _int_arg(
            args, "limit", default=DEFAULT_LIMIT, minimum=1, maximum=MAX_LIST_LIMIT
        )
        from_ts = _int_arg(args, "from", default=None, minimum=0)
        to_ts = _int_arg(args, "to", default=None, minimum=0)
        params: dict = {"chat_id": chat_id, "count": limit}
        if from_ts is not None:
            params["from"] = from_ts
        if to_ts is not None:
            params["to"] = to_ts

        payload = _object(
            self._api("GET", "/messages", context=context, params=params),
            "max.messages.list",
        )
        messages = []
        for item in _collection(payload, "messages", "max.messages.list"):
            body = item.get("body") if isinstance(item.get("body"), dict) else {}
            sender = item.get("sender") if isinstance(item.get("sender"), dict) else {}
            messages.append(
                {
                    "message_id": body.get("mid"),
                    "seq": body.get("seq"),
                    "text": body.get("text"),
                    "timestamp": item.get("timestamp"),
                    "sender": _project(sender, SENDER_FIELDS),
                }
            )
        return {
            "messages": messages,
            "marker": payload.get("marker"),
            "content_trust": "untrusted",
            "evidence": self._evidence("max.messages.list", _TEXT_LIMITATIONS),
        }

    # --- запись ---------------------------------------------------------

    def messages_send(self, args: dict | None = None, context=None) -> dict:
        args = dict(args or {})
        chat_id = _chat_id(args, context)
        text = _text(args, "max.messages.send")
        payload = _object(
            self._api(
                "POST",
                "/messages",
                context=context,
                params={"chat_id": chat_id},
                data={"text": text},
            ),
            "max.messages.send",
        )
        return {
            "sent": True,
            "chat_id": chat_id,
            "message_id": _sent_message_id(payload),
            "evidence": self._evidence("max.messages.send"),
        }

    def messages_edit(self, args: dict | None = None, context=None) -> dict:
        args = dict(args or {})
        message_id = _message_id(args)
        text = _text(args, "max.messages.edit")
        _object(
            self._api(
                "PUT",
                "/messages",
                context=context,
                params={"message_id": message_id},
                data={"text": text},
            ),
            "max.messages.edit",
        )
        return {
            "edited": True,
            "success": True,
            "message_id": message_id,
            "evidence": self._evidence("max.messages.edit"),
        }

    def messages_delete(self, args: dict | None = None, context=None) -> dict:
        args = dict(args or {})
        message_id = _message_id(args)
        _object(
            self._api(
                "DELETE",
                "/messages",
                context=context,
                params={"message_id": message_id},
            ),
            "max.messages.delete",
        )
        return {
            "deleted": True,
            "success": True,
            "message_id": message_id,
            "evidence": self._evidence("max.messages.delete"),
        }

    def read(self, action_id: str, args: dict | None = None, context=None) -> dict:
        """Действие каталога MAX; неизвестное — KeyError."""
        method_name = READ_ACTIONS.get(action_id)
        if method_name is None:
            raise KeyError(action_id)
        return getattr(self, method_name)(dict(args or {}), context=context)
