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
from integrations import registry
from storage import db

SOURCES = registry.oauth_sources()

SOURCE_LABELS = {source: registry.get(source).label for source in SOURCES}

DEFAULT_PUBLIC_BASE = "http://100.75.118.96:18773"
_CALLBACK_PATH = "/oauth/yandex-provider/callback"

# Scope по умолчанию для приложения источника. Интеграция Direct использует
# Web-приложение `yandex-direct`: `login:info` нужен, чтобы сверить Яндекс-логин
# согласия с владельцем сессии. (`yandex-direct-api` — только owner-токены.)
_DEFAULT_SCOPES = {
    source: registry.get(source).default_scopes for source in SOURCES
}

# Известный список scope, который админ вправе включить в приложение источника.
# Для audience список не задан: scopes свободные (сверяются с правами приложения).
_ALLOWED_SCOPES = {
    source: scopes for source, scopes in _DEFAULT_SCOPES.items() if source != "audience"
}
# Direct по умолчанию использует API-приложение без `login`, но если у источника
# появится Web-приложение, админ вправе добавить `login:info` вручную.
_ALLOWED_SCOPES["direct"] = tuple(
    dict.fromkeys(_DEFAULT_SCOPES["direct"] + ("login:info",))
)

# Источники с зарегистрированным Web-callback. Direct исключён: его
# API-приложение не имеет Web-платформы и использует поток кода.
_WEB_REDIRECT_SOURCES = ("metrica", "disk", "audience")


def web_redirect(source: str) -> bool:
    """Есть ли у источника браузерный callback (иначе — поток кода).

    Переопределяется `MAIS_MCP_OAUTH_WEB_REDIRECT` (comma list) для
    временных конфигураций без изменения кода.
    """
    override = os.environ.get("MAIS_MCP_OAUTH_WEB_REDIRECT")
    if override is not None:
        return source in {item.strip() for item in override.split(",") if item.strip()}
    return source in _WEB_REDIRECT_SOURCES


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _default_scopes(source: str) -> str:
    # Временный per-source override (например, добавить login:info для Direct
    # при тестировании Web-приложения) без правки манифеста.
    override = os.environ.get(f"YANDEX_{source.upper()}_SCOPES")
    if override:
        return " ".join(override.split())
    return " ".join(_DEFAULT_SCOPES.get(source, ()))


def allowed_scopes(source: str) -> tuple[str, ...] | None:
    """Известные scope источника; ``None`` — свободный ввод (audience)."""
    return _ALLOWED_SCOPES.get(source)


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
    if source not in SOURCES:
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
    return [_public(get(source)) for source in SOURCES]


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
