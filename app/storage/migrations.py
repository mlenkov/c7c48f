"""Реестр миграций схемы SQLite.

Источник истины о применённых миграциях — таблица ``schema_migrations``.
``PRAGMA user_version`` дублирует максимальную применённую версию, чтобы
старые сборки и внешние инструменты продолжали видеть совместимую версию.

Baseline (версия 2) описывает схему, которая до появления реестра
создавалась напрямую в :func:`storage.db._init`. Существующая БД с
``user_version=2`` и без ``schema_migrations`` получает только запись
baseline — DDL повторно не выполняется.

Если реестра нет, а ``user_version`` больше baseline, БД создана более
новой сборкой: :func:`apply_pending` поднимает :class:`MigrationError`
(«database schema is newer than this build») и ничего не меняет — иначе
откат на старый код молча «понизил» бы версию и пропустил миграции.

Каждая миграция идёт в собственном ``BEGIN IMMEDIATE``: ошибка откатывает и
DDL, и data-изменения, а версия в ``schema_migrations`` не появляется.
Функции ``up``/``down`` получают защищённое соединение: их ``commit()`` не
управляет внешней транзакцией, а ``executescript`` разбивается на отдельные
statement'ы (в CPython 3.11 ``executescript`` делает неявный COMMIT).
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Iterable, Iterator, Sequence

MigrationFunc = Callable[[sqlite3.Connection], None]

# Версия baseline: совпадает с storage.db.SCHEMA_VERSION на момент введения
# реестра. Импортировать storage.db на уровне модуля нельзя — циклический
# импорт; db сам импортирует этот модуль.
BASELINE_VERSION = 2
CONTROL_TABLE = "schema_migrations"
_CONTROL_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS schema_migrations(
 version INTEGER PRIMARY KEY, name TEXT, applied_at TEXT
)
"""


class MigrationError(RuntimeError):
    """Миграция не применилась: номер, имя и направление в сообщении."""

    def __init__(
        self,
        version: int,
        name: str,
        direction: str,
        reason: object = "",
    ) -> None:
        self.version = version
        self.name = name
        self.direction = direction
        self.reason = str(reason)
        detail = f": {reason}" if reason else ""
        super().__init__(
            f"migration {version} ({name}) failed to {direction}{detail}"
        )


@dataclass(frozen=True)
class Migration:
    """Одна миграция: ``version`` уникален, ``down`` не обязателен."""

    version: int
    name: str
    up: MigrationFunc
    down: MigrationFunc | None = None


def _baseline_up(con: sqlite3.Connection) -> None:
    """Текущая схема: SCHEMA + исторические ``_ensure_column``."""
    # Ленивый импорт: storage.db импортирует этот модуль.
    from storage import db

    # Через модуль, а не через локальную ссылку: тесты подменяют db._init.
    db._init(con)


# Индексы под конкретные планы запросов:
# - due-строки подписок читаются двумя branch'ами по частичным индексам
#   (`active` по period_end, `past_due` по grace_until);
# - активность владельца сортируется по id DESC — (owner, id) убирает
#   TEMP B-TREE;
# - админские агрегаты фильтруют по времени по всем owner — idx_audit_at.
_INDEX_DDL = (
    "CREATE INDEX IF NOT EXISTS idx_subscriptions_active_due"
    " ON subscriptions(period_end) WHERE status='active'",
    "CREATE INDEX IF NOT EXISTS idx_subscriptions_past_due"
    " ON subscriptions(grace_until) WHERE status='past_due'",
    "CREATE INDEX IF NOT EXISTS idx_audit_owner_id ON audit_events(owner, id)",
    "CREATE INDEX IF NOT EXISTS idx_audit_at ON audit_events(at)",
)
_INDEX_NAMES = (
    "idx_subscriptions_active_due",
    "idx_subscriptions_past_due",
    "idx_audit_owner_id",
    "idx_audit_at",
)


def _indexes_up(con: sqlite3.Connection) -> None:
    for ddl in _INDEX_DDL:
        con.execute(ddl)


def _indexes_down(con: sqlite3.Connection) -> None:
    for name in _INDEX_NAMES:
        con.execute(f"DROP INDEX IF EXISTS {name}")


def _consolidate_tokens_up(con: sqlite3.Connection) -> None:
    """Перенести legacy ``api_tokens`` в ``agent_tokens``.

    ``token_hash`` сохраняется без изменений, поэтому уже выданные Bearer-
    токены продолжают проверяться. Строки, чей hash уже есть в
    ``agent_tokens`` (кабинет после A2 писал в обе таблицы), не дублируются:
    иначе одна и та же строка считалась бы дважды в cap и UI-списке.
    ``down`` не определён: обратный перенос вернул бы двойную запись, а
    удаление скопированных строк рискованно (не отличить их от созданных
    кабинетом). Откат — восстановление из резервной копии.
    """
    import uuid

    rows = con.execute(
        "SELECT token_hash, owner, label, created_at FROM api_tokens"
    ).fetchall()
    for token_hash, owner, label, created_at in rows:
        if not token_hash:
            continue
        con.execute(
            "INSERT OR IGNORE INTO agent_tokens"
            "(token_id,owner,name,prefix,token_hash,created_at,expires_at,revoked_at)"
            " SELECT ?,?,?,'',?,?,NULL,NULL"
            " WHERE NOT EXISTS("
            "  SELECT 1 FROM agent_tokens WHERE token_hash=?"
            " )",
            (
                str(uuid.uuid4()),
                owner,
                label or "",
                token_hash,
                created_at,
                token_hash,
            ),
        )


# D051 перевёл сессии на подписанную cookie: таблица ``sessions`` больше не
# читается и не пишется. DDL хранится только для отката версии 5.
_SESSIONS_DDL = (
    "CREATE TABLE IF NOT EXISTS sessions("
    " session_id TEXT PRIMARY KEY, owner TEXT NOT NULL, expires_at REAL NOT NULL"
    ")"
)
_SESSIONS_INDEX_DDL = (
    "CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions(expires_at)"
)


def _drop_sessions_up(con: sqlite3.Connection) -> None:
    con.execute("DROP TABLE IF EXISTS sessions")


def _drop_sessions_down(con: sqlite3.Connection) -> None:
    con.execute(_SESSIONS_DDL)
    con.execute(_SESSIONS_INDEX_DDL)


# Фикстурные плейсхолдеры из legacy auth/connections.json: никогда не были
# логинами Яндекса, но в live-режиме Direct отправлял их как Client-Login,
# и провайдер отвечал 8800 «Объект не найден».
_FABRICATED_DIRECT_LOGINS = ("demo-direct-1", "other-direct-1")


def _clear_fabricated_direct_logins_up(con: sqlite3.Connection) -> None:
    """Очистить фикстурные ``account_ref`` у legacy demo-подключений Direct.

    ``account_ref`` подключения Direct уходит в провайдер как заголовок
    ``Client-Login`` (выбор аккаунта). Значения из fixture-файла
    ``auth/connections.json`` логинами не были, поэтому live-чтение
    demo-подключений падало с 8800. Пустой ``account_ref`` означает
    «читать аккаунт токена» — это и есть аккаунт этих demo-подключений.

    ``down`` не определён: восстановление плейсхолдера вернуло бы ошибку
    8800, а строка-источник (``auth/connections.json``) тоже очищена.
    """
    con.execute(
        "UPDATE connections SET account_ref=''"
        " WHERE source='direct' AND account_ref IN (?,?)",
        _FABRICATED_DIRECT_LOGINS,
    )


def _intent_expires_at_up(con: sqlite3.Connection) -> None:
    """Add intents.expires_at and fail-close legacy prepared/confirmed intents."""
    cols = {row[1] for row in con.execute("PRAGMA table_info(intents)")}
    if "expires_at" not in cols:
        con.execute("ALTER TABLE intents ADD COLUMN expires_at TEXT")
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    # Legacy prepared/confirmed intents have no known TTL; expire them now (fail-closed).
    con.execute(
        "UPDATE intents SET expires_at=? "
        "WHERE status IN ('prepared','confirmed') AND (expires_at IS NULL OR expires_at='')",
        (now,),
    )


def _token_scope_up(con: sqlite3.Connection) -> None:
    """Добавить scope токена (read_only/read_write).

    Существующие токены получают read_write, чтобы не ломать уже выданные
    интеграции. Новые токены создаются кодом с read_only по умолчанию.
    expires_at для новых токенов обязателен на уровне приложения.
    """
    cols = {row[1] for row in con.execute("PRAGMA table_info(agent_tokens)")}
    if "scope" not in cols:
        con.execute(
            "ALTER TABLE agent_tokens ADD COLUMN scope TEXT NOT NULL DEFAULT 'read_write'"
        )


_INTEGRATION_SETTINGS_DDL = (
    "CREATE TABLE IF NOT EXISTS integration_settings("
    " plugin_code TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,"
    " updated_at TEXT NOT NULL DEFAULT '', updated_by TEXT NOT NULL DEFAULT '',"
    " PRIMARY KEY(plugin_code, key))"
)


def _integration_settings_up(con: sqlite3.Connection) -> None:
    """Настройки интеграций (без секретов): plugin_code+key -> JSON value."""
    con.execute(_INTEGRATION_SETTINGS_DDL)


def _integration_settings_down(con: sqlite3.Connection) -> None:
    con.execute("DROP TABLE IF EXISTS integration_settings")


def _migrate_oauth_apps_to_integration_settings_up(con: sqlite3.Connection) -> None:
    """Copy non-secret oauth app config from oauth_apps into integration_settings.

    Source of truth for non-secret config becomes integration_settings.
    Secret material (secret_enc) stays only in oauth_apps. Idempotent: does not
    overwrite existing integration_settings keys.
    """
    rows = con.execute(
        "SELECT source, client_id, scopes, enabled, updated_at, updated_by FROM oauth_apps"
    ).fetchall()
    for source, client_id, scopes, enabled, updated_at, updated_by in rows:
        if not source:
            continue
        values = {
            "client_id": str(client_id or ""),
            "scopes": str(scopes or ""),
            "enabled": bool(enabled),
        }
        for key, value in values.items():
            con.execute(
                "INSERT OR IGNORE INTO integration_settings(plugin_code,key,value,updated_at,updated_by)"
                " VALUES(?,?,?,?,?)",
                (
                    str(source),
                    key,
                    json.dumps(value, ensure_ascii=False),
                    str(updated_at or ""),
                    str(updated_by or ""),
                ),
            )


MIGRATIONS: tuple[Migration, ...] = (
    Migration(BASELINE_VERSION, "baseline", _baseline_up),
    Migration(3, "query-indexes", _indexes_up, _indexes_down),
    Migration(4, "consolidate-tokens", _consolidate_tokens_up),
    Migration(5, "drop-sessions", _drop_sessions_up, _drop_sessions_down),
    Migration(
        6,
        "clear-fabricated-direct-logins",
        _clear_fabricated_direct_logins_up,
    ),
    Migration(7, "intent-expires-at", _intent_expires_at_up),
    Migration(8, "token-scope", _token_scope_up),
    Migration(
        9,
        "integration-settings",
        _integration_settings_up,
        _integration_settings_down,
    ),
    Migration(
        10,
        "oauth-apps-nonsecret-to-integration-settings",
        _migrate_oauth_apps_to_integration_settings_up,
    ),
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def split_statements(script: str) -> Iterator[str]:
    """Разбить SQL-скрипт на statement'ы без потери комментариев.

    ``sqlite3.complete_statement`` учитывает строковые литералы и комментарии,
    поэтому точка с запятой внутри текста не режет statement.
    """
    buffer = ""
    for line in script.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            statement = buffer.strip()
            if statement:
                yield statement
            buffer = ""
    tail = buffer.strip()
    if tail:
        yield tail


class _GuardedConnection:
    """Соединение внутри транзакции миграции.

    Транзакцией владеет runner: ``commit()``/``rollback()`` из ``up``/``down``
    (и из вызываемых ими старых функций инициализации) не должны её завершать.
    ``executescript`` выполняется по statement'ам, потому что CPython 3.11
    делает перед ним неявный COMMIT и разрушил бы атомарность.
    """

    __slots__ = ("_con",)

    def __init__(self, con: sqlite3.Connection) -> None:
        self._con = con

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None

    def executescript(self, script: str) -> None:
        for statement in split_statements(script):
            self._con.execute(statement)

    def __getattr__(self, name: str):
        return getattr(self._con, name)


def _rollback_quietly(con: sqlite3.Connection) -> None:
    try:
        con.execute("ROLLBACK")
    except sqlite3.Error:
        pass


@contextlib.contextmanager
def _immediate_transaction(con: sqlite3.Connection) -> Iterator[_GuardedConnection]:
    """``BEGIN IMMEDIATE`` … ``COMMIT`` с откатом на любом исключении."""
    isolation = con.isolation_level
    con.isolation_level = None
    try:
        # Незавершённая неявная транзакция вызывающего не должна попасть
        # внутрь BEGIN IMMEDIATE и «удержаться» до нашего COMMIT.
        if con.in_transaction:
            con.commit()
        con.execute("BEGIN IMMEDIATE")
        try:
            yield _GuardedConnection(con)
        except BaseException:
            _rollback_quietly(con)
            raise
        try:
            con.execute("COMMIT")
        except BaseException:
            _rollback_quietly(con)
            raise
    finally:
        con.isolation_level = isolation


def _ensure_wal(con: sqlite3.Connection) -> None:
    try:
        con.execute("PRAGMA journal_mode=WAL")
    except sqlite3.DatabaseError:
        # Уже WAL или файл занят: миграция не должна падать из-за pragma.
        pass


def _ensure_control_table(con: sqlite3.Connection) -> None:
    con.execute(_CONTROL_TABLE_DDL)


def applied_versions(con: sqlite3.Connection) -> dict[int, str]:
    """Применённые версии; пусто, если таблицы ещё нет."""
    try:
        rows = con.execute(
            f"SELECT version, name FROM {CONTROL_TABLE}"
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    return {row[0]: row[1] for row in rows}


def _registry(migrations: Iterable[Migration]) -> list[Migration]:
    ordered = sorted(migrations, key=lambda migration: migration.version)
    seen: set[int] = set()
    for migration in ordered:
        if migration.version in seen:
            raise ValueError(f"duplicate migration version {migration.version}")
        seen.add(migration.version)
    return ordered


def _max_applied(con: sqlite3.Connection) -> int:
    applied = applied_versions(con)
    return max(applied) if applied else 0


def _sync_user_version(con: sqlite3.Connection) -> None:
    """``user_version`` == максимальная применённая версия (совместимость)."""
    target = _max_applied(con)
    current = con.execute("PRAGMA user_version").fetchone()[0]
    if current == target:
        return
    if con.in_transaction:
        con.commit()
    con.execute(f"PRAGMA user_version={int(target)}")
    con.commit()


def _record(con: sqlite3.Connection, migration: Migration, direction: str) -> None:
    if direction == "up":
        con.execute(
            f"INSERT INTO {CONTROL_TABLE}(version,name,applied_at)"
            " VALUES(?,?,?)",
            (migration.version, migration.name, _now()),
        )
    else:
        con.execute(
            f"DELETE FROM {CONTROL_TABLE} WHERE version=?",
            (migration.version,),
        )
    highest = con.execute(
        f"SELECT COALESCE(MAX(version), 0) FROM {CONTROL_TABLE}"
    ).fetchone()[0]
    # PRAGMA не принимает bind-параметр; highest — целое из БД.
    con.execute(f"PRAGMA user_version={int(highest)}")


def _run_migration(
    con: sqlite3.Connection,
    migration: Migration,
    direction: str = "up",
) -> None:
    func = migration.up if direction == "up" else migration.down
    if func is None:
        raise MigrationError(
            migration.version,
            migration.name,
            direction,
            "down migration is not defined",
        )
    try:
        with _immediate_transaction(con) as tx:
            func(tx)
            _record(tx, migration, direction)
    except MigrationError:
        raise
    except Exception as exc:
        raise MigrationError(
            migration.version, migration.name, direction, exc
        ) from exc


def _adopt_legacy(
    con: sqlite3.Connection,
    registry: Sequence[Migration],
    user_version: int,
) -> list[int]:
    """БД без реестра, но с ``user_version``: записать версии без DDL."""
    adopted = [
        migration
        for migration in registry
        if migration.version <= user_version
    ]
    if not adopted:
        return []
    with _immediate_transaction(con) as tx:
        for migration in adopted:
            tx.execute(
                f"INSERT OR IGNORE INTO {CONTROL_TABLE}"
                "(version,name,applied_at) VALUES(?,?,?)",
                (migration.version, migration.name, _now()),
            )
    return [migration.version for migration in adopted]


def apply_pending(
    con: sqlite3.Connection,
    migrations: Iterable[Migration] = MIGRATIONS,
) -> list[int]:
    """Применить неприменённые миграции по возрастанию версии.

    Возвращает версии, записанные в этом вызове (включая принятый baseline
    существующей БД). Повторный вызов на актуальной БД — no-op (``[]``).
    """
    registry = _registry(migrations)
    _ensure_wal(con)

    applied = applied_versions(con)
    user_version = con.execute("PRAGMA user_version").fetchone()[0]
    if not applied and user_version > BASELINE_VERSION:
        # БД новее сборки (например, откатились на старый код): принять её
        # как baseline нельзя — это молча «понизит» версию и пропустит
        # миграции, которых в этой сборке нет. Ничего не пишем: ни реестр,
        # ни DDL, ни user_version.
        raise MigrationError(
            user_version,
            "schema",
            "adopt",
            "database schema is newer than this build;"
            " upgrade the application",
        )

    _ensure_control_table(con)

    newly: list[int] = []
    if not applied and user_version > 0:
        newly.extend(_adopt_legacy(con, registry, user_version))
        applied = applied_versions(con)

    for migration in registry:
        if migration.version in applied:
            continue
        _run_migration(con, migration, "up")
        applied[migration.version] = migration.name
        newly.append(migration.version)

    _sync_user_version(con)
    return newly


def revert(
    con: sqlite3.Connection,
    version: int | None = None,
    migrations: Iterable[Migration] = MIGRATIONS,
) -> int:
    """Откатить миграцию (по умолчанию — последнюю применённую).

    Ручная операция: в обычном старте не вызывается. Возвращает версию.
    """
    registry = {migration.version: migration for migration in migrations}
    applied = applied_versions(con)
    if version is None:
        if not applied:
            raise MigrationError(0, "", "down", "no applied migrations")
        version = max(applied)
    if version not in applied:
        name = registry[version].name if version in registry else ""
        raise MigrationError(version, name, "down", "migration is not applied")
    migration = registry.get(version)
    if migration is None:
        raise MigrationError(
            version, applied[version], "down", "migration is not in registry"
        )
    _run_migration(con, migration, "down")
    return version
