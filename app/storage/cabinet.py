"""Личный кабинет MAIS MCP: данные интеграций, токенов, проектов и настроек.

Только SQLite. Секреты провайдеров — в SecretStore (Fernet), в БД только token_ref.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from auth import api_tokens as api_token_store
from auth.secrets import SecretStore
from integrations import registry
from storage import db

ROOT = Path(__file__).resolve().parents[1]

SOURCES = {
    d.code: {
        "label": d.label,
        "category": d.category,
        "letter": d.letter,
        "cols": d.cols,
    }
    for d in registry.available()
}
SOURCE_ORDER = [d.code for d in registry.available()]


def oauth_available(source: str) -> bool:
    """Есть ли у источника OAuth-приложение в реестре."""
    from auth import oauth_apps

    return source in SOURCES and source in oauth_apps.SOURCES


def now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _key() -> str:
    from auth.secrets import resolve_key

    return resolve_key()


def _store_secret(ref: str, values: dict) -> None:
    store = SecretStore(ref, _key())
    for k, v in values.items():
        if v:
            store.put(k, v)


# --------------------------------------------------------------------------- integrations

# Колонки списка: без ``context_md`` (20–50 КБ на строку) и без полей
# account_meta, которые список не рендерит. Полный текст читает
# ``connection_context`` — точечно, для карточки/редактирования.
CONNECTION_LIST_COLUMNS = (
    "c.connection_id, c.source, c.label, c.account_ref, c.site_id, c.token_ref,"
    " c.full_access, c.auth_type, c.expires_at, c.oauth_client_id,"
    " m.goals, m.shared_account_id, m.validation_state, m.validation_message,"
    " m.checked_at"
)

CONNECTION_CARD_COLUMNS = (
    "c.connection_id, c.source, c.owner, c.label, c.account_ref, c.site_id,"
    " c.full_access, c.auth_type, c.expires_at, c.oauth_client_id,"
    " m.context_md, m.goals, m.shared_account_id, m.validation_state,"
    " m.validation_message, m.checked_at"
)


def _connection_dict(row) -> dict:
    """Публичное представление подключения: производные поля и JSON goals."""
    d = dict(row)
    d["source_label"] = SOURCES.get(d["source"], {}).get("label", d["source"])
    d["category"] = SOURCES.get(d["source"], {}).get("category", "")
    d["letter"] = SOURCES.get(d["source"], {}).get("letter", "?")
    d["auth_type"] = d.get("auth_type") or "manual"
    try:
        d["goals"] = json.loads(d.get("goals") or "[]")
    except ValueError:
        d["goals"] = []
    return d


def connections(owner: str) -> list[dict]:
    """Список подключений владельца без тел контекста."""
    rows = db.query(
        "SELECT " + CONNECTION_LIST_COLUMNS + " FROM connections c"
        " LEFT JOIN account_meta m ON m.connection_id=c.connection_id"
        " WHERE c.owner=? ORDER BY c.label",
        (owner,),
    )
    return [_connection_dict(r) for r in rows]


def connection_context(owner: str, connection_id: str) -> dict:
    """Полная карточка подключения, включая ``context_md``.

    Для форм редактирования и карточек. Списки читают проекцию без тела;
    этот вызов — точечное исключение вместе с явным ``include_context``.
    """
    row = db.query_one(
        "SELECT " + CONNECTION_CARD_COLUMNS + " FROM connections c"
        " LEFT JOIN account_meta m ON m.connection_id=c.connection_id"
        " WHERE c.connection_id=?",
        (connection_id,),
    )
    if row is None or row["owner"] != owner:
        raise ValueError("connection not found")
    return _connection_dict(row)


def connections_by_source(owner: str) -> dict[str, list[dict]]:
    grouped = {code: [] for code in SOURCE_ORDER}
    for row in connections(owner):
        grouped.setdefault(row["source"], []).append(row)
    return grouped


# Metadata-role manifest fields that map to account_meta columns (not secrets,
# not identity). The key must match a real account_meta column name.
ACCOUNT_META_FIELD_KEYS = frozenset({"shared_account_id"})


def add_connection(owner: str, source: str, label: str, fields: dict) -> str:
    """Создать подключение, разложив поля по правилам манифеста.

    Состав полей, их роль и имена секретов задаёт ``IntegrationDescriptor.auth``
    (``integrations/manifests/<code>.json``). Здесь нет веток по источнику:
    поле с ``secret``/``secret_copy`` попадает в SecretStore под ``store_as``
    или своим ``key``, поле ``identity`` — в ``account_ref``, metadata-поле из
    ``ACCOUNT_META_FIELD_KEYS`` — в одноимённую колонку ``account_meta``.
    ``site_id`` остаётся колонкой и заполняется только у flow
    ``verify_then_select``.
    """
    if source not in SOURCES:
        raise ValueError("unknown source")
    auth = registry.get(source).auth
    label = (label or "").strip()[:80] or SOURCES[source]["label"]
    connection_id = str(uuid.uuid4())
    token_ref = ""
    account_ref = ""
    site_id = None
    secret: dict[str, str] = {}
    account_meta_fields: dict[str, str] = {key: "" for key in ACCOUNT_META_FIELD_KEYS}
    for spec in auth.fields:
        value = str(fields.get(spec.key) or "")
        limit = spec.max_length or 120
        if spec.key == auth.identity:
            account_ref = value.strip()[:limit]
        if spec.secret or spec.secret_copy:
            secret[spec.store_as or spec.key] = value
        elif spec.role == "metadata" and spec.key in ACCOUNT_META_FIELD_KEYS:
            account_meta_fields[spec.key] = value.strip()[:limit]
    if auth.connect_flow == "verify_then_select":
        raw_site = str(fields.get("site_id") or "").strip()
        site_id = int(raw_site) if raw_site.isdigit() else None
    if any(secret.values()):
        token_ref = f"cab-{uuid.uuid4().hex[:10]}"
        _store_secret(token_ref, secret)
    db.execute(
        "INSERT INTO connections(connection_id,source,owner,label,account_ref,site_id,token_ref,full_access)"
        " VALUES(?,?,?,?,?,?,?,0)",
        (connection_id, source, owner, label, account_ref, site_id, token_ref),
    )
    db.execute(
        "INSERT OR REPLACE INTO account_meta(connection_id,context_md,goals,shared_account_id,"
        "validation_state,validation_message,checked_at) VALUES(?,?,?,?,?,?,?)",
        (connection_id, "", "[]", account_meta_fields.get("shared_account_id", ""),
         "unchecked", "Доступ ещё не подтверждён проверкой.", None),
    )
    return connection_id


def update_connection(owner: str, connection_id: str, changes: dict) -> None:
    row = db.query_one("SELECT * FROM connections WHERE connection_id=?", (connection_id,))
    if row is None or row["owner"] != owner:
        raise ValueError("connection not found")
    label = (changes.get("name") or row["label"]).strip()[:80]
    db.execute("UPDATE connections SET label=? WHERE connection_id=?", (label, connection_id))
    goals = changes.get("goals")
    db.execute(
        "INSERT OR REPLACE INTO account_meta(connection_id,context_md,goals,shared_account_id,"
        "validation_state,validation_message,checked_at) VALUES(?,?,?,?,?,?,?)",
        (
            connection_id,
            (changes.get("context_md") or "")[:20000],
            json.dumps(goals or [], ensure_ascii=False),
            (changes.get("shared_account_id") or "").strip()[:40],
            changes.get("validation_state") or "unchecked",
            changes.get("validation_message") or "Доступ ещё не подтверждён проверкой.",
            changes.get("checked_at"),
        ),
    )


def delete_connection(owner: str, connection_id: str) -> None:
    row = db.query_one("SELECT owner, token_ref FROM connections WHERE connection_id=?",
                       (connection_id,))
    if row is None or row["owner"] != owner:
        raise ValueError("connection not found")
    db.execute("DELETE FROM connections WHERE connection_id=?", (connection_id,))
    db.execute("DELETE FROM account_meta WHERE connection_id=?", (connection_id,))
    if row["token_ref"]:
        SecretStore(row["token_ref"]).delete()


def verify_connection(owner: str, connection_id: str) -> dict:
    """Проверить доступ у провайдера и сохранить состояние проверки.

    Никогда не помечаем подключение `verified` при ошибке/исключении:
    `reauth_required` — токен отклонён (401/403), `failed` — остальные сбои.
    """
    row = db.query_one("SELECT * FROM connections WHERE connection_id=?", (connection_id,))
    if row is None or row["owner"] != owner:
        raise ValueError("connection not found")
    row = dict(row)

    checked_at = now()
    tokens: dict = {}
    try:
        tokens, row = _refresh_if_needed(row)
        state, message = _probe_provider(row, tokens)
    except _ProviderFailure as exc:
        state, message = exc.state, exc.message
    except Exception as exc:  # noqa: BLE001 — наружу только безопасное сообщение
        if not tokens:
            try:
                tokens = _secret_values(row)
            except Exception:  # noqa: BLE001
                tokens = {}
        state, message = "failed", _safe_error(exc, tokens)
    _save_validation(connection_id, state, message, checked_at)
    return {"state": state, "message": message, "checked_at": checked_at}


def connection_health(owner: str, connection_id: str) -> dict:
    """Сохранённое состояние проверки подключения."""
    row = db.query_one(
        "SELECT c.*, m.validation_state, m.validation_message, m.checked_at"
        " FROM connections c"
        " LEFT JOIN account_meta m ON m.connection_id=c.connection_id"
        " WHERE c.connection_id=?",
        (connection_id,),
    )
    if row is None or row["owner"] != owner:
        raise ValueError("connection not found")
    data = dict(row)
    message = data["validation_message"] or "Доступ ещё не подтверждён проверкой."
    try:
        tokens = _secret_values(data)
    except Exception:  # noqa: BLE001 — без секретов показываем сообщение как есть
        tokens = {}
    return {
        "state": data["validation_state"] or "unchecked",
        "message": _redact_message(message, tokens),
        "checked_at": data["checked_at"],
    }


class _ProviderFailure(Exception):
    def __init__(self, state: str, message: str):
        super().__init__(message)
        self.state = state
        self.message = message


_REAUTH_CODES = {"reauth_required", "forbidden", "unauthorized"}


def _parse_expiry(value) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


_SECRET_KEYS = ("access_token", "refresh_token", "token")


def _redact_message(text: str, tokens: dict | None = None) -> str:
    """Убрать и шаблонные секреты, и известные значения токенов.

    Паттернов `redact` недостаточно: исключение может содержать «голое»
    значение токена без `token=` или `Bearer`.
    """
    from providers.yandex.common import redact

    cleaned = redact(text)
    for name in _SECRET_KEYS:
        value = (tokens or {}).get(name)
        if isinstance(value, str) and len(value) >= 4:
            cleaned = cleaned.replace(value, "***")
    return cleaned


def _safe_error(exc: Exception, tokens: dict | None = None) -> str:
    return _redact_message(f"Проверка не удалась: {exc}", tokens) or "Проверка не удалась."


def _secret_values(row: dict) -> dict:
    if not row.get("token_ref"):
        return {}
    store = SecretStore(row["token_ref"], _key())
    values = {}
    for name in ("access_token", "token", "refresh_token", "expires_at", "login",
                 "user_email"):
        try:
            values[name] = store.get(name)
        except ValueError:
            values[name] = None
    return values


def _refresh_if_needed(row: dict) -> tuple[dict, dict]:
    """Обновить истёкший OAuth-токен перед проверкой.

    Возвращает (tokens, row); при невозможности обновления —
    `_ProviderFailure("reauth_required", ...)` без деталей секрета.
    """
    tokens = _secret_values(row)
    if (row.get("auth_type") or "manual") != "oauth":
        return tokens, row
    expires = _parse_expiry(row.get("expires_at") or tokens.get("expires_at"))
    if expires is None or expires > datetime.now(timezone.utc) + timedelta(minutes=5):
        return tokens, row
    try:
        refresh_connection_token(row["connection_id"])
    except Exception as exc:  # noqa: BLE001
        from auth import yandex_provider

        if isinstance(exc, yandex_provider.ProviderOAuthError):
            message = _redact_message(str(exc), tokens) or "Переподключите источник."
            if "переподключ" not in message.lower():
                message = f"Не удалось обновить токен: {message}. Переподключите источник."
        else:
            message = "Не удалось обновить токен: переподключите источник."
        raise _ProviderFailure("reauth_required", message) from exc
    refreshed = db.query_one(
        "SELECT * FROM connections WHERE connection_id=?", (row["connection_id"],))
    if refreshed is None:
        raise _ProviderFailure("reauth_required", "Подключение источника больше не найдено.")
    row = dict(refreshed)
    return _secret_values(row), row


def _probe_provider(row: dict, tokens: dict) -> tuple[str, str]:
    """Реальный вызов провайдера; возвращает (state, message)."""
    from providers.yandex.common import ProviderError

    source = row["source"]
    oauth = (row.get("auth_type") or "manual") == "oauth"
    token = (tokens.get("access_token") or tokens.get("token") or "").strip()
    try:
        if source == "direct":
            if not token:
                raise _missing_credentials(oauth, "Яндекс Директ")
            from providers.yandex.direct import DirectBackend

            DirectBackend(token=token, client_login=row.get("account_ref") or "").get(
                "campaigns", {"FieldNames": ["Id"], "Page": {"Limit": 1}}
            )
            return "verified", "Доступ подтверждён: Direct API ответил на campaigns.get."
        if source == "metrica":
            if not token:
                raise _missing_credentials(oauth, "Яндекс Метрика")
            from providers.yandex.metrica import MetricaBackend

            MetricaBackend(token=token).counters_list({})
            return "verified", "Доступ подтверждён: Metrica API вернул счётчики."
        if source == "wordstat":
            from providers.yandex.wordstat import WordstatBackend

            WordstatBackend().regions_tree({})
            return "verified", "Доступ подтверждён: Wordstat API вернул дерево регионов."
        if source == "callibri":
            if not token:
                raise _missing_credentials(oauth, "Callibri")
            from providers.callibri.live import fetch_sites

            fetch_sites(row.get("account_ref") or tokens.get("user_email") or "", token)
            return "verified", "Доступ подтверждён: Callibri /get_sites ответил."
        raise _ProviderFailure("failed", "Проверка для этого источника не поддерживается.")
    except _ProviderFailure:
        raise
    except ProviderError as exc:
        state = "reauth_required" if (
            exc.code in _REAUTH_CODES or exc.status in (401, 403)
        ) else "failed"
        prefix = ("Требуется переподключение" if state == "reauth_required"
                  else "Проверка не удалась")
        message = _redact_message(f"{prefix}: {exc.message}", tokens) or f"{prefix}."
        raise _ProviderFailure(state, message) from exc


def _missing_credentials(oauth: bool, label: str) -> _ProviderFailure:
    if oauth:
        return _ProviderFailure(
            "reauth_required",
            f"Нет действующего OAuth-токена {label}: переподключите источник.",
        )
    return _ProviderFailure(
        "failed",
        f"Нужны учётные данные {label}: добавьте токен провайдера.",
    )


def _save_validation(connection_id: str, state: str, message: str, checked_at: str) -> None:
    db.execute(
        "INSERT OR REPLACE INTO account_meta(connection_id,context_md,goals,shared_account_id,"
        "validation_state,validation_message,checked_at)"
        " VALUES(?,COALESCE((SELECT context_md FROM account_meta WHERE connection_id=?),''),"
        " COALESCE((SELECT goals FROM account_meta WHERE connection_id=?),'[]'),"
        " COALESCE((SELECT shared_account_id FROM account_meta WHERE connection_id=?),''),?,?,?)",
        (connection_id, connection_id, connection_id, connection_id, state, message, checked_at),
    )


# --------------------------------------------------------------------------- provider OAuth


class OwnerBindingError(ValueError):
    """OAuth login does not belong to the session owner."""

    def __init__(self, source: str):
        super().__init__("oauth owner binding mismatch")
        self.source = source


def enforce_oauth_owner_binding(owner: str, login: str, *, expected: str | None = None) -> str:
    """Validate and normalize Yandex login before storing OAuth connection."""
    from auth.users import normalize_login

    raw = str(login or "").strip()
    if not raw or raw.lower() == "unknown":
        raise OwnerBindingError("unknown")
    try:
        normalized = normalize_login(raw)
    except ValueError as exc:
        raise OwnerBindingError("invalid") from exc
    expected_login = str(expected or owner or "").strip()
    try:
        if normalize_login(expected_login) != normalized:
            raise OwnerBindingError("mismatch")
    except ValueError as exc:
        raise OwnerBindingError("invalid") from exc
    return normalized


def create_oauth_state(owner: str, source: str, integration_id: str | None) -> str:
    state = secrets.token_urlsafe(32)
    db.execute(
        "INSERT INTO oauth_states(state,owner,source,integration_id,created_at) VALUES(?,?,?,?,?)",
        (state, owner, source, integration_id or "", now()),
    )
    return state


def pop_oauth_state(state: str, owner: str) -> dict | None:
    row = db.query_one("SELECT * FROM oauth_states WHERE state=? AND owner=?", (state, owner))
    if row is None:
        return None
    db.execute("DELETE FROM oauth_states WHERE state=?", (state,))
    return dict(row)


def add_oauth_connection(owner: str, source: str, login: str, access_token: str,
                         refresh_token: str, expires_at: str,
                         oauth_client_id: str = "", *, expected_login: str | None = None) -> str:
    from auth import oauth_apps

    if source not in oauth_apps.SOURCES:
        raise ValueError("OAuth поддерживается только для источников из реестра")
    login = enforce_oauth_owner_binding(owner, login, expected=expected_login)
    label = f"{SOURCES.get(source, {}).get('label', source)} ({login})"[:80]
    token_ref = f"oauth-{uuid.uuid4().hex[:10]}"
    _store_secret(token_ref, {"access_token": access_token, "refresh_token": refresh_token,
                              "expires_at": expires_at, "login": login})
    connection_id = str(uuid.uuid4())
    db.execute(
        "INSERT INTO connections(connection_id,source,owner,label,account_ref,site_id,token_ref,"
        "full_access,auth_type,expires_at,oauth_client_id)"
        " VALUES(?,?,?,?,?,?,?,0,'oauth',?,?)",
        (connection_id, source, owner, label, login, None, token_ref, expires_at,
         oauth_client_id),
    )
    db.execute(
        "INSERT OR REPLACE INTO account_meta(connection_id,context_md,goals,shared_account_id,"
        "validation_state,validation_message,checked_at) VALUES(?,?,?,?,?,?,?)",
        (connection_id, "", "[]", "", "verified", "Доступ подтверждён OAuth.", now()),
    )
    return connection_id


def update_oauth_tokens(connection_id: str, owner: str, access_token: str,
                        refresh_token: str, expires_at: str,
                        oauth_client_id: str = "", *, login: str | None = None,
                        expected_login: str | None = None) -> None:
    row = db.query_one("SELECT * FROM connections WHERE connection_id=? AND owner=?", (connection_id, owner))
    if row is None:
        raise ValueError("connection not found")
    if login is not None:
        bound_login = enforce_oauth_owner_binding(owner, login, expected=expected_login)
    else:
        # Refresh path: keep existing stored login; legacy rows may not have a proven login.
        bound_login = str(row["account_ref"] or "").strip()
    token_ref = row["token_ref"] or f"oauth-{uuid.uuid4().hex[:10]}"
    _store_secret(token_ref, {"access_token": access_token, "refresh_token": refresh_token,
                              "expires_at": expires_at, "login": bound_login})
    client_id = oauth_client_id or row["oauth_client_id"] or ""
    db.execute("UPDATE connections SET token_ref=?, auth_type='oauth', expires_at=?,"
               " oauth_client_id=?, account_ref=? WHERE connection_id=?",
               (token_ref, expires_at, client_id, bound_login, connection_id))


def oauth_tokens(connection_id: str) -> dict:
    row = db.query_one("SELECT token_ref FROM connections WHERE connection_id=?", (connection_id,))
    if row is None or not row["token_ref"]:
        return {}
    store = SecretStore(row["token_ref"], _key())
    return {k: store.get(k) for k in ("access_token", "refresh_token", "expires_at", "login")}


def refresh_connection_token(connection_id: str) -> str:
    from auth import yandex_provider

    row = db.query_one(
        "SELECT owner, source, oauth_client_id FROM connections WHERE connection_id=?",
        (connection_id,),
    )
    if row is None:
        raise ValueError("connection not found")
    tokens = oauth_tokens(connection_id)
    refresh_token = tokens.get("refresh_token")
    if not refresh_token:
        raise ValueError("У подключения нет refresh_token")
    oauth_client_id = row["oauth_client_id"] or ""
    data = yandex_provider.refresh(refresh_token, row["source"], client_id=oauth_client_id)
    # Ленивая привязка: пустой id у старого подключения заменяется приложением,
    # которым токен реально обновлён (legacy-файл или приложение источника).
    used_client_id = data.pop(yandex_provider.RESULT_CLIENT_ID, "") or oauth_client_id
    expires = _expiry(data.get("expires_in"))
    update_oauth_tokens(connection_id, row["owner"], data["access_token"],
                        data.get("refresh_token") or refresh_token, expires,
                        oauth_client_id=used_client_id)
    return data["access_token"]


def _expiry(seconds) -> str:
    try:
        seconds = int(seconds)
    except (TypeError, ValueError):
        seconds = 31536000
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).replace(
        microsecond=0).isoformat().replace("+00:00", "Z")


# --------------------------------------------------------------------------- Callibri (two-step)

def create_callibri_pending(owner: str, email: str, token: str, label: str,
                            sites: list[dict]) -> str:
    token_ref = f"callibri-{uuid.uuid4().hex[:10]}"
    _store_secret(token_ref, {"access_token": token, "user_email": email})
    db.execute(
        "INSERT OR REPLACE INTO pending_callibri(token_ref,owner,email,label,sites,created_at)"
        " VALUES(?,?,?,?,?,?)",
        (token_ref, owner, email, label[:80],
         json.dumps(sites, ensure_ascii=False), now()),
    )
    return token_ref


def callibri_pending(owner: str, token_ref: str) -> dict | None:
    row = db.query_one(
        "SELECT * FROM pending_callibri WHERE token_ref=? AND owner=?", (token_ref, owner))
    if row is None:
        return None
    data = dict(row)
    try:
        data["sites"] = json.loads(data.get("sites") or "[]")
    except ValueError:
        data["sites"] = []
    return data


def connect_callibri_pending(owner: str, token_ref: str, site_id: int) -> str:
    pending = callibri_pending(owner, token_ref)
    if pending is None:
        raise ValueError("Проверка доступа не найдена — начните подключение заново")
    site = next((s for s in pending["sites"] if int(s.get("site_id", 0)) == int(site_id)), None)
    if site is None:
        raise ValueError("site_id отсутствует в проверенном списке проектов")
    connection_id = str(uuid.uuid4())
    label = f"{pending['label']} — {site.get('sitename') or site_id}"[:80]
    db.execute(
        "INSERT INTO connections(connection_id,source,owner,label,account_ref,site_id,token_ref,"
        "full_access,auth_type) VALUES(?,?,?,?,?,?,?,0,'manual')",
        (connection_id, "callibri", owner, label, pending["email"], int(site_id), token_ref),
    )
    db.execute(
        "INSERT OR REPLACE INTO account_meta(connection_id,context_md,goals,shared_account_id,"
        "validation_state,validation_message,checked_at) VALUES(?,?,?,?,?,?,?)",
        (connection_id, "", "[]", "", "verified",
         "Доступ подтверждён: проект найден через /get_sites.", now()),
    )
    db.execute("DELETE FROM pending_callibri WHERE token_ref=?", (token_ref,))
    return connection_id


# --------------------------------------------------------------------------- tokens

def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def tokens(owner: str) -> list[dict]:
    rows = db.query(
        "SELECT * FROM agent_tokens WHERE owner=? AND revoked_at IS NULL ORDER BY created_at DESC",
        (owner,),
    )
    out = []
    for r in rows:
        d = dict(r)
        d["scope"] = (d.get("scope") or api_token_store.TOKEN_SCOPE_READ_WRITE).strip().lower()
        d["expires_label"] = "Бессрочный" if not d.get("expires_at") else d["expires_at"][:10]
        out.append(d)
    return out


def _day_bounds_msk(stamp: str) -> tuple[str, str]:
    """Границы текущих суток MSK как ISO 8601 UTC: `[start, end)`.

    `substr(at,1,10)=?` не индексируется и режет по UTC-дате, а окна лимитов
    считаются по MSK. Диапазон sargable и совпадает с `billing.limits`.
    """
    from billing.limits import WINDOW_DAILY, window_start

    moment = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    start = window_start(WINDOW_DAILY, moment)
    end = start + timedelta(days=1)

    def iso(value: datetime) -> str:
        return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace(
            "+00:00", "Z"
        )

    return iso(start), iso(end)


def token_stats(owner: str, token_id: str) -> dict:
    day_start, day_end = _day_bounds_msk(now())
    return {
        "today": db.query_one(
            "SELECT COUNT(*) n FROM audit_events"
            " WHERE owner=? AND tool IS NOT NULL AND at>=? AND at<?",
            (owner, day_start, day_end),
        )["n"],
        "total": db.query_one(
            "SELECT COUNT(*) n FROM audit_events WHERE owner=? AND tool IS NOT NULL", (owner,)
        )["n"],
    }


def create_token(owner: str, name: str, days: int | None = None, scope: str | None = None) -> dict:
    name = (name or "").strip()[:80]
    if not name:
        raise ValueError("Укажите название токена")
    scope = api_token_store.normalize_scope(scope)
    ttl_days = api_token_store.DEFAULT_TOKEN_TTL_DAYS if days is None or days == "" else int(days)
    if ttl_days <= 0 or ttl_days > 3650:
        raise ValueError("Срок действия токена должен быть от 1 до 3650 дней")
    full = "mais-mcp-" + secrets.token_urlsafe(32)
    token_id = str(uuid.uuid4())
    created = now()
    expires = (datetime.now(timezone.utc) + timedelta(days=ttl_days)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    prefix = full[:18] + "…"
    token_hash = _digest(full)

    def _insert_agent(con) -> None:
        con.execute(
            "INSERT INTO agent_tokens(token_id,owner,name,prefix,token_hash,created_at,expires_at,scope)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (token_id, owner, name, prefix, token_hash, created, expires, scope),
        )

    # Проверка cap и обе вставки — одна транзакция (TOCTOU закрыт).
    api_token_store.insert_token(
        owner, token_hash, name, created, extra_insert=_insert_agent
    )
    return {"token_id": token_id, "name": name, "token": full, "prefix": prefix,
            "created_at": created, "expires_at": expires, "scope": scope}


def revoke_token(owner: str, token_id: str) -> None:
    row = db.query_one("SELECT * FROM agent_tokens WHERE token_id=?", (token_id,))
    if row is None or row["owner"] != owner:
        raise ValueError("token not found")
    db.execute("UPDATE agent_tokens SET revoked_at=? WHERE token_id=?", (now(), token_id))
    db.execute("DELETE FROM api_tokens WHERE token_hash=?", (row["token_hash"],))


# --------------------------------------------------------------------------- projects

# Список проектов не читает ``context_md`` (до 50 КБ): полный текст нужен
# только карточке и форме редактирования — ``project()``.
PROJECT_LIST_COLUMNS = (
    "project_id, owner, name, description, account_ids, created_at, updated_at"
)


def _project_dict(row) -> dict:
    d = dict(row)
    try:
        d["account_ids"] = json.loads(d.get("account_ids") or "[]")
    except ValueError:
        d["account_ids"] = []
    return d


def projects(owner: str) -> list[dict]:
    """Список проектов владельца без тел контекста."""
    rows = db.query(
        "SELECT " + PROJECT_LIST_COLUMNS + " FROM projects WHERE owner=?"
        " ORDER BY created_at DESC",
        (owner,),
    )
    return [_project_dict(r) for r in rows]


def project(owner: str, project_id: str) -> dict:
    """Полная карточка проекта, включая ``context_md``."""
    row = db.query_one("SELECT * FROM projects WHERE project_id=?", (project_id,))
    if row is None or row["owner"] != owner:
        raise ValueError("project not found")
    return _project_dict(row)


def create_project(owner: str, name: str, description: str, context_md: str,
                   account_ids: list[str]) -> str:
    name = (name or "").strip()[:120]
    if not name:
        raise ValueError("Укажите название проекта")
    project_id = str(uuid.uuid4())
    db.execute(
        "INSERT INTO projects(project_id,owner,name,description,context_md,account_ids,created_at,updated_at)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (project_id, owner, name, (description or "")[:300], (context_md or "")[:50000],
         json.dumps(account_ids or [], ensure_ascii=False), now(), now()),
    )
    return project_id


def update_project(owner: str, project_id: str, changes: dict) -> None:
    row = db.query_one("SELECT * FROM projects WHERE project_id=?", (project_id,))
    if row is None or row["owner"] != owner:
        raise ValueError("project not found")
    db.execute(
        "UPDATE projects SET name=?,description=?,context_md=?,account_ids=?,updated_at=? WHERE project_id=?",
        (
            (changes.get("name") or row["name"])[:120],
            (changes.get("description") if changes.get("description") is not None else row["description"])[:300],
            (changes.get("context_md") if changes.get("context_md") is not None else row["context_md"])[:50000],
            json.dumps(changes.get("account_ids") or [], ensure_ascii=False),
            now(), project_id,
        ),
    )


def delete_project(owner: str, project_id: str) -> None:
    row = db.query_one("SELECT owner FROM projects WHERE project_id=?", (project_id,))
    if row is None or row["owner"] != owner:
        raise ValueError("project not found")
    db.execute("DELETE FROM projects WHERE project_id=?", (project_id,))


# --------------------------------------------------------------------------- feedback / settings

def feedback(owner: str) -> list[dict]:
    rows = db.query("SELECT * FROM feedback WHERE owner=? ORDER BY id DESC LIMIT 50", (owner,))
    return [dict(r) for r in rows]


def create_feedback(owner: str, kind: str, title: str, happened: str, expected: str,
                    actual: str) -> int:
    title = (title or "").strip()[:200]
    if not title:
        raise ValueError("Укажите заголовок")
    db.execute(
        "INSERT INTO feedback(owner,kind,title,happened,expected,actual,created_at) VALUES(?,?,?,?,?,?,?)",
        (owner, kind if kind in ("bug", "suggestion") else "bug", title,
         (happened or "")[:5000], (expected or "")[:5000], (actual or "")[:5000], now()),
    )
    row = db.query_one("SELECT id FROM feedback WHERE owner=? ORDER BY id DESC LIMIT 1", (owner,))
    return int(row["id"]) if row else 0


def settings(owner: str) -> dict:
    row = db.query_one("SELECT * FROM user_settings WHERE owner=?", (owner,))
    user = db.query_one("SELECT name,email,login FROM users WHERE owner=?", (owner,))
    return {
        "display_name": (row["display_name"] if row else "") or (user["name"] if user else "") or owner,
        "email": user["email"] if user else "",
        "login": user["login"] if user else owner,
        "timezone": (row["timezone"] if row else "Europe/Moscow"),
    }


def save_settings(owner: str, display_name: str, timezone_name: str) -> None:
    tz = timezone_name if re.fullmatch(r"[A-Za-z]+/[A-Za-z_]+", timezone_name or "") else "Europe/Moscow"
    db.execute(
        "INSERT INTO user_settings(owner,display_name,timezone,updated_at) VALUES(?,?,?,?)"
        " ON CONFLICT(owner) DO UPDATE SET display_name=excluded.display_name,"
        " timezone=excluded.timezone, updated_at=excluded.updated_at",
        (owner, (display_name or "").strip()[:120], tz, now()),
    )
    db.execute("UPDATE users SET name=?, updated_at=? WHERE owner=?",
               ((display_name or "").strip()[:120], now(), owner))


# --------------------------------------------------------------------------- activity / onboarding

def activity(owner: str, limit: int = 200) -> list[dict]:
    rows = db.query(
        "SELECT id,at,event,tool,action_id,mode,connection_id,outcome FROM audit_events"
        " WHERE owner=? ORDER BY id DESC LIMIT ?",
        (owner, limit),
    )
    return [dict(r) for r in rows]


def onboarding(owner: str) -> dict:
    has_connection = db.query_one("SELECT COUNT(*) n FROM connections WHERE owner=?", (owner,))["n"] > 0
    has_token = db.query_one(
        "SELECT COUNT(*) n FROM agent_tokens WHERE owner=? AND revoked_at IS NULL", (owner,)
    )["n"] > 0
    has_call = db.query_one(
        "SELECT COUNT(*) n FROM audit_events WHERE owner=? AND tool IS NOT NULL", (owner,)
    )["n"] > 0
    return {"service": has_connection, "agent": has_token, "question": has_call}
