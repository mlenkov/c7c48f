"""SQLite: схема, подключение и миграция legacy JSON."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import weakref
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path

from storage import migrations

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "runs" / "mais-mcp.sqlite3"
_lock = threading.RLock()
# Версия baseline-миграции (storage.migrations). Источник истины о применённых
# миграциях — таблица schema_migrations; PRAGMA user_version дублирует
# максимальную применённую версию для совместимости.
SCHEMA_VERSION = 2
BUSY_TIMEOUT_MS = 5000
CACHE_SIZE_KIB = -65536
MMAP_SIZE = 268435456
# Границы пула: держим горячие соединения на поток, но не даём утечь
# файловым дескрипторам, когда тесты переключают MAIS_MCP_DB_PATH.
# 300 одновременных пользователей — целевая ёмкость: лимит 64 вызывал
# лавину create/close (соединение вытеснялось между двумя вызовами одного
# потока), и RPS упирался в открытие SQLite-соединений, а не в запросы.
_POOL_MAX_PER_THREAD = 4
_POOL_MAX_TOTAL = 512

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
 owner TEXT PRIMARY KEY, login TEXT NOT NULL, email TEXT DEFAULT '', name TEXT DEFAULT '',
 status TEXT DEFAULT 'active', created_at TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS connections(
 connection_id TEXT PRIMARY KEY, source TEXT NOT NULL, owner TEXT NOT NULL,
 label TEXT NOT NULL, account_ref TEXT DEFAULT '', site_id INTEGER,
 token_ref TEXT DEFAULT '', full_access INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_connections_owner ON connections(owner, source);
CREATE TABLE IF NOT EXISTS api_tokens(
 token_hash TEXT PRIMARY KEY, owner TEXT NOT NULL, label TEXT DEFAULT '', created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_tokens_owner ON api_tokens(owner);
CREATE TABLE IF NOT EXISTS sessions(
 session_id TEXT PRIMARY KEY, owner TEXT NOT NULL, expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions(expires_at);
CREATE TABLE IF NOT EXISTS intents(
 intent_id TEXT PRIMARY KEY, owner TEXT NOT NULL, action_id TEXT NOT NULL,
 connection_id TEXT, status TEXT NOT NULL, plan TEXT NOT NULL, summary_hash TEXT NOT NULL,
 created_at TEXT, updated_at TEXT, artifact TEXT
);
CREATE INDEX IF NOT EXISTS idx_intents_owner ON intents(owner);
CREATE TABLE IF NOT EXISTS idempotency(
 owner TEXT NOT NULL, action_id TEXT NOT NULL, idem_key TEXT NOT NULL, intent_id TEXT NOT NULL,
 PRIMARY KEY(owner, action_id, idem_key)
);
CREATE TABLE IF NOT EXISTS pending_callibri(
 token_ref TEXT PRIMARY KEY, owner TEXT NOT NULL, email TEXT NOT NULL, label TEXT NOT NULL,
 sites TEXT NOT NULL, created_at TEXT
);
CREATE TABLE IF NOT EXISTS audit_events(
 id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, event TEXT, owner TEXT, tool TEXT,
 action_id TEXT, mode TEXT, connection_id TEXT, outcome TEXT, input_sha256 TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_owner ON audit_events(owner, at);
CREATE TABLE IF NOT EXISTS agent_tokens(
 token_id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL,
 prefix TEXT DEFAULT '', token_hash TEXT DEFAULT '', created_at TEXT,
 expires_at TEXT, revoked_at TEXT, last_used_at TEXT,
 scope TEXT NOT NULL DEFAULT 'read_write'
);
CREATE INDEX IF NOT EXISTS idx_agent_tokens_owner ON agent_tokens(owner);
CREATE TABLE IF NOT EXISTS projects(
 project_id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL,
 description TEXT DEFAULT '', context_md TEXT DEFAULT '', account_ids TEXT DEFAULT '[]',
 created_at TEXT, updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_projects_owner ON projects(owner);
CREATE TABLE IF NOT EXISTS feedback(
 id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT, kind TEXT DEFAULT 'bug',
 title TEXT DEFAULT '', happened TEXT DEFAULT '', expected TEXT DEFAULT '',
 actual TEXT DEFAULT '', created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_feedback_owner ON feedback(owner, id);
CREATE TABLE IF NOT EXISTS user_settings(
 owner TEXT PRIMARY KEY, display_name TEXT DEFAULT '', timezone TEXT DEFAULT 'Europe/Moscow',
 updated_at TEXT
);
CREATE TABLE IF NOT EXISTS admins(
 owner TEXT PRIMARY KEY, added_by TEXT DEFAULT '', created_at TEXT
);
CREATE TABLE IF NOT EXISTS oauth_states(
 state TEXT PRIMARY KEY, owner TEXT NOT NULL, source TEXT NOT NULL,
 integration_id TEXT, created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_oauth_states_owner ON oauth_states(owner);
CREATE TABLE IF NOT EXISTS oauth_codes(
 code_hash TEXT PRIMARY KEY, owner TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_apps(
 source TEXT PRIMARY KEY, client_id TEXT NOT NULL DEFAULT '',
 secret_enc TEXT NOT NULL DEFAULT '', scopes TEXT NOT NULL DEFAULT '',
 enabled INTEGER NOT NULL DEFAULT 1, updated_at TEXT NOT NULL DEFAULT '',
 updated_by TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS secrets(
 ref TEXT PRIMARY KEY, payload_enc TEXT NOT NULL, updated_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS account_meta(
 connection_id TEXT PRIMARY KEY, context_md TEXT DEFAULT '', goals TEXT DEFAULT '[]',
 shared_account_id TEXT DEFAULT '', validation_state TEXT DEFAULT 'unchecked',
 validation_message TEXT DEFAULT '', checked_at TEXT
);
CREATE TABLE IF NOT EXISTS integration_settings(
 plugin_code TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,
 updated_at TEXT NOT NULL DEFAULT '', updated_by TEXT NOT NULL DEFAULT '',
 PRIMARY KEY(plugin_code, key)
);
CREATE TABLE IF NOT EXISTS knowledge_grants(
 owner TEXT NOT NULL, action_id TEXT NOT NULL, granted_at TEXT NOT NULL,
 expires_at TEXT NOT NULL, PRIMARY KEY(owner, action_id)
);
CREATE TABLE IF NOT EXISTS usage_events(
 id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT, at TEXT, action_id TEXT,
 source TEXT, units INTEGER, cost_rub REAL, outcome TEXT, request_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_usage_owner_at ON usage_events(owner, at);
CREATE INDEX IF NOT EXISTS idx_usage_source_at ON usage_events(owner, source, at);
-- Админский 30-дневный агрегат сканирует usage_events по времени по всем owner.
CREATE INDEX IF NOT EXISTS idx_usage_at ON usage_events(at);
-- O(1)-агрегат usage_events по окнам лимитов: проверка лимитов читает одну
-- строку вместо SUM(units) по истории. bucket — MSK-дата дня/недели либо
-- ISO-начало оплаченного периода для monthly.
CREATE TABLE IF NOT EXISTS usage_rollups(
 owner TEXT NOT NULL, window TEXT NOT NULL, bucket TEXT NOT NULL,
 units INTEGER NOT NULL DEFAULT 0, calls INTEGER NOT NULL DEFAULT 0,
 cost_rub REAL NOT NULL DEFAULT 0, PRIMARY KEY(owner, window, bucket)
);
CREATE INDEX IF NOT EXISTS idx_usage_rollups_bucket ON usage_rollups(window, bucket);
CREATE TABLE IF NOT EXISTS plans(
 code TEXT PRIMARY KEY, name TEXT, price_rub INTEGER, period_days INTEGER,
 daily_units INTEGER, weekly_units INTEGER, monthly_units INTEGER,
 features TEXT, active INTEGER
);
CREATE TABLE IF NOT EXISTS subscriptions(
 subscription_id TEXT PRIMARY KEY, owner TEXT NOT NULL, plan_code TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('active','canceled','past_due','expired')),
 started_at TEXT, period_start TEXT, period_end TEXT,
 cancel_at_period_end INTEGER DEFAULT 0, pending_plan_code TEXT DEFAULT '',
 grace_until TEXT DEFAULT '', updated_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_subscriptions_one_active
 ON subscriptions(owner) WHERE status='active';
CREATE INDEX IF NOT EXISTS idx_subscriptions_owner ON subscriptions(owner, status);
CREATE INDEX IF NOT EXISTS idx_subscriptions_period_end ON subscriptions(period_end);
CREATE TABLE IF NOT EXISTS billing_accounts(
 owner TEXT PRIMARY KEY, balance_rub INTEGER DEFAULT 0,
 extra_usage INTEGER DEFAULT 0, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS billing_meta(key TEXT PRIMARY KEY, value TEXT);
-- amount_rub хранит ЦЕЛЫЕ КОПЕЙКИ (имя колонки историческое): банк принимает
-- минорные единицы, плановая цена задана в рублях.
CREATE TABLE IF NOT EXISTS payments(
 payment_id TEXT PRIMARY KEY, owner TEXT NOT NULL, provider TEXT NOT NULL,
 amount_rub INTEGER NOT NULL, status TEXT NOT NULL,
 kind TEXT DEFAULT 'subscription', plan_code TEXT NOT NULL,
 external_id TEXT, created_at TEXT, paid_at TEXT, raw_sha256 TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_payments_external
 ON payments(external_id) WHERE external_id IS NOT NULL AND external_id<>'';
CREATE INDEX IF NOT EXISTS idx_payments_owner ON payments(owner, created_at);
CREATE INDEX IF NOT EXISTS idx_payments_status ON payments(status, created_at);
-- Прибыль за период читается по status + COALESCE(paid_at, created_at):
-- составной expression index сохраняет predicate запроса и даёт range scan.
CREATE INDEX IF NOT EXISTS idx_payments_revenue
 ON payments(status, COALESCE(NULLIF(paid_at, ''), created_at));
-- Уведомления владельца (лимиты, чеки). `read_at IS NULL` — непрочитанное.
-- `kind` — машинный ключ дедупликации: `limit_warning:<threshold>:<window>`
-- и `payment_receipt:<payment_id>` (см. billing/notifications.py).
CREATE TABLE IF NOT EXISTS notifications(
 id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL, kind TEXT NOT NULL,
 title TEXT NOT NULL DEFAULT '', body TEXT NOT NULL DEFAULT '',
 created_at TEXT NOT NULL, read_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_notifications_owner
 ON notifications(owner, created_at);
CREATE INDEX IF NOT EXISTS idx_notifications_unread
 ON notifications(owner) WHERE read_at IS NULL;
"""


def db_path() -> Path:
    return Path(os.environ.get("MAIS_MCP_DB_PATH", str(DEFAULT_DB)))


def _file_signature(path: Path) -> tuple[int, int] | None:
    """(st_dev, st_ino) файла БД: меняется, если файл пересоздали."""
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return (stat.st_dev, stat.st_ino)


def _configure(con: sqlite3.Connection) -> None:
    con.row_factory = sqlite3.Row
    con.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA temp_store=MEMORY")
    con.execute(f"PRAGMA cache_size={CACHE_SIZE_KIB}")
    try:
        con.execute(f"PRAGMA mmap_size={MMAP_SIZE}")
    except sqlite3.DatabaseError:
        pass


class _PooledConnection(sqlite3.Connection):
    """Соединение, чей ``close()`` возвращает его в пул.

    Вызывающий код исторически сам открывает и закрывает соединение
    (``billing.service::_write_transaction``, ``auth.api_tokens``, тесты).
    Настоящее закрытие происходит только при эвикции из пула или
    ``db.reset_pool()``; здесь перед возвратом откатывается открытая
    транзакция, чтобы следующая операция не получила чужой ``BEGIN``.
    """

    _pool: "_ConnectionPool | None" = None
    _path_key: str = ""
    _signature: tuple[int, int] | None = None
    _checked_out: bool = False
    # Схема уже применена/проверена на этом соединении. Признак живёт на
    # объекте: переиспользованное из пула соединение не берёт глобальный
    # `_lock` и не делает `PRAGMA user_version` на каждый `connect()`.
    _schema_ready: bool = False

    def close(self) -> None:
        pool = self._pool
        if pool is None:
            super().close()
            return
        if not self._checked_out:
            # Повторный close уже возвращённого соединения — no-op: закрывать
            # его нельзя, в пуле на него может быть выдано другой операции.
            return
        try:
            if self.in_transaction:
                self.rollback()
        except sqlite3.Error:
            pool.discard(self)
            return
        pool.checkin(self)


class _ConnectionPool:
    """Ограниченный LRU-пул простаивающих соединений (по потоку и всего)."""

    def __init__(
        self,
        max_per_thread: int = _POOL_MAX_PER_THREAD,
        max_total: int = _POOL_MAX_TOTAL,
    ) -> None:
        self._lock = threading.RLock()
        self.max_per_thread = max_per_thread
        self.max_total = max_total
        # Ключ — (id потока, resolved путь): соединение принадлежит одному
        # потоку и не выдаётся другому, пока не будет закрыто.
        self._idle: "OrderedDict[tuple[int, str], _PooledConnection]" = OrderedDict()
        self._all: "weakref.WeakSet[_PooledConnection]" = weakref.WeakSet()
        self._open = 0

    def checkout(self, path: Path, key: str) -> _PooledConnection:
        thread_id = threading.get_ident()
        with self._lock:
            con = self._idle.pop((thread_id, key), None)
            if con is not None:
                con._checked_out = True
        if con is not None:
            signature = _file_signature(path)
            # Файл удалили/пересоздали (частая ситуация в тестах) — старое
            # соединение держит удалённый inode, его нельзя переиспользовать.
            if signature is not None and signature == con._signature:
                return con
            self.discard(con)
        return self._create(path, key)

    def _create(self, path: Path, key: str) -> _PooledConnection:
        con = sqlite3.connect(
            path, timeout=30, check_same_thread=False, factory=_PooledConnection
        )
        _configure(con)
        con._pool = self
        con._path_key = key
        con._signature = _file_signature(path)
        con._checked_out = True
        with self._lock:
            self._open += 1
            self._all.add(con)
            self._evict_global()
        return con

    def checkin(self, con: _PooledConnection) -> None:
        thread_id = threading.get_ident()
        with self._lock:
            con._checked_out = False
            key = (thread_id, con._path_key)
            self._idle[key] = con
            self._idle.move_to_end(key)
            self._evict_thread(thread_id)
            self._evict_global()

    def discard(self, con: _PooledConnection) -> None:
        with self._lock:
            for key, idle in list(self._idle.items()):
                if idle is con:
                    del self._idle[key]
            self._close_real(con)

    def _evict_thread(self, thread_id: int) -> None:
        keys = [key for key in self._idle if key[0] == thread_id]
        while len(keys) > self.max_per_thread:
            self._close_real(self._idle.pop(keys.pop(0)))

    def _evict_global(self) -> None:
        while self._open > self.max_total:
            try:
                _, con = self._idle.popitem(last=False)
            except KeyError:
                # Все соединения заняты: жёсткий дедлок хуже временного
                # превышения лимита, лишнее закроется при следующем возврате.
                return
            self._close_real(con)

    def _close_real(self, con: _PooledConnection) -> None:
        con._pool = None
        con._checked_out = False
        self._all.discard(con)
        try:
            con.close()
        except sqlite3.Error:
            pass
        with self._lock:
            self._open = max(0, self._open - 1)

    def reset(self) -> None:
        """Закрыть простаивающие соединения (для тестов и смены окружения)."""
        with self._lock:
            idle = list(self._idle.values())
            self._idle.clear()
            for con in list(self._all):
                # Занятые соединения не закрываем: они используются
                # вызывающим; просто отвязываем, чтобы close() был настоящим.
                con._pool = None
                con._checked_out = False
                self._all.discard(con)
            self._open = 0
            for con in idle:
                try:
                    con.close()
                except sqlite3.Error:
                    pass

    def stats(self) -> dict[str, int]:
        with self._lock:
            thread_id = threading.get_ident()
            return {
                "open": self._open,
                "idle": len(self._idle),
                "per_thread": sum(1 for key in self._idle if key[0] == thread_id),
            }


_pool = _ConnectionPool()


def reset_pool() -> None:
    _pool.reset()


def _cache_key(path: Path) -> str | None:
    # :memory: — отдельная БД на соединение, пул изменил бы семантику.
    if str(path) == ":memory:":
        return None
    return str(path.resolve())


def connect() -> sqlite3.Connection:
    path = db_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except FileExistsError:
        pass
    key = _cache_key(path)
    if key is None:
        con = sqlite3.connect(path, timeout=30, check_same_thread=False)
        _configure(con)
    else:
        con = _pool.checkout(path, key)
    _init_once(con, path)
    return con


def connect_writer(path: str | Path | None = None) -> sqlite3.Connection:
    """Отдельное соединение для фонового writer'а телеметрии.

    Не берётся из пула: writer живёт в собственном потоке, а его ``close()``
    должен быть настоящим. Настройки те же (WAL, ``synchronous=NORMAL``,
    ``busy_timeout``); ``journal_mode`` выставляется явно, потому что схема
    могла быть инициализирована другим соединением.
    """
    target = Path(path) if path is not None else db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(target, timeout=30, check_same_thread=False)
    _configure(con)
    try:
        con.execute("PRAGMA journal_mode=WAL")
    except sqlite3.DatabaseError:
        # Уже WAL или файл занят: busy_timeout и повторная попытка не нужны,
        # запись и так идёт через WAL-журнал проекта.
        pass
    _init_once(con, target)
    return con


def _init_once(con: sqlite3.Connection, path: Path) -> None:
    """Применить неприменённые миграции один раз на файл/соединение.

    Реестр (`storage.migrations`) хранит применённые версии в таблице
    `schema_migrations`, поэтому маркер переживает рестарт процесса и не
    путается при пересоздании файла. `PRAGMA user_version` поддерживается
    равным максимальной применённой версии для совместимости.

    Результат кешируется на объекте пулированного соединения: без этого
    каждое `connect()` брало глобальный `_lock` и читало реестр, что при
    300 потоках сериализовало вообще все чтения. Новый файл БД получает
    новое соединение (пул сверяет st_dev/st_ino и отбрасывает устаревшее),
    поэтому проверка не «залипает».
    """
    if getattr(con, "_schema_ready", False):
        return
    with _lock:
        if getattr(con, "_schema_ready", False):
            return
        migrations.apply_pending(con)
        try:
            con._schema_ready = True
        except AttributeError:
            # :memory: и writer-соединения создаются на один вызов.
            pass


def _ensure_column(con: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    cols = {row[1] for row in con.execute(f"PRAGMA table_info({table})")}
    if column not in cols:
        con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
        con.commit()


def _init(con: sqlite3.Connection) -> None:
    # CREATE IF NOT EXISTS идемпотентен и дешёв; вызывается один раз на файл БД
    # (см. _init_once), а не на каждое соединение.
    with _lock:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(SCHEMA)
        con.commit()
        _ensure_column(con, "connections", "auth_type", "TEXT DEFAULT 'manual'")
        _ensure_column(con, "connections", "expires_at", "TEXT DEFAULT ''")
        _ensure_column(con, "connections", "oauth_client_id", "TEXT DEFAULT ''")
        _ensure_column(con, "subscriptions", "pending_plan_code", "TEXT DEFAULT ''")
        _ensure_column(con, "subscriptions", "grace_until", "TEXT DEFAULT ''")
        _ensure_column(con, "users", "role", "TEXT DEFAULT 'user'")
        _ensure_column(con, "users", "password_hash", "TEXT DEFAULT ''")
        _ensure_column(con, "agent_tokens", "scope", "TEXT NOT NULL DEFAULT 'read_write'")
        # Ленивый импорт: billing.plans не зависит от storage на уровне модуля.
        from billing.plans import seed as _seed_plans

        _seed_plans(con)
        _seed_fixture_connections(con)


def _seed_fixture_connections(con: sqlite3.Connection) -> None:
    """Дев-фикстуры подключений (только пустая БД и явный opt-in)."""
    if os.environ.get("MAIS_MCP_SKIP_LEGACY") == "1":
        return
    if os.environ.get("MAIS_MCP_DEV_FIXTURES") != "1":
        return
    if con.execute("SELECT COUNT(*) FROM connections").fetchone()[0] != 0:
        return
    path = ROOT / "fixtures" / "demo_connections.json"
    if not path.is_file():
        return
    try:
        import json as _json

        data = _json.loads(path.read_text(encoding="utf-8"))
        for c in data.get("connections", []):
            con.execute(
                "INSERT OR IGNORE INTO connections(connection_id,source,owner,label,account_ref,site_id,token_ref,full_access)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (
                    c["connection_id"], c["source"], c["owner"], c.get("label", ""),
                    c.get("account_ref", ""), c.get("site_id"), c.get("token_ref", ""),
                    1 if c.get("full_access") else 0,
                ),
            )
        con.commit()
    except Exception:
        import logging
        logging.getLogger(__name__).warning("Failed to seed demo fixture connections", exc_info=True)


def _is_lock_error(exc: sqlite3.OperationalError) -> bool:
    """SQLITE_BUSY/LOCKED: statement не выполнен, повтор безопасен."""
    text = str(exc).lower()
    return "locked" in text or "busy" in text


# Критическая запись не должна падать из-за того, что батчевый writer
# телеметрии удерживает write-lock. busy_timeout ждёт 5 с, но при жёсткой
# конкуренции за handoff лока ожидающий может «проиграть» и получить
# SQLITE_BUSY; несколько повторов с backoff гарантируют прогресс.
_WRITE_RETRIES = 4
_WRITE_RETRY_SLEEP = 0.05

# Диагностика конкуренции за write-lock: сколько раз запись повторилась после
# SQLITE_BUSY/LOCKED. В C3 по этому счётчику решается, нужен ли wait=False.
_busy_lock = threading.Lock()
_busy_retries = 0


def _count_busy_retry() -> None:
    global _busy_retries
    with _busy_lock:
        _busy_retries += 1


def busy_retries() -> int:
    with _busy_lock:
        return _busy_retries


def reset_busy_retries() -> None:
    global _busy_retries
    with _busy_lock:
        _busy_retries = 0


@contextmanager
def write_transaction():
    """Одна write-транзакция: все writes внутри блока атомарны.

    ``BEGIN IMMEDIATE`` сразу берёт write-lock, поэтому конкурентные
    читатели-затем-писатели (проверка существующей строки + INSERT) не
    разрываются: второй писатель ждёт коммита первого и видит его результат.
    Исключение внутри блока откатывает всё, исключение пробрасывается дальше.

    Соединение берётся из пула и возвращается туда в ``finally``; открытая
    транзакция при возврате в пул откатывается (см. ``_PooledConnection``).
    """
    con = connect()
    try:
        for attempt in range(_WRITE_RETRIES):
            try:
                con.execute("BEGIN IMMEDIATE")
                break
            except sqlite3.OperationalError as exc:
                if not _is_lock_error(exc) or attempt == _WRITE_RETRIES - 1:
                    raise
                _count_busy_retry()
                time.sleep(_WRITE_RETRY_SLEEP * (2 ** attempt))
        yield con
        con.commit()
    except BaseException:
        try:
            con.rollback()
        except sqlite3.Error:
            pass
        raise
    finally:
        con.close()


def execute(sql: str, params: tuple = ()) -> int:
    """Выполнить один write и вернуть `rowcount` (число изменённых строк).

    Глобального lock нет: каждое соединение своё, а конкурентную запись
    сериализует SQLite через busy_timeout. Долгие write-операции обязаны
    сами открывать транзакцию (`BEGIN IMMEDIATE`).

    `SQLITE_BUSY/LOCKED` повторяется с backoff: statement гарантированно не
    выполнен, поэтому повтор не создаёт дублей и не ослабляет корректность.
    """
    con = connect()
    try:
        for attempt in range(_WRITE_RETRIES):
            try:
                cursor = con.execute(sql, params)
                con.commit()
                return cursor.rowcount
            except sqlite3.OperationalError as exc:
                if not _is_lock_error(exc) or attempt == _WRITE_RETRIES - 1:
                    raise
                try:
                    con.rollback()
                except sqlite3.Error:
                    pass
                _count_busy_retry()
                time.sleep(_WRITE_RETRY_SLEEP * (2 ** attempt))
        raise AssertionError("unreachable")
    finally:
        con.close()


def executemany(sql: str, rows: list[tuple]) -> None:
    con = connect()
    try:
        for attempt in range(_WRITE_RETRIES):
            try:
                con.executemany(sql, rows)
                con.commit()
                return
            except sqlite3.OperationalError as exc:
                if not _is_lock_error(exc) or attempt == _WRITE_RETRIES - 1:
                    raise
                try:
                    con.rollback()
                except sqlite3.Error:
                    pass
                time.sleep(_WRITE_RETRY_SLEEP * (2 ** attempt))
    finally:
        con.close()


def query(sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    con = connect()
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def query_one(sql: str, params: tuple = ()) -> sqlite3.Row | None:
    rows = query(sql, params)
    return rows[0] if rows else None
