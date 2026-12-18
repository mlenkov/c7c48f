#!/usr/bin/env python3
"""In-process нагрузочный стенд MAIS MCP.

Инструмент измерения, не изменение приложения: потоки вызывают
``mcp.handlers`` напрямую, без HTTP и без реальной сети. Каждый прогон по
умолчанию получает собственную временную SQLite-БД и удаляет её после себя;
``runs/`` и рабочая БД не затрагиваются.

Профиль нагрузки (``--mix``) — доли операций. Если сумма долей не равна 100,
они пропорционально нормализуются (а не отклоняются): например
``discovery=50,read=20`` превращается в 71.43% / 28.57%. Неизвестное имя
операции — ошибка.

Явный ``--db`` разрешён только для разработки. Путь обязан лежать внутри
системного temp-каталога; путь вне temp (включая ``runs/``) отклоняется, если
не передан ``--allow-real-db``. С ``--allow-real-db`` ответственность за
безопасность пути несёт вызывающий.

Перед измерением стенд выставляет фикстуры и щедрые квоты, чтобы baseline
измерял обработчики, а не исчерпание дневного лимита. Ошибки провайдера и
фасада считаются как ошибки по типу и не прерывают прогон.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from auth.secrets import generate_key  # noqa: E402
from auth.store import STORE  # noqa: E402
from mais_mcp import handlers  # noqa: E402
from mais_mcp.errors import ToolError  # noqa: E402
from storage import cabinet  # noqa: E402
from storage import db as db_module  # noqa: E402
from storage import writer as telemetry_writer  # noqa: E402

OPERATION_KINDS = ("discovery", "read", "status", "prepare")
DEFAULT_MIX = {"discovery": 70.0, "read": 20.0, "status": 5.0, "prepare": 5.0}
ACTION_READ = "direct.campaigns.list"
ACTION_CHANGE = "direct.campaigns.budget.set"
QUERIES = ("campaigns", "ads", "budget", "report", "keywords")
PERCENTILES = (("p50", 50), ("p95", 95), ("p99", 99), ("max", 100))

# Окружение прогона сохраняется и восстанавливается целиком.
ENV_KEYS = (
    "MAIS_MCP_DB_PATH",
    "MAIS_MCP_SKIP_LEGACY",
    "MAIS_MCP_PROVIDER_BACKEND",
    "MAIS_MCP_TOKEN_ENCRYPTION_KEY",
    "MAIS_MCP_LIVE_SOURCES",
    "MAIS_MCP_WRITE_ENABLED",
    "MAIS_MCP_BILLING_ENABLED",
    "MAIS_MCP_DAILY_REQUESTS",
    "MAIS_MCP_WEEKLY_REQUESTS",
    "MAIS_MCP_MONTHLY_REQUESTS",
    "MAIS_MCP_DAILY_UNITS_WORDSTAT",
    "MAIS_MCP_DAILY_COST_RUB",
    "MAIS_MCP_TELEMETRY_ASYNC",
)

# Щедрые квоты: baseline не должен упираться в дневной лимит одного owner.
_HIGH_LIMIT = "10000000"


def parse_mix(value: str | dict | None) -> dict[str, float]:
    """Разобрать и нормализовать профиль операций.

    Возвращает доли в процентах, сумма ровно 100. Сумма, отличная от 100,
    нормализуется пропорционально; нулевая или отрицательная сумма, пустой
    профиль и неизвестные имена операций отклоняются ``ValueError``.
    """
    if value is None:
        raw = dict(DEFAULT_MIX)
    elif isinstance(value, dict):
        raw = {str(k).strip().lower(): v for k, v in value.items()}
    else:
        raw = {}
        for chunk in str(value).split(","):
            chunk = chunk.strip()
            if not chunk:
                continue
            if "=" not in chunk:
                raise ValueError(f"Invalid mix entry: {chunk!r} (expected name=percent)")
            name, amount = chunk.split("=", 1)
            name = name.strip().lower()
            if name in raw:
                raise ValueError(f"Duplicate mix entry: {name}")
            try:
                raw[name] = float(amount)
            except ValueError as exc:
                raise ValueError(f"Invalid percentage for {name}: {amount!r}") from exc

    if not raw:
        raise ValueError("Mix must contain at least one operation")

    mix: dict[str, float] = {}
    for name, amount in raw.items():
        if name not in OPERATION_KINDS:
            raise ValueError(
                f"Unknown operation in mix: {name!r}; allowed: {', '.join(OPERATION_KINDS)}"
            )
        try:
            number = float(amount)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid percentage for {name}: {amount!r}") from exc
        if not math.isfinite(number) or number < 0:
            raise ValueError(f"Percentage for {name} must be a non-negative number")
        mix[name] = number

    total = sum(mix.values())
    if total <= 0:
        raise ValueError("Mix percentages must sum to a positive value")
    # Нулевые доли сохраняем: отчёт всегда содержит все типы операций.
    for name in OPERATION_KINDS:
        mix.setdefault(name, 0.0)
    return {name: value * 100.0 / total for name, value in mix.items()}


def _temp_root() -> Path:
    return Path(tempfile.gettempdir()).resolve()


def _validate_db_path(raw: str, allow_real_db: bool) -> Path:
    path = Path(raw).expanduser().resolve()
    in_temp = path.is_relative_to(_temp_root())
    in_runs = path.is_relative_to((ROOT / "runs").resolve())
    if not in_temp or in_runs:
        if not allow_real_db:
            raise ValueError(
                f"Refusing database outside the temp directory: {path}. "
                "Omit --db to use a temporary database, or pass --allow-real-db."
            )
    return path


def _apply_environment(db_path: Path) -> None:
    os.environ["MAIS_MCP_DB_PATH"] = str(db_path)
    os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
    os.environ["MAIS_MCP_PROVIDER_BACKEND"] = "fixture"
    os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
    os.environ["MAIS_MCP_LIVE_SOURCES"] = ""
    os.environ["MAIS_MCP_WRITE_ENABLED"] = "false"
    os.environ["MAIS_MCP_BILLING_ENABLED"] = "false"
    for name in (
        "MAIS_MCP_DAILY_REQUESTS",
        "MAIS_MCP_WEEKLY_REQUESTS",
        "MAIS_MCP_MONTHLY_REQUESTS",
        "MAIS_MCP_DAILY_UNITS_WORDSTAT",
    ):
        os.environ[name] = _HIGH_LIMIT
    os.environ["MAIS_MCP_DAILY_COST_RUB"] = "0"


def _prepare_owner(index: int) -> tuple[str, str, str]:
    """Создать owner, подключение direct, знание и intent для status."""
    owner = f"load-owner-{index}"
    # Пустой token: fixture-бэкенду он не нужен, а SecretStore не пишет файл
    # в реальный .secrets/ рабочего дерева.
    connection_id = cabinet.add_connection(
        owner, "direct", f"load-direct-{index}", {"login": owner, "token": ""}
    )
    for action_id in (ACTION_READ, ACTION_CHANGE):
        STORE.mark_knowledge(owner, action_id)
    intent = handlers.execute_action(
        {
            "action_id": ACTION_CHANGE,
            "mode": "prepare",
            "connection_id": connection_id,
            "input": {"campaign_id": 1000 + index, "daily_limit": 5000 + index},
            "idempotency_key": f"load-status-{index}",
        },
        {"owner": owner},
    )
    return owner, connection_id, intent["intent_id"]


def _pick(mix: dict[str, float], rng: random.Random) -> str:
    roll = rng.random() * 100.0
    for kind in OPERATION_KINDS:
        roll -= mix.get(kind, 0.0)
        if roll < 0:
            return kind
    # Погрешность округления: выбираем последнюю ненулевую операцию.
    for kind in reversed(OPERATION_KINDS):
        if mix.get(kind, 0.0) > 0:
            return kind
    raise ValueError("Mix has no operations")


def _error_type(exc: BaseException) -> str:
    if isinstance(exc, ToolError):
        return str(exc.code or "tool_error")
    return type(exc).__name__


class _OwnerWorker:
    """Состояние и операции одного смоделированного пользователя."""

    def __init__(self, index: int, owner: str, connection_id: str, intent_id: str,
                 mix: dict[str, float], seed: int | None, deadline_seconds: float,
                 think_seconds: float = 0.0):
        self.index = index
        self.owner = owner
        self.connection_id = connection_id
        self.intent_id = intent_id
        self.mix = mix
        self.rng = random.Random((seed if seed is not None else 0) + index * 1009)
        self.deadline_seconds = deadline_seconds
        self.think_seconds = max(float(think_seconds), 0.0)
        self.prepare_counter = 0
        self.samples: list[tuple[str, float, str | None]] = []
        self.start = 0.0
        self.end = 0.0
        self.fatal: str | None = None

    def _execute(self, kind: str) -> None:
        ctx = {"owner": self.owner}
        if kind == "discovery":
            handlers.search_actions(
                {"query": self.rng.choice(QUERIES), "limit": 20}, ctx
            )
            return
        if kind == "read":
            handlers.execute_action(
                {
                    "action_id": ACTION_READ,
                    "mode": "read",
                    "connection_id": self.connection_id,
                    "input": {
                        "FieldNames": ["Id", "Name", "Status"],
                        "Page": {"Limit": 20, "Offset": 0},
                    },
                },
                ctx,
            )
            return
        if kind == "status":
            handlers.execute_action(
                {
                    "action_id": ACTION_CHANGE,
                    "mode": "status",
                    "connection_id": self.connection_id,
                    "intent_id": self.intent_id,
                },
                ctx,
            )
            return
        self.prepare_counter += 1
        handlers.execute_action(
            {
                "action_id": ACTION_CHANGE,
                "mode": "prepare",
                "connection_id": self.connection_id,
                "input": {
                    "campaign_id": 1000 + self.index,
                    "daily_limit": 5000 + self.prepare_counter,
                },
                "idempotency_key": f"load-{self.index}-{self.prepare_counter}",
            },
            ctx,
        )

    def _run_phase(self, seconds: float, collect: bool) -> None:
        deadline = time.monotonic() + seconds
        while True:
            if time.monotonic() >= deadline:
                break
            kind = _pick(self.mix, self.rng)
            started = time.perf_counter()
            error: str | None = None
            try:
                self._execute(kind)
            except Exception as exc:  # ошибка операции не прерывает прогон
                error = _error_type(exc)
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            if collect:
                self.samples.append((kind, elapsed_ms, error))
            if self.think_seconds:
                # Пауза «пользователь думает»: без неё поток шлёт запросы
                # непрерывно и 300 потоков дают нереалистичный худший случай.
                time.sleep(self.think_seconds)

    def run(self, barrier: threading.Barrier, warmup: float) -> None:
        try:
            barrier.wait()
            if warmup > 0:
                self._run_phase(warmup, collect=False)
            self.start = time.monotonic()
            self._run_phase(self.deadline_seconds, collect=True)
            self.end = time.monotonic()
        except BaseException as exc:  # noqa: BLE001 - пробрасываем после join
            self.fatal = f"{type(exc).__name__}: {exc}"


def _percentile(values: list[float], percentile: int) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if percentile >= 100:
        return ordered[-1]
    rank = max(1, math.ceil(percentile / 100.0 * len(ordered)))
    return ordered[rank - 1]


def _latency_summary(values: list[float]) -> dict[str, float]:
    return {
        name: round(_percentile(values, pct), 3)
        for name, pct in PERCENTILES
    }


def _build_report(users: int, duration: float, warmup: float, mix: dict[str, float],
                  workers: list[_OwnerWorker]) -> dict:
    by_kind: dict[str, list[float]] = {kind: [] for kind in OPERATION_KINDS}
    counts = {kind: 0 for kind in OPERATION_KINDS}
    overall: list[float] = []
    errors = 0
    error_types: dict[str, int] = {}

    for worker in workers:
        for kind, latency_ms, error in worker.samples:
            counts[kind] = counts.get(kind, 0) + 1
            by_kind.setdefault(kind, []).append(latency_ms)
            overall.append(latency_ms)
            if error is not None:
                errors += 1
                error_types[error] = error_types.get(error, 0) + 1

    operations = sum(counts.values())
    starts = [worker.start for worker in workers if worker.start]
    ends = [worker.end for worker in workers if worker.end]
    elapsed = (max(ends) - min(starts)) if starts and ends else 0.0
    rps = operations / elapsed if elapsed > 0 else 0.0

    latency_ms = {
        kind: _latency_summary(by_kind.get(kind, [])) for kind in OPERATION_KINDS
    }
    latency_ms["overall"] = _latency_summary(overall)

    return {
        "users": users,
        "duration": float(duration),
        "warmup": float(warmup),
        "rps": round(rps, 3),
        "operations": operations,
        "operations_by_type": counts,
        "errors": errors,
        "error_types": dict(sorted(error_types.items())),
        "mix": {kind: round(mix.get(kind, 0.0), 2) for kind in OPERATION_KINDS},
        "latency_ms": latency_ms,
    }


def run_load_test(
    *,
    users: int = 25,
    duration: float = 10.0,
    warmup: float = 0.0,
    mix: str | dict | None = None,
    db: str | None = None,
    seed: int | None = None,
    allow_real_db: bool = False,
    think_ms: float = 0.0,
) -> dict:
    """Выполнить прогон и вернуть отчёт (словарь, пригодный для JSON).

    ``users`` — число одновременных потоков и owner'ов. ``duration`` и
    ``warmup`` — секунды (дробные допустимы). ``mix`` — см. :func:`parse_mix`.
    ``db`` — только для разработки; вне temp требуется ``allow_real_db``.
    """
    try:
        users = int(users)
        duration = float(duration)
        warmup = float(warmup)
    except (TypeError, ValueError) as exc:
        raise ValueError("users/duration/warmup must be numeric") from exc
    if users < 1:
        raise ValueError("users must be >= 1")
    if duration <= 0:
        raise ValueError("duration must be > 0")
    if warmup < 0:
        raise ValueError("warmup must be >= 0")
    think_ms = float(think_ms)
    if think_ms < 0:
        raise ValueError("think_ms must be >= 0")
    profile = parse_mix(mix)

    temporary: tempfile.TemporaryDirectory | None = None
    if db is not None:
        db_path = _validate_db_path(db, allow_real_db)
    else:
        temporary = tempfile.TemporaryDirectory(prefix="mais-mcp-load-")
        db_path = Path(temporary.name) / "load-test.sqlite3"
        # Временная директория обязана лежать в temp, иначе не измеряем.
        if not db_path.resolve().is_relative_to(_temp_root()):
            temporary.cleanup()
            raise RuntimeError(f"Temporary database escaped temp dir: {db_path}")

    previous_env = {key: os.environ.get(key) for key in ENV_KEYS}
    try:
        db_module.reset_pool()
        db_module.reset_busy_retries()
        _apply_environment(db_path)

        prepared = [_prepare_owner(index) for index in range(users)]
        barrier = threading.Barrier(users)
        workers = [
            _OwnerWorker(
                index, owner, connection_id, intent_id, profile, seed, duration,
                think_seconds=think_ms / 1000.0,
            )
            for index, (owner, connection_id, intent_id) in enumerate(prepared)
        ]
        threads = [
            threading.Thread(
                target=worker.run,
                args=(barrier, warmup),
                name=f"load-worker-{worker.index}",
                daemon=True,
            )
            for worker in workers
        ]
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + warmup + duration + 60.0
        for thread in threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        if any(thread.is_alive() for thread in threads):
            raise RuntimeError("Load test worker did not finish in time")
        fatal = [worker.fatal for worker in workers if worker.fatal]
        if fatal:
            raise RuntimeError(f"Load test worker failed: {fatal[0]}")

        # Телеметрия пишется батчами: без flush последняя пачка не попала бы
        # в БД и метрики/счётчики оказались бы заниженными.
        if not telemetry_writer.flush(timeout=30):
            raise RuntimeError("Telemetry writer did not flush in time")

        report = _build_report(users, duration, warmup, profile, workers)
        report["think_ms"] = think_ms
        report["db_busy_retries"] = db_module.busy_retries()
        report["telemetry"] = telemetry_writer.get_writer().stats()
        return report
    finally:
        telemetry_writer.shutdown()
        db_module.reset_pool()
        db_module.reset_busy_retries()
        for key, value in previous_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        if temporary is not None:
            temporary.cleanup()


def render_table(report: dict) -> str:
    """Человеко-читаемая таблица без имён owner'ов и секретов."""
    lines = [
        "MAIS MCP load test",
        (
            f"users={report['users']} duration={report['duration']:g}s "
            f"warmup={report.get('warmup', 0):g}s "
            f"mix=" + ",".join(
                f"{name}={report['mix'][name]:g}" for name in OPERATION_KINDS
            )
        ),
        (
            f"RPS: {report['rps']:.2f}  operations: {report['operations']}  "
            f"errors: {report['errors']}"
        ),
        "",
        f"{'operation':<12}{'count':>8}{'p50_ms':>10}{'p95_ms':>10}{'p99_ms':>10}{'max_ms':>10}",
    ]
    for kind in (*OPERATION_KINDS, "overall"):
        lat = report["latency_ms"][kind]
        count = (
            report["operations"] if kind == "overall"
            else report["operations_by_type"].get(kind, 0)
        )
        lines.append(
            f"{kind:<12}{count:>8}{lat['p50']:>10.2f}{lat['p95']:>10.2f}"
            f"{lat['p99']:>10.2f}{lat['max']:>10.2f}"
        )
    if report["error_types"]:
        lines.append("")
        lines.append(
            "errors by type: "
            + ", ".join(f"{name}={count}" for name, count in report["error_types"].items())
        )
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "In-process нагрузочный стенд MAIS MCP. По умолчанию использует "
            "временную БД; --db разрешён только для разработки."
        )
    )
    parser.add_argument("--users", type=int, default=25, help="одновременных owner'ов/потоков")
    parser.add_argument("--duration", type=float, default=10.0, help="секунд измерения")
    parser.add_argument("--warmup", type=float, default=0.0, help="секунд прогрева без учёта")
    parser.add_argument(
        "--mix",
        default="discovery=70,read=20,status=5,prepare=5",
        help="доли операций; сумма нормализуется к 100",
    )
    parser.add_argument("--json", action="store_true", help="вывести отчёт как JSON")
    parser.add_argument(
        "--db",
        default=None,
        help="явный путь SQLite (только для разработки; вне temp нужен --allow-real-db)",
    )
    parser.add_argument("--seed", type=int, default=None, help="seed выбора операций")
    parser.add_argument(
        "--think-ms", type=float, default=0.0,
        help="пауза м��жду операциями одного пользователя, мс (модель реальных людей)",
    )
    parser.add_argument(
        "--allow-real-db",
        action="store_true",
        help="разрешить --db вне temp-каталога (опасно: реальные данные)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        report = run_load_test(
            users=args.users,
            duration=args.duration,
            warmup=args.warmup,
            mix=args.mix,
            db=args.db,
            seed=args.seed,
            think_ms=args.think_ms,
            allow_real_db=args.allow_real_db,
        )
    except (ValueError, RuntimeError) as exc:
        print(f"load_test: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(render_table(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
