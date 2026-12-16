"""Общий HTTP-транспорт для Яндекс API.

Секреты передаются только в заголовке Authorization и никогда не логируются.
Direct API v5 принимает JSON на `https://api.direct.yandex.com/json/v5/{service}`.
Старый `.ru/v5` и SOAP-эндпоинт не используются.
"""

from __future__ import annotations

import json
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request

DIRECT_BASE = "https://api.direct.yandex.com/json/v5/"
DIRECT_SANDBOX_BASE = "https://api-sandbox.direct.yandex.com/json/v5/"
DEFAULT_TIMEOUT = 30

_HTTP_ERROR_CODES = {
    400: ("invalid_input", False),
    401: ("reauth_required", False),
    403: ("forbidden", False),
    404: ("not_found", False),
    409: ("conflict", False),
    422: ("invalid_input", False),
    429: ("quota_exceeded", True),
}

_REDACTIONS = (
    (
        re.compile(
            r'(?i)("(?:[a-z0-9_-]*(?:access_token|refresh_token|api_key|api-key|token|secret|password))"'
            r'\s*:\s*")[^"]*(")'
        ),
        r"\1***\2",
    ),
    (
        re.compile(
            r"(?i)\b([a-z0-9_-]*(?:access_token|refresh_token|api_key|api-key|token|secret|password))"
            r"\s*[:=]\s*['\"]?[^\s,;'\"]+['\"]?"
        ),
        r"\1=***",
    ),
    (
        re.compile(
            r"(?i)\bauthorization\s*[:=]\s*(?:(?:bearer|oauth|api-key|basic)\s+)?[^\s,;\"']+"
        ),
        "Authorization: ***",
    ),
    (
        re.compile(r"(?i)\b(bearer|oauth|api-key)\s+[^\s,;\"']+"),
        r"\1 ***",
    ),
)


class ProviderError(RuntimeError):
    """Типизированная ошибка провайдера с кодом контракта."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        status: int | None = None,
        details: dict | None = None,
        request_state: str | None = None,
        stage: str | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.status = status
        self.details = details or {}
        self.request_state = request_state
        self.stage = stage


class ProviderUnavailable(ProviderError):
    """Сеть или конфигурация провайдера; исторически импортируется адаптерами."""

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = True,
        status: int | None = None,
        details: dict | None = None,
        request_state: str | None = "not_sent",
        stage: str | None = "validation",
    ):
        super().__init__(
            "provider_unavailable",
            message,
            retryable=retryable,
            status=status,
            details=details,
            request_state=request_state,
            stage=stage,
        )


def redact(text: str) -> str:
    """Убирает токены и заголовки авторизации; ограничивает длину 300 символами."""
    cleaned = str(text or "")
    for pattern, replacement in _REDACTIONS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned[:300]


def _body_text(body) -> str:
    if body is None:
        return ""
    if isinstance(body, (dict, list)):
        try:
            return json.dumps(body, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(body)
    return str(body)


def _retry_after_seconds(value) -> int | None:
    """Retry-After в секундах: число или HTTP-дата; None, если не разобрать."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        seconds = int(text)
    except ValueError:
        seconds = None
    if seconds is not None:
        return seconds if seconds >= 0 else None
    try:
        from datetime import datetime, timezone
        from email.utils import parsedate_to_datetime

        when = parsedate_to_datetime(text)
        if when is None:
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0, int((when - datetime.now(timezone.utc)).total_seconds()))
    except (TypeError, ValueError, OverflowError):
        return None


def map_http_error(status: int, body=None, headers=None) -> ProviderError:
    """Маппинг HTTP-статуса провайдера в код публичного контракта."""
    code, retryable = _HTTP_ERROR_CODES.get(
        status, ("provider_error", 500 <= int(status) < 600)
    )
    summary = _body_text(body)
    message = f"provider HTTP {status}"
    if summary:
        message = f"{message}: {summary}"
    details: dict = {}
    if int(status) == 429 and headers:
        try:
            lowered = {str(key).lower(): value for key, value in dict(headers).items()}
            retry_after = _retry_after_seconds(lowered.get("retry-after"))
        except (TypeError, ValueError):
            retry_after = None
        if retry_after is not None:
            details["retry_after"] = retry_after
    return ProviderError(
        code,
        redact(message),
        retryable=retryable,
        status=status,
        details=details or None,
        request_state="sent",
        stage="provider",
    )


def direct_base() -> str:
    """База Direct API v5; переопределяется через MAIS_MCP_DIRECT_BASE (sandbox)."""
    base = os.environ.get("MAIS_MCP_DIRECT_BASE") or DIRECT_BASE
    return base if base.endswith("/") else base + "/"


def request_json(
    url: str,
    *,
    data: dict | None,
    token: str,
    auth_header: str = "Bearer",
    params: dict | None = None,
    client_login: str = "",
    timeout: int = DEFAULT_TIMEOUT,
    with_meta: bool = False,
) -> dict | str | tuple[dict | str, dict]:
    """POST/GET с JSON-телом; возвращает разобранный JSON или сырой текст.

    Reports отвечают TSV, поэтому не-JSON ответ возвращается строкой.
    `with_meta=True` дополнительно отдаёт HTTP-статус и заголовки: Reports
    различает онлайн-ответ (200) и офлайн-очередь (201/202) именно по ним.
    """
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    body = json.dumps(data).encode("utf-8") if data is not None else None
    headers = {"Authorization": f"{auth_header} {token}", "Accept-Language": "ru"}
    if client_login:
        headers["Client-Login"] = client_login
    if body is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            status = getattr(resp, "status", 200)
            raw_headers = getattr(resp, "headers", {}) or {}
            try:
                response_headers = {
                    str(key).lower(): value for key, value in raw_headers.items()
                }
            except AttributeError:
                response_headers = {}
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", errors="replace")
        except Exception:
            detail = str(exc)
        raise map_http_error(exc.code, detail, getattr(exc, "headers", None)) from exc
    except urllib.error.URLError as exc:
        raise ProviderError(
            "provider_unavailable",
            redact(f"provider network error: {exc.reason}"),
            retryable=True,
            status=None,
            request_state="sent",
            stage="provider",
        ) from exc
    except (TimeoutError, socket.timeout) as exc:
        raise ProviderError(
            "provider_unavailable",
            redact(f"provider timeout: {exc}"),
            retryable=True,
            status=None,
            request_state="sent",
            stage="provider",
        ) from exc
    meta = {"status": status, "headers": response_headers}
    if body is None:
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ProviderError(
                "provider_error",
                redact("provider returned invalid JSON: " + raw[:300]),
                retryable=False,
                request_state="sent",
                stage="provider",
            ) from exc
        return (parsed, meta) if with_meta else parsed
    if "<SOAP-ENV:Fault" in raw:
        raise ProviderUnavailable(
            redact("Direct API fault: " + raw[:300]),
            request_state="sent",
            stage="provider",
        )
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        parsed = raw
    return (parsed, meta) if with_meta else parsed
