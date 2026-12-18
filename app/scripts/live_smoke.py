#!/usr/bin/env python3
"""Ручной live-smoke по источникам: самый дешёвый read, без печати секретов.

Вызов идёт тем же маршрутом, что и `execute_action(mode=read)`:
`providers.registry.backend_for(source).read(action_id, arguments)`. Smoke не
подменяет маршрут «своим» вызовом адаптера, иначе он проверял бы не тот путь,
которым ходит публичный фасад.

Ограничение: у smoke нет владельца и подключения, поэтому он читает токен
Direct/Метрики по умолчанию из зашифрованного хранилища, а Callibri без
connection-контекста (`user_email`, `site_id`) всегда даёт `blocked`.
Полная проверка подключения — через `list_integrations` → `execute_action`.
"""

from __future__ import annotations

import argparse
import json
import queue
import re
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mais_mcp import evidence  # noqa: E402
from reports.live_readiness import status  # noqa: E402

SOURCES = ("direct", "metrica", "wordstat", "callibri")
DEFAULT_TIMEOUT = 20.0

# source -> (action_id, arguments). Аргументы — валидный input действия
# по схеме каталога; для Direct это одна строка (самый дешёвый read).
SPECS = {
    "direct": ("direct.campaigns.list", {"FieldNames": ["Id", "Name"], "Page": {"Limit": 1}}),
    "metrica": ("metrica.counters.list", {}),
    "wordstat": ("wordstat.regions.tree.get", {}),
    "callibri": ("callibri.sites.list", {}),
}
CREDENTIAL_LABELS = {
    "direct": "oauth",
    "metrica": "oauth",
    "wordstat": "cloud-api-key",
    "callibri": "user-token",
}

_CONFIG_MARKERS = (
    "not configured",
    "is required",
    "are required",
    "must provide",
    "encryption key",
)

_REDACTIONS = (
    (
        re.compile(
            r'(?i)("([a-z0-9_-]*(?:access_token|refresh_token|api_key|api-key|token|secret|password))"'
            r'\s*:\s*")[^"]*(")'
        ),
        r"\1***\3",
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
            r"(?i)\b([a-z0-9_-]*(?:access_token|refresh_token|api_key|api-key|token|secret|password))"
            r"\s*['\"][^'\"]+['\"]"
        ),
        r"\1 ***",
    ),
    (
        re.compile(
            r"(?i)authorization\s*[:=]\s*(?:(?:bearer|oauth|api-key)\s+)?[^\s,;\"']+"
        ),
        "Authorization: ***",
    ),
    (re.compile(r"(?i)\b(bearer|oauth|api-key)\s+[^\s,;\"']+"), r"\1 ***"),
)


_SUCCESS_AUTHORITIES = {"observed-response", "live"}


def _redact(text: str) -> str:
    """Убирает токены и заголовки авторизации из текста ошибки."""
    cleaned = str(text or "")
    for pattern, replacement in _REDACTIONS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned[:300]


def _describe_error(value) -> str:
    if isinstance(value, dict):
        code = value.get("error_code") or value.get("code")
        text = value.get("error_string") or value.get("message")
        if not text:
            text = json.dumps(value, ensure_ascii=False)
        return f"{code}: {text}" if code else str(text)
    if isinstance(value, list):
        return "; ".join(_describe_error(item) for item in value)
    return str(value)


def _payload_error(payload) -> str:
    """Direct v5 отдаёт ошибки HTTP 200 в теле: error/errors не равны успеху."""
    if not isinstance(payload, dict):
        return ""
    for key in ("error", "errors"):
        value = payload.get(key)
        if value:
            return _describe_error(value)
    return ""


def _success_evidence(payload):
    """Успех — только ответ с evidence.authority observed-response/live и без error."""
    if not isinstance(payload, dict) or _payload_error(payload):
        return None
    envelope = payload.get("evidence")
    if isinstance(envelope, dict) and envelope.get("authority") in _SUCCESS_AUTHORITIES:
        return envelope
    return None


def _is_config_block(message: str) -> bool:
    lowered = (message or "").lower()
    return any(marker in lowered for marker in _CONFIG_MARKERS)


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _call(source: str):
    """Read через реестр — тот же маршрут, что у `execute_action(mode=read)`."""
    from providers.registry import backend_for

    action_id, arguments = SPECS[source]
    return backend_for(source).read(action_id, dict(arguments))


def _run_with_timeout(fn, timeout_s: float):
    box: queue.Queue = queue.Queue(maxsize=1)

    def worker() -> None:
        try:
            box.put(("ok", fn()))
        except BaseException as exc:  # noqa: BLE001 - пробрасываем как есть
            box.put(("error", exc))

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    thread.join(timeout_s)
    if thread.is_alive():
        raise TimeoutError(f"probe exceeded {timeout_s:g}s")
    kind, value = box.get_nowait()
    if kind == "error":
        raise value
    return value


def _local_evidence(source: str, locator: str, authority: str, limitations: list[str]) -> dict:
    return evidence.make(
        source=f"live://{source}",
        locator=locator,
        authority=authority,
        confidence="high" if authority == "observed-response" else "low",
        limitations=limitations + ["Live-smoke печатает только состояние, не тела ответов"],
    )


def probe(source: str, timeout_s: float = DEFAULT_TIMEOUT) -> dict:
    """Один источник: success -> live, нет конфигурации -> blocked, сбой -> degraded."""
    action_id = SPECS[source][0]
    started = time.monotonic()
    payload = None
    error = None
    try:
        payload = _run_with_timeout(lambda: _call(source), timeout_s)
    except Exception as exc:  # noqa: BLE001 - любая ошибка должна стать состоянием
        error = _redact(str(exc)) or exc.__class__.__name__
    latency_ms = int(round((time.monotonic() - started) * 1000))

    if payload is None and error is None:
        error = "provider returned no payload"
    success_evidence = _success_evidence(payload) if error is None else None
    if payload is not None and error is None and success_evidence is None:
        payload_error = _payload_error(payload)
        if payload_error:
            error = _redact(payload_error) or "provider error"
        else:
            error = "provider response has no observed-response evidence"

    if error is None and success_evidence is not None:
        row = status(
            source,
            credential=CREDENTIAL_LABELS[source],
            last_ok=_now_iso(),
            last_error=None,
            blocker="",
        )
        row_evidence = success_evidence
    elif _is_config_block(error or ""):
        row = status(
            source,
            credential="",
            last_ok=None,
            last_error=None,
            blocker=error,
        )
        row_evidence = _local_evidence(source, action_id, "observed-error", [error or ""])
    else:
        row = status(
            source,
            credential=CREDENTIAL_LABELS[source],
            last_ok=None,
            last_error=_now_iso(),
            blocker=error,
        )
        row_evidence = _local_evidence(source, action_id, "observed-error", [error or ""])

    return {
        "source": source,
        "state": row["state"],
        "latency_ms": latency_ms,
        "error": error,
        "evidence": row_evidence,
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Live-smoke четырёх источников MAIS MCP")
    parser.add_argument(
        "--source",
        action="append",
        choices=SOURCES,
        dest="sources",
        help="источник; можно повторить (по умолчанию все четыре)",
    )
    parser.add_argument("--json", action="store_true", help="печатать JSON-массив результатов")
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help=f"секунд на источник (по умолчанию {DEFAULT_TIMEOUT:g})",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    sources = list(dict.fromkeys(args.sources or SOURCES))
    results = [probe(source, args.timeout) for source in sources]
    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        for result in results:
            suffix = f" — {result['error']}" if result["error"] else ""
            print(f"{result['source']}: {result['state']} ({result['latency_ms']} ms){suffix}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
