"""Вход через Яндекс OAuth (Яндекс ID).

Секреты приложения хранятся зашифрованно в БД; токены и коды не логируются.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from auth.secrets import SecretStore, resolve_key
from storage import db

ROOT = Path(__file__).resolve().parents[1]
AUTHORIZE = "https://oauth.yandex.ru/authorize"
TOKEN = "https://oauth.yandex.ru/token"
INFO = "https://login.yandex.ru/info"
LOGIN_APP_REF = "yandex-login-app"


class YandexAuthError(RuntimeError):
    pass


def _key() -> str:
    try:
        return resolve_key()
    except ValueError as exc:
        raise YandexAuthError("encryption key is not configured") from exc


def app_credentials() -> dict:
    store = SecretStore(LOGIN_APP_REF, _key())
    return {
        "client_id": store.get("client_id") or os.environ.get("MAIS_MCP_YANDEX_CLIENT_ID", ""),
        "client_secret": store.get("client_secret") or os.environ.get("MAIS_MCP_YANDEX_CLIENT_SECRET", ""),
        "redirect_uri": store.get("redirect_uri") or os.environ.get("MAIS_MCP_YANDEX_REDIRECT_URI", ""),
    }


def _utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _cutoff(minutes: int = 15) -> str:
    moment = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def code_hash(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def code_owner(code_digest: str) -> str | None:
    """Владелец уже обменянного кода: защита от повторного callback."""
    row = db.query_one("SELECT owner, created_at FROM oauth_codes WHERE code_hash=?",
                       (code_digest,))
    if row is None:
        return None
    if row["created_at"] < _cutoff():
        db.execute("DELETE FROM oauth_codes WHERE code_hash=?", (code_digest,))
        return None
    return row["owner"]


def remember_code(code_digest: str, owner: str) -> None:
    db.execute("DELETE FROM oauth_codes WHERE created_at < ?", (_cutoff(),))
    db.execute("INSERT OR REPLACE INTO oauth_codes(code_hash, owner, created_at)"
               " VALUES(?,?,?)", (code_digest, owner, _utcnow()))


def log_attempt(event: str, **fields) -> None:
    try:
        path = Path(os.environ.get("MAIS_MCP_OAUTH_LOG") or (ROOT / "runs" / "oauth.log"))
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {"at": _utcnow(), "event": event}
        record.update({k: v for k, v in fields.items() if v})
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def state() -> str:
    return secrets.token_urlsafe(24)


def authorize_url(state_value: str) -> str:
    app = app_credentials()
    if not app["client_id"] or not app["redirect_uri"]:
        raise YandexAuthError("Yandex OAuth app is not configured")
    params = {
        "response_type": "code",
        "client_id": app["client_id"],
        "redirect_uri": app["redirect_uri"],
        "state": state_value,
        "scope": "login:email login:info login:avatar",
        "force_confirm": "yes",
    }
    return AUTHORIZE + "?" + urllib.parse.urlencode(params)


def exchange(code: str) -> str:
    app = app_credentials()
    data = urllib.parse.urlencode({
        "grant_type": "authorization_code",
        "code": code,
        "client_id": app["client_id"],
        "client_secret": app["client_secret"],
        "redirect_uri": app["redirect_uri"],
    }).encode()
    req = urllib.request.Request(TOKEN, data=data, headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        error, description = "", ""
        try:
            payload = json.loads(raw)
            error = str(payload.get("error") or "")
            description = str(payload.get("error_description") or "")
        except ValueError:
            pass
        detail = f": {error}" if error else ""
        if description:
            detail += f" — {description}"
        raise YandexAuthError(f"token HTTP {exc.code}{detail}"[:300]) from exc
    token = payload.get("access_token")
    if not token:
        raise YandexAuthError("no access_token in response")
    return token


def user_info(token: str) -> dict:
    req = urllib.request.Request(INFO + "?format=json", headers={"Authorization": "OAuth " + token})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        raise YandexAuthError(f"info HTTP {exc.code}") from exc


def owner_for(info: dict) -> str:
    """Owner = Яндекс-логин. Каждый пользователь видит только свои данные."""
    from auth.users import normalize_login

    override = os.environ.get("MAIS_MCP_YANDEX_OWNER")
    if override:
        return override
    return normalize_login(info.get("login") or "yandex-user")
