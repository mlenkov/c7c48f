"""Общий HTTP-транспорт для Яндекс API.

Секреты передаются только в заголовке Authorization и никогда не логируются.
Direct API v5 принимает JSON на `https://api.direct.yandex.com/json/v5/{service}`.
Старый `.ru/v5` и SOAP-эндпоинт не используются.
"""

from __future__ import annotations

import errno
import json
import os
import random
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

import httpx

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
            r"(?i)([?&])((?:api[_-]?key|access_token|refresh_token|client_secret|secret|password|passwd|token|key|user|login))=([^&\s\"']+)"
        ),
        r"\1\2=***",
    ),
    (
        re.compile(
            r"(?i)\b(key|user|login)\s*=\s*['\"]?[^\s,;'\"&]+['\"]?"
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


def _record_provider_error(source: str, code: str) -> None:
    try:
        from mais_mcp.protocol import record_provider_error

        record_provider_error(source, code)
    except Exception:
        # Метрики не должны ломать provider path.
        return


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


# Unified outgoing HTTP policy (T-4.1). Explicit timeouts/limits + retry/backoff.
# Only idempotent/read operations are retried. Non-idempotent submits: no retry.
DEFAULT_CONNECT_TIMEOUT = 5.0
DEFAULT_READ_TIMEOUT = 30.0
DEFAULT_WRITE_TIMEOUT = 30.0
DEFAULT_POOL_TIMEOUT = 5.0
DEFAULT_MAX_CONNECTIONS = 20
DEFAULT_MAX_KEEPALIVE_CONNECTIONS = 10
RETRY_MAX_ATTEMPTS = 3
RETRY_BACKOFF_BASE = 0.5
RETRY_BACKOFF_FACTOR = 2.0
RETRY_BACKOFF_MAX = 8.0
RETRYABLE_STATUS_CODES = {429, 502, 503, 504}

_HTTPX_LIMITS = httpx.Limits(
    max_connections=DEFAULT_MAX_CONNECTIONS,
    max_keepalive_connections=DEFAULT_MAX_KEEPALIVE_CONNECTIONS,
)
_HTTPX_TIMEOUT = httpx.Timeout(
    connect=DEFAULT_CONNECT_TIMEOUT,
    read=DEFAULT_READ_TIMEOUT,
    write=DEFAULT_WRITE_TIMEOUT,
    pool=DEFAULT_POOL_TIMEOUT,
)


def provider_httpx_timeout(
    *,
    connect: float = DEFAULT_CONNECT_TIMEOUT,
    read: float = DEFAULT_READ_TIMEOUT,
    write: float = DEFAULT_WRITE_TIMEOUT,
    pool: float = DEFAULT_POOL_TIMEOUT,
) -> httpx.Timeout:
    return httpx.Timeout(connect=connect, read=read, write=write, pool=pool)


def provider_httpx_limits(
    *,
    max_connections: int = DEFAULT_MAX_CONNECTIONS,
    max_keepalive_connections: int = DEFAULT_MAX_KEEPALIVE_CONNECTIONS,
) -> httpx.Limits:
    return httpx.Limits(
        max_connections=max_connections,
        max_keepalive_connections=max_keepalive_connections,
    )


def _backoff_seconds(attempt: int, *, retry_after: int | None = None) -> float:
    """Delay before next attempt. Retry-After wins when present."""
    if retry_after is not None:
        return max(0.0, float(retry_after))
    delay = min(RETRY_BACKOFF_MAX, RETRY_BACKOFF_BASE * (RETRY_BACKOFF_FACTOR ** max(0, attempt - 1)))
    # Small deterministic-ish jitter to avoid thundering herd without flakiness in tests.
    jitter = random.uniform(0.0, min(0.25, delay / 4)) if delay > 0 else 0.0
    return delay + jitter


def _is_retryable_status(status: int) -> bool:
    return int(status) in RETRYABLE_STATUS_CODES


def _is_retryable_transport(exc: BaseException) -> bool:
    """Connect/DNS transport failures only (no read timeout ambiguity)."""
    if isinstance(exc, httpx.ConnectError):
        return True
    if isinstance(exc, (socket.gaierror,)):
        return True
    if isinstance(exc, urllib.error.URLError):
        reason = getattr(exc, "reason", None)
        if isinstance(reason, (socket.gaierror,)):
            return True
        if isinstance(reason, (ConnectionError, OSError)):
            # DNS/connect-level socket errors: retryable for idempotent reads.
            # Exclude socket.timeout/TimeoutError which may mean request was sent.
            if isinstance(reason, (TimeoutError, socket.timeout)):
                return False
            return True
        text = str(reason or "").lower()
        markers = ("name or service not known", "temporary failure in name resolution",
                   "nodename nor servname provided", "connection refused",
                   "connection reset", "network is unreachable", "no route to host")
        return any(m in text for m in markers)
    return False


def _is_retryable_timeout(exc: BaseException) -> bool:
    # Timeouts are ambiguous (request may have been sent). Never auto-retry.
    return False


def is_retryable_provider_error(exc: ProviderError, *, idempotent: bool) -> tuple[bool, int | None]:
    if not idempotent:
        return False, None
    status = exc.status
    if status is not None and _is_retryable_status(status):
        retry_after = None
        if isinstance(exc.details, dict):
            value = exc.details.get("retry_after")
            if isinstance(value, (int, float)) and value >= 0:
                retry_after = int(value)
        return True, retry_after
    return False, None


def _sleep(seconds: float) -> None:
    if seconds > 0:
        time.sleep(seconds)


def _httpx_client(*, timeout: httpx.Timeout | None = None, limits: httpx.Limits | None = None) -> httpx.Client:
    return httpx.Client(
        timeout=timeout or _HTTPX_TIMEOUT,
        limits=limits or _HTTPX_LIMITS,
        follow_redirects=False,
        trust_env=False,
    )


def httpx_request(
    method: str,
    url: str,
    *,
    params: dict | None = None,
    data: dict | None = None,
    json_body: dict | None = None,
    headers: dict | None = None,
    timeout: httpx.Timeout | float | int | None = None,
    limits: httpx.Limits | None = None,
    idempotent: bool = False,
    max_attempts: int = RETRY_MAX_ATTEMPTS,
    transport_label: str = "provider",
) -> httpx.Response:
    """HTTP request via httpx with unified timeout/limits and retry/backoff.

    Retries ONLY for idempotent/read operations on safe transport failures
    (connect/DNS) and retryable statuses (429/502/503/504). Retry-After is
    respected. Non-idempotent calls are attempted exactly once.
    """
    if timeout is None:
        effective_timeout = _HTTPX_TIMEOUT
    elif isinstance(timeout, (int, float)):
        effective_timeout = provider_httpx_timeout(read=float(timeout), write=float(timeout))
    else:
        effective_timeout = timeout
    effective_limits = limits or _HTTPX_LIMITS
    attempts = max(1, int(max_attempts))
    last_exc: BaseException | None = None
    with _httpx_client(timeout=effective_timeout, limits=effective_limits) as client:
        for attempt in range(1, attempts + 1):
            try:
                resp = client.request(
                    method,
                    url,
                    params=params,
                    content=data,
                    json=json_body,
                    headers=headers,
                )
            except httpx.TimeoutException as exc:
                # Timeout is ambiguous (request may have been sent). No retry.
                raise ProviderError(
                    "provider_unavailable",
                    redact(f"{transport_label} timeout: {exc}"),
                    retryable=True,
                    status=None,
                    request_state="sent",
                    stage="provider",
                ) from exc
            except httpx.RequestError as exc:
                if idempotent and attempt < attempts and _is_retryable_transport(exc):
                    _sleep(_backoff_seconds(attempt))
                    continue
                raise ProviderError(
                    "provider_unavailable",
                    redact(f"{transport_label} network error: {exc}"),
                    retryable=True,
                    status=None,
                    request_state="sent",
                    stage="provider",
                ) from exc

            status = int(resp.status_code)
            if status < 400:
                return resp

            # Error response.
            retry_after = _retry_after_seconds(resp.headers.get("retry-after"))
            body_text = resp.text
            err = map_http_error(status, body_text, resp.headers)
            if idempotent and attempt < attempts and _is_retryable_status(status):
                _sleep(_backoff_seconds(attempt, retry_after=retry_after))
                continue
            raise err

    # Should be unreachable.
    if last_exc is not None:
        raise last_exc
    raise ProviderError("provider_error", f"{transport_label} request failed", retryable=False, request_state="sent", stage="provider")


def httpx_json(
    method: str,
    url: str,
    *,
    params: dict | None = None,
    json_body: dict | None = None,
    data: dict | None = None,
    headers: dict | None = None,
    timeout: httpx.Timeout | float | int | None = None,
    limits: httpx.Limits | None = None,
    idempotent: bool = False,
    max_attempts: int = RETRY_MAX_ATTEMPTS,
    transport_label: str = "provider",
) -> dict | str:
    resp = httpx_request(
        method,
        url,
        params=params,
        json_body=json_body,
        data=data,
        headers=headers,
        timeout=timeout,
        limits=limits,
        idempotent=idempotent,
        max_attempts=max_attempts,
        transport_label=transport_label,
    )
    raw = resp.text
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def urllib_json_request(
    method: str,
    url: str,
    *,
    params: dict | None = None,
    data: bytes | None = None,
    headers: dict | None = None,
    timeout: int | float = DEFAULT_TIMEOUT,
    idempotent: bool = False,
    max_attempts: int = RETRY_MAX_ATTEMPTS,
    transport_label: str = "provider",
) -> tuple[int, dict[str, str], str]:
    """urllib-based request with the same retry/backoff policy as httpx wrapper.

    Kept for compatibility with existing urllib-mocked tests/callers.
    Returns (status, headers, raw_text).
    """
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    req_headers = dict(headers or {})
    attempts = max(1, int(max_attempts))
    last_err: ProviderError | None = None
    for attempt in range(1, attempts + 1):
        if req_headers or data is not None or method.upper() != "GET":
            req = urllib.request.Request(url, data=data, headers=req_headers, method=method.upper())
            call_arg = req
        else:
            # Preserve legacy call signature (plain URL) for simple GETs.
            call_arg = url
        try:
            with urllib.request.urlopen(call_arg, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
                status = getattr(resp, "status", 200)
                raw_headers = getattr(resp, "headers", {}) or {}
                try:
                    response_headers = {str(k).lower(): v for k, v in raw_headers.items()}
                except AttributeError:
                    response_headers = {}
                return status, response_headers, raw
        except StopIteration:
            # Mock side_effect exhausted after a retry decision; keep original error.
            if last_err is not None:
                raise last_err
            raise
        except urllib.error.HTTPError as exc:
            try:
                detail = exc.read().decode("utf-8", errors="replace")
            except Exception:
                detail = str(exc)
            err = map_http_error(exc.code, detail, getattr(exc, "headers", None))
            last_err = err
            retry, retry_after = is_retryable_provider_error(err, idempotent=idempotent)
            if retry and attempt < attempts:
                _sleep(_backoff_seconds(attempt, retry_after=retry_after))
                continue
            raise err from exc
        except urllib.error.URLError as exc:
            err = ProviderError(
                "provider_unavailable",
                redact(f"{transport_label} network error: {exc.reason}"),
                retryable=True,
                status=None,
                request_state="sent",
                stage="provider",
            )
            last_err = err
            if idempotent and attempt < attempts and _is_retryable_transport(exc):
                _sleep(_backoff_seconds(attempt))
                continue
            _record_provider_error("yandex", err.code)
            raise err from exc
        except (TimeoutError, socket.timeout) as exc:
            err = ProviderError(
                "provider_unavailable",
                redact(f"{transport_label} timeout: {exc}"),
                retryable=True,
                status=None,
                request_state="sent",
                stage="provider",
            )
            _record_provider_error("yandex", err.code)
            raise err from exc
    if last_err is not None:
        raise last_err
    raise ProviderError("provider_error", f"{transport_label} request failed", retryable=False, request_state="sent", stage="provider")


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
    err = ProviderError(
        code,
        redact(message),
        retryable=retryable,
        status=status,
        details=details or None,
        request_state="sent",
        stage="provider",
    )
    _record_provider_error("yandex", code)
    try:
        import logging, json as _json
        from mais_mcp.protocol import get_request_id
        logging.getLogger(__name__).warning(_json.dumps({
            "event": "provider.error",
            "source": "providers.yandex.common",
            "code": code,
            "status": status,
            "retryable": retryable,
            "request_id": get_request_id(),
        }, ensure_ascii=False, sort_keys=True))
    except Exception:
        pass
    return err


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
    idempotent: bool | None = None,
    max_attempts: int = RETRY_MAX_ATTEMPTS,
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

    # Idempotent by default only for GET (no body). POST/submit stays no-retry
    # unless caller explicitly marks it idempotent.
    is_idempotent = (data is None) if idempotent is None else bool(idempotent)
    attempts = max(1, int(max_attempts))
    last_err: ProviderError | None = None
    for attempt in range(1, attempts + 1):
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
        except StopIteration:
            if last_err is not None:
                raise last_err
            raise
        except urllib.error.HTTPError as exc:
            try:
                detail = exc.read().decode("utf-8", errors="replace")
            except Exception:
                detail = str(exc)
            err = map_http_error(exc.code, detail, getattr(exc, "headers", None))
            last_err = err
            retry, retry_after = is_retryable_provider_error(err, idempotent=is_idempotent)
            if retry and attempt < attempts:
                _sleep(_backoff_seconds(attempt, retry_after=retry_after))
                continue
            raise err from exc
        except urllib.error.URLError as exc:
            reason = exc.reason
            reason_errno = getattr(reason, "errno", None)
            if isinstance(reason, socket.gaierror):
                # DNS resolution failed before HTTP request was dispatched.
                request_state = "not_sent"
            elif isinstance(reason, ConnectionRefusedError) or reason_errno == errno.ECONNREFUSED:
                # TCP connect refused before HTTP request was dispatched.
                request_state = "not_sent"
            else:
                # Other transport failures are ambiguous; keep legacy classification.
                request_state = "sent"
            err = ProviderError(
                "provider_unavailable",
                redact(f"provider network error: {reason}"),
                retryable=True,
                status=None,
                request_state=request_state,
                stage="provider",
            )
            last_err = err
            if is_idempotent and attempt < attempts and _is_retryable_transport(exc):
                _sleep(_backoff_seconds(attempt))
                continue
            raise err from exc
        except (TimeoutError, socket.timeout) as exc:
            # Timeout is ambiguous (request may have been sent). No retry.
            raise ProviderError(
                "provider_unavailable",
                redact(f"provider timeout: {exc}"),
                retryable=True,
                status=None,
                request_state="unknown",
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

    if last_err is not None:
        raise last_err
    raise ProviderError("provider_error", "provider request failed", retryable=False, request_state="sent", stage="provider")
