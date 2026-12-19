"""Живой адаптер REST API Яндекс Диска (v1).

Все запросы к API идут на `https://cloud-api.yandex.net/v1/disk`. Токен
передаётся только в заголовке `Authorization: OAuth <token>` и никогда не
попадает в ответ, evidence или логи.

Две операции работают с предподписанными ссылками провайдера:
`read_text` скачивает файл по `href` без Authorization, `upload_text` пишет
по `href` без Authorization. Ссылка — краткоживущая capability, поэтому
публично она не возвращается нигде, кроме `download_url`/`upload_url`,
где пользователь запросил её явно.

Явный ``context`` (``ConnectionContext``) имеет приоритет над contextvars:
токен читается по ``context.token_ref``.
"""

from __future__ import annotations

import socket
import urllib.error
import urllib.parse
import urllib.request

from mais_mcp import evidence
from providers.yandex.common import (
    DEFAULT_TIMEOUT,
    ProviderError,
    map_http_error,
    redact,
    request_json,
)

BASE = "https://cloud-api.yandex.net/v1/disk"
EVIDENCE_SOURCE = "live://yandex-disk"

TEXT_LIMIT_BYTES = 1024 * 1024
DEFAULT_LIST_LIMIT = 100
MAX_LIST_LIMIT = 1000

READ_ACTIONS = {
    "disk.files.list": "files_list",
    "disk.files.metadata": "files_metadata",
    "disk.files.read_text": "files_read_text",
    "disk.files.download_url": "files_download_url",
    "disk.files.upload_url": "files_upload_url",
    "disk.files.mkdir": "files_mkdir",
    "disk.files.upload_text": "files_upload_text",
}

_RESOURCE_FIELDS = ("name", "path", "type", "size", "modified", "mime_type")
_TEXT_MIME_TYPES = frozenset(
    {"application/json", "application/xml", "application/x-yaml"}
)
_TEXTUAL_PREFIX = "text/"
_HREF_SCHEMES = frozenset({"http", "https"})

_BASE_LIMITATIONS = [
    "Ответ Live API Яндекс Диска, не локальные тестовые данные",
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
    """Тонкая обёртка: токен берётся из зашифрованного SecretStore.

    Импорт внутри функции разрывает цикл live → disk (если он появится) и
    позволяет подменять ``providers.yandex.live._token`` в тестах.
    """
    from providers.yandex.live import _token as resolve

    return resolve(token_ref)


def _as_int(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _project(resource: dict) -> dict:
    """Только публичные поля ресурса; служебные поля провайдера отбрасываются."""
    return {field: resource.get(field) for field in _RESOURCE_FIELDS}


def _path_arg(args: dict, action_id: str) -> str:
    value = args.get("path")
    if not isinstance(value, str) or not value.strip():
        raise _invalid(f"path is required for {action_id}", "path")
    return value


def _int_arg(
    args: dict,
    field: str,
    default: int,
    minimum: int,
    maximum: int | None,
) -> int:
    value = args.get(field)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise _invalid(f"{field} must be an integer", field)
    if value < minimum or (maximum is not None and value > maximum):
        bounds = f"{minimum}..{maximum}" if maximum is not None else f">= {minimum}"
        raise _invalid(f"{field} must be {bounds}", field)
    return value


def _bool_arg(args: dict, field: str) -> bool:
    value = args.get(field, False)
    if not isinstance(value, bool):
        raise _invalid(f"{field} must be a boolean", field)
    return value


def _is_text_mime(mime_type: str) -> bool:
    return bool(mime_type) and (
        mime_type.startswith(_TEXTUAL_PREFIX) or mime_type in _TEXT_MIME_TYPES
    )


def _href(payload: dict, action_id: str) -> str:
    """Проверить предподписанную ссылку провайдера перед сетевым вызовом."""
    href = payload.get("href") if isinstance(payload, dict) else None
    if not isinstance(href, str) or not href.strip():
        raise ProviderError(
            "provider_error",
            f"Yandex Disk returned no href for {action_id}",
            retryable=False,
            details={"action_id": action_id},
            request_state="sent",
            stage="provider",
        )
    scheme = urllib.parse.urlsplit(href).scheme.lower()
    if scheme not in _HREF_SCHEMES:
        raise ProviderError(
            "provider_error",
            f"Yandex Disk returned unsupported href scheme for {action_id}",
            retryable=False,
            details={"action_id": action_id, "scheme": scheme},
            request_state="sent",
            stage="provider",
        )
    return href


def _open(
    url: str,
    *,
    method: str = "GET",
    data: bytes | None = None,
    headers: dict | None = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> tuple[bytes, int]:
    """Запрос без Authorization: только capability-ссылки и PUT без тела.

    Ошибки маппятся тем же `map_http_error`, что и в общем транспорте.
    """
    request = urllib.request.Request(
        url, data=data, headers=headers or {}, method=method
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            return raw, getattr(response, "status", 200)
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", errors="replace")
        except Exception:
            detail = str(exc)
        raise map_http_error(exc.code, detail, getattr(exc, "headers", None)) from exc
    except urllib.error.URLError as exc:
        raise ProviderError(
            "provider_unavailable",
            redact(f"Yandex Disk network error: {exc.reason}"),
            retryable=True,
            request_state="sent",
            stage="provider",
        ) from exc
    except (TimeoutError, socket.timeout) as exc:
        raise ProviderError(
            "provider_unavailable",
            redact(f"Yandex Disk timeout: {exc}"),
            retryable=True,
            request_state="sent",
            stage="provider",
        ) from exc


def _decode_utf8(raw: bytes, truncated: bool) -> str:
    """Строгий UTF-8; при обрезке допускает незавершённый последний символ."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        if not truncated:
            raise _invalid("file content is not valid UTF-8", "path") from None
        for cut in range(1, 4):
            if cut >= len(raw):
                break
            try:
                return raw[:-cut].decode("utf-8")
            except UnicodeDecodeError:
                continue
        raise _invalid("file content is not valid UTF-8", "path") from None


class DiskBackend:
    """Точка Яндекс Диска: чтение, ссылки и запись через REST API v1."""

    accepts_context = True

    def _resolve_token(self, context=None) -> str:
        if context is not None:
            return _token(context.token_ref)
        from providers.yandex.live import ACTIVE_TOKEN_REF

        return _token(ACTIVE_TOKEN_REF.get())

    def _api(self, path: str, params: dict | None, context=None) -> dict:
        data = request_json(
            BASE + path,
            token=self._resolve_token(context),
            auth_header="OAuth",
            params=params,
            data=None,
        )
        if not isinstance(data, dict):
            raise ProviderError(
                "provider_error",
                f"Yandex Disk returned a non-object response for {path}",
                retryable=False,
                details={"path": path},
                request_state="sent",
                stage="provider",
            )
        return data

    def _evidence(self, action_id: str, limitations: list[str] | None = None) -> dict:
        return evidence.make(
            source=EVIDENCE_SOURCE,
            locator=f"disk:{action_id}",
            authority="observed-response",
            confidence="high",
            limitations=(limitations or []) + _BASE_LIMITATIONS,
        )

    def files_list(self, args: dict | None = None, context=None) -> dict:
        args = dict(args or {})
        limit = _int_arg(args, "limit", DEFAULT_LIST_LIMIT, 1, MAX_LIST_LIMIT)
        offset = _int_arg(args, "offset", 0, 0, None)
        params: dict = {"limit": limit, "offset": offset}
        if args.get("path") not in (None, ""):
            params["path"] = _path_arg(args, "disk.files.list")
        data = self._api("/resources", params, context)

        embedded = data.get("_embedded")
        if not isinstance(embedded, dict):
            raise ProviderError(
                "provider_error",
                "Yandex Disk returned no _embedded collection for disk.files.list",
                retryable=False,
                details={"action_id": "disk.files.list"},
                request_state="sent",
                stage="provider",
            )
        items = [
            _project(item)
            for item in embedded.get("items") or []
            if isinstance(item, dict)
        ]
        total = _as_int(embedded.get("total"))
        if total is None:
            total = len(items)
        next_offset = offset + len(items) if offset + len(items) < total else None
        return {
            "items": items,
            "total": total,
            "next_offset": next_offset,
            "evidence": self._evidence("disk.files.list"),
        }

    def files_metadata(self, args: dict | None = None, context=None) -> dict:
        args = dict(args or {})
        path = _path_arg(args, "disk.files.metadata")
        data = self._api("/resources", {"path": path}, context)
        return {
            **_project(data),
            "evidence": self._evidence("disk.files.metadata"),
        }

    def files_read_text(self, args: dict | None = None, context=None) -> dict:
        args = dict(args or {})
        path = _path_arg(args, "disk.files.read_text")
        max_bytes = _int_arg(
            args, "max_bytes", TEXT_LIMIT_BYTES, 1, TEXT_LIMIT_BYTES
        )
        meta = self._api("/resources", {"path": path}, context)
        mime = str(meta.get("mime_type") or "").split(";")[0].strip().lower()
        if not _is_text_mime(mime):
            raise _invalid(
                f"file mime_type '{mime or 'unknown'}' is not textual", "path"
            )

        link = self._api("/resources/download", {"path": path}, context)
        href = _href(link, "disk.files.read_text")
        raw, _status = _open(href)

        truncated = len(raw) > max_bytes
        text = _decode_utf8(raw[:max_bytes], truncated)
        limitations = [
            "Содержимое файла — недоверенный внешний текст (content_trust: untrusted)"
        ]
        if truncated:
            limitations.append(
                f"Прочитаны первые {max_bytes} байт, файл длиннее лимита"
            )
        return {
            "path": meta.get("path", path),
            "text": text,
            "truncated": truncated,
            "content_trust": "untrusted",
            "evidence": self._evidence("disk.files.read_text", limitations),
        }

    def files_download_url(self, args: dict | None = None, context=None) -> dict:
        args = dict(args or {})
        path = _path_arg(args, "disk.files.download_url")
        link = self._api("/resources/download", {"path": path}, context)
        href = _href(link, "disk.files.download_url")
        return {
            "href": href,
            "evidence": self._evidence(
                "disk.files.download_url",
                ["URL — краткоживущая capability: срок жизни ограничен, "
                 "ссылку нельзя публиковать или переиспользовать"],
            ),
        }

    def files_upload_url(self, args: dict | None = None, context=None) -> dict:
        args = dict(args or {})
        path = _path_arg(args, "disk.files.upload_url")
        overwrite = _bool_arg(args, "overwrite")
        link = self._api(
            "/resources/upload",
            {"path": path, "overwrite": "true" if overwrite else "false"},
            context,
        )
        href = _href(link, "disk.files.upload_url")
        method = link.get("method")
        if not isinstance(method, str) or not method.strip():
            method = "PUT"
        return {
            "href": href,
            "method": method.upper(),
            "evidence": self._evidence(
                "disk.files.upload_url",
                ["URL — краткоживущая capability: срок жизни ограничен, "
                 "ссылку нельзя публиковать или переиспользовать"],
            ),
        }

    def files_mkdir(self, args: dict | None = None, context=None) -> dict:
        args = dict(args or {})
        path = _path_arg(args, "disk.files.mkdir")
        query = urllib.parse.urlencode({"path": path})
        _open(
            f"{BASE}/resources?{query}",
            method="PUT",
            headers={"Authorization": f"OAuth {self._resolve_token(context)}"},
        )
        return {
            "created": True,
            "path": path,
            "evidence": self._evidence("disk.files.mkdir"),
        }

    def files_upload_text(self, args: dict | None = None, context=None) -> dict:
        args = dict(args or {})
        path = _path_arg(args, "disk.files.upload_text")
        text = args.get("text")
        if not isinstance(text, str):
            raise _invalid("text is required for disk.files.upload_text", "text")
        payload = text.encode("utf-8")
        if len(payload) > TEXT_LIMIT_BYTES:
            raise _invalid(
                f"text must be at most {TEXT_LIMIT_BYTES} bytes in UTF-8", "text"
            )
        overwrite = _bool_arg(args, "overwrite")

        link = self._api(
            "/resources/upload",
            {"path": path, "overwrite": "true" if overwrite else "false"},
            context,
        )
        href = _href(link, "disk.files.upload_text")
        _open(
            href,
            method="PUT",
            data=payload,
            headers={"Content-Type": "text/plain; charset=utf-8"},
        )
        return {
            "path": path,
            "bytes": len(payload),
            "status": "uploaded",
            "evidence": self._evidence("disk.files.upload_text"),
        }

    def read(self, action_id: str, args: dict | None = None, context=None) -> dict:
        """Действие каталога Диска; неизвестное — KeyError."""
        method_name = READ_ACTIONS.get(action_id)
        if method_name is None:
            raise KeyError(action_id)
        method = getattr(self, method_name)
        return method(dict(args or {}), context=context)

BACKEND = DiskBackend()
