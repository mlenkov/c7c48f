"""Retention: удаление устаревших строк SQLite по TTL.

Модуль обслуживает восемь групп, каждая со своим сроком. Сроки настраиваются
переменными окружения (читаются на каждый вызов, поэтому изменение не требует
рестарта):

* ``MAIS_MCP_RETENTION_OAUTH_STATES_MINUTES`` — ``oauth_states`` (15 минут);
* ``MAIS_MCP_RETENTION_OAUTH_CODES_MINUTES`` — ``oauth_codes`` (15 минут);
* ``MAIS_MCP_RETENTION_PENDING_CALLIBRI_MINUTES`` — ``pending_callibri``
  (60 минут). После удаления строки удаляется её зашифрованный секрет
  ``.secrets/<token_ref>.enc``;
* ``knowledge_grants`` — все строки с ``expires_at < now`` (TTL задаётся при
  выдаче знания, отдельного срока нет);
* ``MAIS_MCP_RETENTION_INTENTS_DAYS`` — ``intents`` в терминальном статусе
  (90 дней) и истёкшие ``prepared``/``confirmed`` (``expires_at < now``);
* ``MAIS_MCP_RETENTION_AGENT_TOKENS_DAYS`` — ``agent_tokens`` с истёкшим
  ``expires_at`` или отозванные (``revoked_at``) старше N дней (90 дней);

* ``MAIS_MCP_RETENTION_IDEMPOTENCY_DAYS`` — ``idempotency`` (90 дней). У
  таблицы нет собственного времени, поэтому возраст берётся у связанного
  intent'а по ``created_at``;
* ``MAIS_MCP_RETENTION_AUDIT_DAYS`` — ``audit_events`` (180 дней);
* ``MAIS_MCP_RETENTION_USAGE_DAYS`` — ``usage_events`` (400 дней). Агрегаты
  ``usage_rollups`` не трогаются: лимиты читают их, а не историю;
* ``MAIS_MCP_RETENTION_NOTIFICATIONS_DAYS`` — прочитанные ``notifications``
  (90 дней с момента прочтения, ``read_at``).

``prune()`` — единственная точка удаления; ``dry_run=True`` считает те же
строки, но ничего не меняет. Все удаления идут одной write-транзакцией, а
файлы секретов удаляются только после успешного коммита.

``start_retention_job()`` — необязательная обвязка для процесса: создаёт
:class:`jobs.IntervalJob` и запускает поток только при
``MAIS_MCP_JOBS_ENABLED``. Импорт модуля ничего не запускает; в production
штатный путь — systemd-таймер ``deploy/mais-mcp-retention.timer`` с CLI
``python -m retention``.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import jobs
from jobs import IntervalJob
from storage import db

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent
SECRETS_DIR = ROOT / ".secrets"

DEFAULT_INTERVAL_HOURS = 24.0

# Терминальные статусы intent'а: операция завершена и дальше не меняется.
# Код сейчас выставляет `executed` и `unknown`; `failed`/`canceled` зарезервированы
# публичным контрактом и не должны задерживать retention, если появятся.
TERMINAL_INTENT_STATUSES: tuple[str, ...] = (
    "executed",
    "failed",
    "canceled",
    "unknown",
)

# token_ref — идентификатор, а не путь: запрещаем разделители и `..`, чтобы
# строка из БД не могла удалить файл за пределами `.secrets`.
_SAFE_TOKEN_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def _env_int(name: str, default: int) -> int:
    """Целое из окружения; пустое/некорректное значение — default."""
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip())
    except ValueError:
        log.warning("retention: %s is not an integer, using %s", name, default)
        return default
    if value <= 0:
        log.warning("retention: %s must be positive, using %s", name, default)
        return default
    return value


def _iso(moment: datetime) -> str:
    """UTC ISO 8601 с секундами и `Z` — формат всех временных колонок проекта."""
    return (
        moment.astimezone(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _normalize_now(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        # Наивное время трактуем как UTC: другие колонки проекта тоже UTC.
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _cutoff(now: datetime, *, minutes: int = 0, days: int = 0) -> str:
    return _iso(now - timedelta(minutes=minutes, days=days))


def _groups(now: datetime) -> list[tuple[str, str, str, tuple[Any, ...]]]:
    """Группы в порядке удаления: зависимые таблицы раньше владельцев.

    ``idempotency`` удаляется до ``intents``: после удаления intent'а подзапрос
    уже не найдёт возраст, и строки-ключи остались бы навсегда.
    """
    oauth_cutoff = _cutoff(
        now,
        minutes=_env_int("MAIS_MCP_RETENTION_OAUTH_STATES_MINUTES", 15),
    )
    oauth_codes_cutoff = _cutoff(
        now,
        minutes=_env_int("MAIS_MCP_RETENTION_OAUTH_CODES_MINUTES", 15),
    )
    pending_cutoff = _cutoff(
        now,
        minutes=_env_int("MAIS_MCP_RETENTION_PENDING_CALLIBRI_MINUTES", 60),
    )
    intents_cutoff = _cutoff(
        now, days=_env_int("MAIS_MCP_RETENTION_INTENTS_DAYS", 90)
    )
    idempotency_cutoff = _cutoff(
        now, days=_env_int("MAIS_MCP_RETENTION_IDEMPOTENCY_DAYS", 90)
    )
    audit_cutoff = _cutoff(
        now, days=_env_int("MAIS_MCP_RETENTION_AUDIT_DAYS", 180)
    )
    usage_cutoff = _cutoff(
        now, days=_env_int("MAIS_MCP_RETENTION_USAGE_DAYS", 400)
    )
    notifications_cutoff = _cutoff(
        now, days=_env_int("MAIS_MCP_RETENTION_NOTIFICATIONS_DAYS", 90)
    )
    agent_tokens_cutoff = _cutoff(
        now, days=_env_int("MAIS_MCP_RETENTION_AGENT_TOKENS_DAYS", 90)
    )

    placeholders = ",".join("?" for _ in TERMINAL_INTENT_STATUSES)
    now_iso = _iso(now)
    return [
        (
            "oauth_states",
            "oauth_states",
            "created_at < ?",
            (oauth_cutoff,),
        ),
        (
            "oauth_codes",
            "oauth_codes",
            "created_at < ?",
            (oauth_codes_cutoff,),
        ),
        (
            "pending_callibri",
            "pending_callibri",
            "created_at < ?",
            (pending_cutoff,),
        ),
        (
            "knowledge_grants",
            "knowledge_grants",
            "expires_at < ?",
            (now_iso,),
        ),
        (
            "idempotency",
            "idempotency",
            "intent_id IN (SELECT intent_id FROM intents"
            " WHERE COALESCE(NULLIF(created_at,''), NULLIF(updated_at,'')) < ?)"
            " OR intent_id IN (SELECT intent_id FROM intents"
            " WHERE status IN ('prepared','confirmed') AND expires_at IS NOT NULL AND expires_at != '' AND expires_at < ?)",
            (idempotency_cutoff, now_iso),
        ),
        (
            "intents",
            "intents",
            f"(status IN ({placeholders})"
            " AND COALESCE(NULLIF(updated_at,''), NULLIF(created_at,'')) < ?)"
            " OR (status IN ('prepared','confirmed') AND expires_at IS NOT NULL AND expires_at != '' AND expires_at < ?)",
            (*TERMINAL_INTENT_STATUSES, intents_cutoff, now_iso),
        ),
        (
            "audit_events",
            "audit_events",
            "at < ?",
            (audit_cutoff,),
        ),
        (
            "usage_events",
            "usage_events",
            "at < ?",
            (usage_cutoff,),
        ),
        (
            "notifications",
            "notifications",
            "read_at IS NOT NULL AND read_at < ?",
            (notifications_cutoff,),
        ),
        (
            "agent_tokens",
            "agent_tokens",
            "(revoked_at IS NOT NULL AND revoked_at != '' AND revoked_at < ?)" 
            " OR (expires_at IS NOT NULL AND expires_at != '' AND expires_at < ?)",
            (agent_tokens_cutoff, agent_tokens_cutoff),
        ),
    ]


def _secret_path(token_ref: str) -> Path | None:
    """Путь `.secrets/<token_ref>.enc` или `None` для небезопасного ref."""
    ref = str(token_ref or "")
    if not _SAFE_TOKEN_REF.fullmatch(ref) or ".." in ref:
        return None
    return SECRETS_DIR / f"{ref}.enc"


def _pending_secret_refs(con, where: str, params: tuple[Any, ...]) -> list[str]:
    rows = con.execute(
        f"SELECT token_ref FROM pending_callibri WHERE {where}", params
    ).fetchall()
    return [str(row[0]) for row in rows if row[0]]


def _remove_secret(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        # Строка уже удалена; файл мог остаться из-за прав. Не валим job:
        # повторная уборка безопасна, а в лог не пишем путь (идентификатор).
        log.warning("retention: could not remove a pending Callibri secret file")


def prune(
    now: datetime | None = None,
    dry_run: bool = False,
) -> dict[str, int]:
    """Удалить строки старше TTL; вернуть число затронутых строк по группам.

    ``dry_run=True`` возвращает те же счётчики, но не удаляет ни строк, ни
    файлов секретов. Все реальные удаления выполняются одной транзакцией:
    частичного применения группы не бывает.
    """
    moment = _normalize_now(now)
    groups = _groups(moment)
    result: dict[str, int] = {}

    if dry_run:
        con = db.connect()
        try:
            for key, table, where, params in groups:
                row = con.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE {where}", params
                ).fetchone()
                result[key] = int(row[0]) if row is not None else 0
        finally:
            con.close()
        return result

    secret_refs: list[str] = []
    with db.write_transaction() as con:
        for key, _table, where, params in groups:
            if key == "pending_callibri":
                secret_refs = _pending_secret_refs(con, where, params)
            cursor = con.execute(f"DELETE FROM {_table} WHERE {where}", params)
            result[key] = max(int(cursor.rowcount), 0)

    # Только после успешного коммита: строка удалена, секрет больше не нужен.
    for token_ref in secret_refs:
        path = _secret_path(token_ref)
        if path is not None:
            _remove_secret(path)
    return result


def start_retention_job(
    interval_hours: float = DEFAULT_INTERVAL_HOURS,
    *,
    clock: Any = None,
    stop_event: Any = None,
) -> IntervalJob:
    """Создать периодический prune и запустить его, если включён флаг задач.

    ``IntervalJob`` создаётся всегда, но поток стартует только при
    ``MAIS_MCP_JOBS_ENABLED``: выключенный флаг гарантированно не меняет
    поведение процесса (``job.thread is None``). Вызов из импорта не делается —
    функцию запускает приложение или тест.
    """
    interval = float(interval_hours) * 3600.0
    job = IntervalJob(
        "retention",
        interval,
        lambda: prune(),
        clock=clock or time.monotonic,
        stop_event=stop_event,
    )
    if jobs.jobs_enabled():
        job.start()
    return job


def _format_text(counts: dict[str, int], dry_run: bool) -> str:
    prefix = "would delete" if dry_run else "deleted"
    lines = [f"{prefix} {key}: {value}" for key, value in counts.items()]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="retention",
        description="Удалить устаревшие строки MAIS MCP по TTL.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="только посчитать строки, ничего не удалять",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="вывести счётчики в JSON",
    )
    args = parser.parse_args(argv)

    counts = prune(dry_run=args.dry_run)
    if args.json:
        print(json.dumps(counts, ensure_ascii=False, sort_keys=True))
    else:
        print(_format_text(counts, args.dry_run))
    return 0


if __name__ == "__main__":
    sys.exit(main())
