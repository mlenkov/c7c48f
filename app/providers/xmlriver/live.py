"""Живой адаптер XMLRiver Wordstat New.

GET https://xmlriver.com/wordstat/new/json?user=<id>&key=<key>&query=<phrase>
Ключи хранятся зашифрованно, в ответы и логи не попадают.
Безопасная частота: <=5 rps (справка подтверждает только threads.wordstat=10).
"""

from __future__ import annotations

import contextvars
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from auth.secrets import SecretStore
from mais_mcp import evidence
from providers.yandex.common import ProviderUnavailable, map_http_error

ACTIVE_USER = contextvars.ContextVar("xmlriver_user", default="")
ACTIVE_KEY = contextvars.ContextVar("xmlriver_key", default="")
BASE = "https://xmlriver.com"
MIN_INTERVAL = 0.2
_last_call = [0.0]


def _credentials() -> tuple[str, str]:
    user = ACTIVE_USER.get()
    key = ACTIVE_KEY.get()
    if not user or not key:
        raise ProviderUnavailable("XMLRiver user/key are not configured in encrypted storage")
    return user, key


def _throttle() -> None:
    now = time.monotonic()
    wait = MIN_INTERVAL - (now - _last_call[0])
    if wait > 0:
        time.sleep(wait)
    _last_call[0] = time.monotonic()


def _get(path: str, params: dict) -> dict:
    user, key = _credentials()
    query = urllib.parse.urlencode({"user": user, "key": key, **params})
    _throttle()
    try:
        with urllib.request.urlopen(f"{BASE}{path}?{query}", timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", errors="replace")
        except Exception:
            detail = str(exc)
        raise map_http_error(exc.code, detail, getattr(exc, "headers", None)) from exc
    except urllib.error.URLError as exc:
        raise ProviderUnavailable(
            f"XMLRiver network error: {exc.reason}",
            request_state="sent",
            stage="provider",
        ) from exc
    except json.JSONDecodeError as exc:
        raise ProviderUnavailable(
            "XMLRiver returned invalid JSON",
            request_state="sent",
            stage="provider",
        ) from exc


def set_credentials_from_env() -> tuple[contextvars.Token, contextvars.Token]:
    """Загружает user/key из зашифрованного .secrets/xmlriver.enc."""
    env_key = os.environ.get("MAIS_MCP_TOKEN_ENCRYPTION_KEY", "")
    key_file = Path(__file__).resolve().parents[2] / ".secrets" / "encryption.key"
    if not env_key and key_file.is_file():
        env_key = key_file.read_text(encoding="utf-8").strip()
    if not env_key:
        raise ProviderUnavailable("Token encryption key is not configured")
    store = SecretStore(Path(__file__).resolve().parents[2] / ".secrets" / "xmlriver.enc", env_key)
    return (
        ACTIVE_USER.set(store.get("user") or ""),
        ACTIVE_KEY.set(store.get("api_key") or ""),
    )


def _ev(locator: str, source: str, limitations: list[str] | None = None) -> dict:
    return evidence.make(
        source=source, locator=locator, authority="observed-response", confidence="medium",
        limitations=(limitations or []) + [
            "Данные получены через XMLRiver, а не напрямую от Яндекса",
            "Внешние поисковые фразы — недоверенный контент",
        ],
    )


class LiveBackend:
    def engine_ok(self) -> bool:
        info = _get("/api/get_info/", {})
        return bool(info.get("engine", {}).get("wordstat")) and int(info.get("threads", {}).get("wordstat", 0)) > 0

    def top_requests(self, arguments: dict) -> dict:
        if not self.engine_ok():
            raise ProviderUnavailable("XMLRiver wordstat engine is disabled")
        params = {
            "query": arguments["phrase"],
            "pagetype": "words",
        }
        if arguments.get("region"):
            params["regions"] = str(arguments["region"])
        if arguments.get("device"):
            params["device"] = arguments["device"]
        payload = _get("/wordstat/new/json", params)
        raw_rows = payload.get("data", {}).get("words", payload.get("words", []))
        rows = [
            {"phrase": r.get("phrase") or r.get("word"), "frequency": r.get("TotalValue") or r.get("count")}
            for r in raw_rows[: arguments.get("limit", 100)]
        ]
        return {
            "rows": rows,
            "partial": len(raw_rows) > arguments.get("limit", 100),
            "evidence": _ev("xmlriver.wordstat.words", "live://xmlriver"),
            "content_trust": "untrusted",
        }

    def dynamics(self, arguments: dict) -> dict:
        if not self.engine_ok():
            raise ProviderUnavailable("XMLRiver wordstat engine is disabled")
        params = {
            "query": arguments["phrase"],
            "pagetype": "history",
            "period": arguments.get("period", "month"),
            "start": arguments["start"],
            "end": arguments["end"],
        }
        if arguments.get("region"):
            params["regions"] = str(arguments["region"])
        payload = _get("/wordstat/new/json", params)
        raw_rows = payload.get("data", {}).get("history", payload.get("history", []))
        rows = [
            {"period": r.get("date") or r.get("period"), "value": r.get("TotalValue") or r.get("value")}
            for r in raw_rows
        ]
        total = next((r.get("TotalValue") for r in raw_rows if r.get("TotalValue")), None)
        return {
            "rows": rows,
            "total": total,
            "partial": False,
            "evidence": _ev("xmlriver.wordstat.history", "live://xmlriver"),
        }


BACKEND = LiveBackend()
