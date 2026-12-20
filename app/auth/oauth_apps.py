"""Реестр OAuth-приложений Яндекса по источникам.

Клиентский секрет хранится только как Fernet-шифртекст (`secret_enc`); ключ
остаётся локальным (`MAIS_MCP_TOKEN_ENCRYPTION_KEY` или `.secrets/encryption.key`).
Плоский секрет не пишется в БД, audit и логи.

Ротация ключа: сохранённый `secret_enc` после смены ключа не расшифровывается.
`get` в этом случае честно возвращает `origin="db"`, `configured=False` (без
env-fallback — строка реестра авторитетна), а админ должен заново сохранить
секрет приложения; старый шифртекст заменяется только явным `save(secret=…)`.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone

from auth.secrets import decrypt_value, encrypt_value, resolve_key
from storage import db

DEFAULT_PUBLIC_BASE = "http://100.75.118.96:18773"
_CALLBACK_PATH = "/oauth/yandex-provider/callback"

# Источники с зарегистрированным Web-callback. Direct исключён: его
# API-приложение не имеет Web-платформы и использует поток кода.
_WEB_REDIRECT_SOURCES = ("metrica", "disk", "audience", "appmetrica", "mediametrica", "webmaster", "tovary", "market", "spravochnik")

_SOURCES_CACHE: tuple[str, ...] | None = None
_SOURCE_LABELS_CACHE: dict[str, str] | None = None
_DEFAULT_SCOPES_CACHE: dict[str, tuple[str, ...]] | None = None
_ALLOWED_SCOPES_CACHE: dict[str, tuple[str, ...]] | None = None


def _registry():
    from integrations import registry

    return registry


def _sources() -> tuple[str, ...]:
    global _SOURCES_CACHE
    if _SOURCES_CACHE is None:
        _SOURCES_CACHE = _registry().oauth_sources()
    return _SOURCES_CACHE


def _source_labels() -> dict[str, str]:
    global _SOURCE_LABELS_CACHE
    if _SOURCE_LABELS_CACHE is None:
        reg = _registry()
        _SOURCE_LABELS_CACHE = {source: reg.get(source).label for source in _sources()}
    return _SOURCE_LABELS_CACHE


def _default_scopes_map() -> dict[str, tuple[str, ...]]:
    global _DEFAULT_SCOPES_CACHE
    if _DEFAULT_SCOPES_CACHE is None:
        reg = _registry()
        _DEFAULT_SCOPES_CACHE = {
            source: reg.get(source).default_scopes for source in _sources()
        }
    return _DEFAULT_SCOPES_CACHE


def _allowed_scopes_map() -> dict[str, tuple[str, ...]]:
    global _ALLOWED_SCOPES_CACHE
    if _ALLOWED_SCOPES_CACHE is None:
        defaults = _default_scopes_map()
        allowed = {
            source: scopes for source, scopes in defaults.items() if source != "audience"
        }
        # Direct по умолчанию использует API-приложение без `login`, но если у источника
        # появится Web-приложение, админ вправе добавить `login:info` вручную.
        if "direct" in defaults:
            allowed["direct"] = tuple(dict.fromkeys(defaults["direct"] + ("login:info",)))
        _ALLOWED_SCOPES_CACHE = allowed
    return _ALLOWED_SCOPES_CACHE


def web_redirect(source: str) -> bool:
    """Есть ли у источника браузерный callback (иначе — поток кода).

    Приоритет (P4): env `MAIS_MCP_OAUTH_WEB_REDIRECT` (deprecated, compat)
    > integration_settings DB (oauth_flow) > manifest/default.
    """
    from integrations.settings import effective_oauth_flow

    return effective_oauth_flow(source)["value"] == "web_redirect"


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _default_scopes(source: str) -> str:
    # Временный per-source override (например, добавить login:info для Direct
    # при тестировании Web-приложения) без правки манифеста.
    override = os.environ.get(f"YANDEX_{source.upper()}_SCOPES")
    if override:
        return " ".join(override.split())
    return " ".join(_default_scopes_map().get(source, ()))


def allowed_scopes(source: str) -> tuple[str, ...] | None:
    """Известные scope источника; ``None`` — свободный ввод (audience)."""
    return _allowed_scopes_map().get(source)


def callback_url() -> str:
    """Единый redirect URI для всех приложений источников."""
    override = os.environ.get("YANDEX_PROVIDER_REDIRECT_URI")
    if override:
        return override
    base = os.environ.get("MAIS_MCP_PUBLIC_BASE", DEFAULT_PUBLIC_BASE).rstrip("/")
    return f"{base}{_CALLBACK_PATH}"


def _app(
    source: str,
    *,
    client_id: str,
    client_secret: str,
    scopes: str,
    enabled: bool,
    origin: str,
) -> dict:
    return {
        "source": source,
        "client_id": client_id,
        "client_secret": client_secret,
        "scopes": scopes,
        "enabled": enabled,
        "origin": origin,
        "configured": bool(client_id and client_secret),
    }


def _require_source(source: str) -> None:
    if source not in _sources():
        raise ValueError(f"Unknown source: {source}")


def _env_pair(source: str) -> tuple[str, str]:
    prefix = f"YANDEX_{source.upper()}"
    return (
        os.environ.get(f"{prefix}_CLIENT_ID", ""),
        os.environ.get(f"{prefix}_CLIENT_SECRET", ""),
    )



def get(source: str) -> dict:
    """Эффективное приложение источника.

    Приоритет: строка реестра → env ``YANDEX_<SOURCE>_CLIENT_ID/SECRET`` → не настроено.
    ``enabled=0`` — жёсткая блокировка без env-fallback. Наличие строки тоже
    блокирует env: нечитаемый/отсутствующий ``secret_enc`` даёт ``origin="db"``
    и ``configured=False``, а не подстановку env-пары.
    """
    _require_source(source)
    row = db.query_one("SELECT * FROM oauth_apps WHERE source=?", (source,))
    default_scopes = _default_scopes(source)

    if row is not None:
        scopes = row["scopes"] or default_scopes
        client_id = row["client_id"] or ""
        if not row["enabled"]:
            return _app(
                source,
                client_id=client_id,
                client_secret="",
                scopes=scopes,
                enabled=False,
                origin="disabled",
            )
        secret = ""
        if row["secret_enc"]:
            try:
                secret = decrypt_value(resolve_key(), row["secret_enc"])
            except (ValueError, OSError):
                # Ключ отсутствует/ротирован: строка авторитетна, env не подставляем.
                secret = ""
        return _app(
            source,
            client_id=client_id,
            client_secret=secret,
            scopes=scopes,
            enabled=True,
            origin="db",
        )

    client_id, client_secret = _env_pair(source)
    if client_id and client_secret:
        return _app(
            source,
            client_id=client_id,
            client_secret=client_secret,
            scopes=default_scopes,
            enabled=True,
            origin="env",
        )


    return _app(
        source,
        client_id="",
        client_secret="",
        scopes=default_scopes,
        enabled=False,
        origin="none",
    )


def configured(source: str) -> bool:
    return bool(get(source)["configured"])


def all_apps() -> list[dict]:
    """Все источники реестра без клиентского секрета (для админки)."""
    return [_public(get(source)) for source in _sources()]


def _public(app: dict) -> dict:
    """Безопасное представление приложения: без расшифрованного секрета."""
    return {key: value for key, value in app.items() if key != "client_secret"}


def _scope_parts(scopes: str | list[str] | tuple[str, ...]) -> list[str]:
    """Нормализовать scopes: split для строки, dedupe с сохранением порядка."""
    if isinstance(scopes, str):
        raw = scopes.split()
    else:
        raw = [str(item).strip() for item in scopes]
    parts: list[str] = []
    for scope in raw:
        if scope and scope not in parts:
            parts.append(scope)
    return parts


def save(
    source: str,
    *,
    client_id: str,
    secret: str | None = None,
    scopes: str | list[str] | tuple[str, ...],
    enabled: bool = True,
    updated_by: str = "",
) -> dict:
    """Создать или обновить приложение источника.

    Возвращает безопасное представление (`get` без `client_secret`).
    ``secret=None`` (или пустая строка) сохраняет прежний шифртекст: админка
    никогда не перерисовывает секрет, пустое поле означает «не менять». Для
    включённого приложения нужен либо новый секрет, либо уже сохранённый —
    иначе ``ValueError`` (нельзя включить приложение без секрета). Смена
    ``client_id`` с пустым секретом тоже отклоняется: новый id нельзя молча
    сочетать со старым секретом другого приложения.
    ``scopes`` — строка или список; дубликаты удаляются с сохранением порядка.
    Для включённого приложения обязателен scope ``login:info``: без него
    callback не сможет сверить Яндекс-логин с владельцем сессии.
    """
    _require_source(source)

    parts = _scope_parts(scopes)
    known = allowed_scopes(source)
    if known is not None:
        rejected = [scope for scope in parts if scope not in known]
        if rejected:
            raise ValueError(
                f"Unknown scope for {source}: {' '.join(rejected)}"
            )

    client_id = (client_id or "").strip()
    if enabled:
        if not client_id:
            raise ValueError("client_id is required for an enabled application")
        if not parts:
            raise ValueError("scopes are required for an enabled application")
        if web_redirect(source) and "login:info" not in parts:
            raise ValueError(
                "login:info is required for an enabled application: "
                "consent cannot be bound to the session owner"
            )

    row = db.query_one(
        "SELECT client_id, secret_enc FROM oauth_apps WHERE source=?", (source,)
    )
    old_client_id = row["client_id"] if row is not None else ""
    old_secret_enc = row["secret_enc"] if row is not None else ""
    if secret:
        secret_enc = encrypt_value(resolve_key(), secret)
    else:
        if row is not None and old_secret_enc and old_client_id != client_id:
            raise ValueError(
                "client_id changed; provide a new secret for the new application"
            )
        if enabled and old_secret_enc:
            # После ротации ключа старый шифртекст бесполезен: не даём сохранить
            # включённое приложение с нерабочим секретом — нужен новый секрет.
            try:
                decrypt_value(resolve_key(), old_secret_enc)
            except (ValueError, OSError) as exc:
                raise ValueError(
                    "existing secret cannot be decrypted; provide a new secret"
                ) from exc
        secret_enc = old_secret_enc
    if enabled and not secret_enc:
        raise ValueError("secret is required for an enabled application")

    db.execute(
        "INSERT INTO oauth_apps(source,client_id,secret_enc,scopes,enabled,updated_at,updated_by)"
        " VALUES(?,?,?,?,?,?,?)"
        " ON CONFLICT(source) DO UPDATE SET"
        " client_id=excluded.client_id, secret_enc=excluded.secret_enc,"
        " scopes=excluded.scopes, enabled=excluded.enabled,"
        " updated_at=excluded.updated_at, updated_by=excluded.updated_by",
        (
            source,
            client_id,
            secret_enc,
            " ".join(parts),
            1 if enabled else 0,
            _now(),
            updated_by,
        ),
    )
    return _public(get(source))


def __getattr__(name: str):
    if name == "SOURCES":
        return _sources()
    if name == "SOURCE_LABELS":
        return _source_labels()
    if name == "_DEFAULT_SCOPES":
        return _default_scopes_map()
    if name == "_ALLOWED_SCOPES":
        return _allowed_scopes_map()
    raise AttributeError(name)
