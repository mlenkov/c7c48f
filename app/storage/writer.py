"""Батчевый writer телеметрии: group commit поверх одного SQLite-соединения.

Телеметрия (``usage_events``/``usage_rollups`` и ``audit_events``) пишется на
каждый вызов MCP. При 300 одновременных потоках каждый вызов открывал
собственную ``BEGIN IMMEDIATE``-транзакцию, и SQLite сериализовал писателей:
потоки простаивали в busy-loop, p99 latency росла до секунд.

Здесь один фоновый поток владеет отдельным соединением (WAL,
``synchronous=NORMAL``, ``busy_timeout``) и выполняет пачку переданных
функций в одной транзакции: до ``batch_size`` элементов или не дольше
``linger`` секунд после первого. Коммитов становится во столько раз меньше,
во сколько элементов в пачке, а конкуренция за write-lock исчезает.

Контракт:

- ``submit(fn, *, wait=False)`` — поставить ``fn(con)`` в очередь. При
  ``wait=True`` дождаться коммита и вернуть Future с результатом; при
  ``wait=False`` вернуть Future сразу. ``wait=True`` используется
  телеметрией: вызывающий код (и тесты) ожидает read-after-write, а бонус
  group commit сохраняется.
- ``submit_many(fns, *, wait=False)`` — поставить весь список одним
  queue-item: writer выполняет все ``fn`` в одной паре BEGIN/COMMIT и
  возвращает Future на каждую функцию в порядке ``fns``. Пустой список —
  no-op без коммита. ``wait=True`` дожидается коммита, но не пробрасывает
  исключения отдельных элементов: они остаются в соответствующих Future.
  На успешном пути список атомарен (одна транзакция). Если транзакция
  падает, она откатывается целиком и элементы повторяются по одному:
  успешные получают результат, ошибочный Future — исключение. Тот же
  fallback действует для inline-пути (переполнение/остановленный writer),
  где список сначала выполняется одной транзакцией.
- ``flush(timeout=5)`` — дождаться, пока все принятые элементы закоммичены.
- ``stop()`` — дослать очередь, остановить поток и закрыть соединение.
- ``stats()`` — счётчики для диагностики и нагрузочного стенда.

Переполнение очереди не теряет событие: ``fn`` выполняется синхронно в
вызывающем потоке (fallback) и учитывается в ``overflow``. Для
``submit_many`` счётчики ``enqueued``/``overflow``/``items``/``errors``
считаются по функциям, а ``batches`` — по группам/queue-item'ам.

Ошибка в пачке откатывает всю транзакцию и повторяет элементы по одному,
поэтому успешные события не теряются, а ошибочный Future получает
исключение. В лог пишется только тип исключения: значения и тексты ошибок
могут содержать пользовательские данные.

Долговечность: WAL + ``synchronous=NORMAL`` — как и у синхронной записи
проекта. При штатном завершении ``flush``/``stop`` (в т.ч. ``atexit``)
гарантируют коммит всех принятых событий; ``kill -9`` может потерять
последнюю незакоммиченную пачку.
"""

from __future__ import annotations

import atexit
import logging
import os
import queue
import sqlite3
import threading
import time
from concurrent.futures import Future
from pathlib import Path
from typing import Any, Callable

from storage import db

log = logging.getLogger(__name__)

# Флаг выключает асинхронный конвейер и возвращает прежнюю синхронную запись
# (отладка, точечные тесты). Значение читается на каждый вызов, чтобы тесты
# могли переключать режим без перезапуска процесса.
ASYNC_FLAG = "MAIS_MCP_TELEMETRY_ASYNC"

DEFAULT_QUEUE_SIZE = 10_000
DEFAULT_BATCH_SIZE = 200
# Максимальное ожидание «попутчиков» после первого элемента пачки. Не 5 мс:
# телеметрия ждёт Future (wait=True), и в закрытом контуре длинный linger
# прямо добавляет задержку к каждому вызову. 0.5 мс хватает, чтобы пачка
# набирала несколько событий и амортизировать BEGIN/COMMIT.
DEFAULT_LINGER = 0.0005
DEFAULT_WAIT_TIMEOUT = 30.0
DEFAULT_FLUSH_TIMEOUT = 5.0

_Item = tuple[Callable[[sqlite3.Connection], Any], Future]
# Один queue-item — группа функций с отдельными Future. submit() кладёт
# группу из одного элемента, submit_many() — весь список: writer не разрывает
# группу между транзакциями.
_Group = tuple[_Item, ...]
_STOP = object()


def telemetry_async() -> bool:
    """Включён ли асинхронный writer (``MAIS_MCP_TELEMETRY_ASYNC``, default 1)."""
    raw = str(os.environ.get(ASYNC_FLAG, "1")).strip().lower()
    return raw not in ("0", "false", "no", "off")


class Writer:
    """Один поток и одно соединение на пачки телеметрических транзакций."""

    def __init__(
        self,
        *,
        path: str | Path | None = None,
        queue_size: int | None = None,
        batch_size: int | None = None,
        linger: float | None = None,
        wait_timeout: float | None = None,
    ) -> None:
        queue_size = DEFAULT_QUEUE_SIZE if queue_size is None else queue_size
        batch_size = DEFAULT_BATCH_SIZE if batch_size is None else batch_size
        linger = DEFAULT_LINGER if linger is None else linger
        wait_timeout = DEFAULT_WAIT_TIMEOUT if wait_timeout is None else wait_timeout
        if queue_size < 1 or batch_size < 1:
            raise ValueError("queue_size and batch_size must be >= 1")
        self.path = str(path if path is not None else db.db_path())
        self.queue_size = int(queue_size)
        self.batch_size = int(batch_size)
        self.linger = max(float(linger), 0.0)
        self.wait_timeout = float(wait_timeout)

        self._queue: queue.Queue = queue.Queue(maxsize=self.queue_size)
        self._cond = threading.Condition()
        self._pending = 0
        self._stats = {
            "enqueued": 0,
            "batches": 0,
            "commits": 0,
            "items": 0,
            "errors": 0,
            "overflow": 0,
            "batch_errors": 0,
            # Диагностика стоимости пачки: где writer проводит время.
            "begin_ms": 0.0,
            "fn_ms": 0.0,
            "commit_ms": 0.0,
            "max_batch_ms": 0.0,
        }
        self._state_lock = threading.RLock()
        self._accepting = True
        self._thread: threading.Thread | None = None
        self._con: sqlite3.Connection | None = None

    # --- публичный API -------------------------------------------------

    def submit(
        self,
        fn: Callable[[sqlite3.Connection], Any],
        *,
        wait: bool = False,
    ) -> Future:
        """Поставить ``fn(con)`` в очередь; вернуть Future с результатом.

        ``wait=True`` ждёт коммита пачки (read-after-write виден вызывающему).
        Переполнение очереди или остановленный writer выполняют ``fn``
        синхронно в текущем потоке: событие не теряется.
        """
        future: Future = Future()
        self._add_pending()
        if not self._accepting:
            self._run_inline(fn, future)
            self._finish_pending()
            if wait:
                future.result()
            return future
        try:
            self._ensure_started()
            self._queue.put_nowait(((fn, future),))
        except queue.Full:
            self._count("overflow")
            self._run_inline(fn, future)
            self._finish_pending()
            if wait:
                future.result()
            return future
        except BaseException as exc:
            if not isinstance(exc, Exception):
                # KeyboardInterrupt/SystemExit не превращаем в запись в БД.
                self._finish_pending()
                raise
            # Соединение writer'а не открылось: не теряем событие.
            log.error("telemetry writer unavailable: %s", type(exc).__name__)
            self._count("overflow")
            self._run_inline(fn, future)
            self._finish_pending()
            if wait:
                future.result()
            return future
        self._count("enqueued")
        if wait:
            future.result(timeout=self.wait_timeout)
        return future

    def submit_many(
        self,
        fns: list[Callable[[sqlite3.Connection], Any]],
        *,
        wait: bool = False,
    ) -> list[Future]:
        """Поставить список функций одним queue-item и одной транзакцией.

        Возвращает Future на каждую функцию в порядке ``fns``. Пустой список
        возвращает ``[]`` и не создаёт коммита. ``wait=True`` дожидается
        коммита, но не пробрасывает исключения отдельных элементов: они
        остаются в соответствующих Future (иначе одна плохая функция не
        позволила бы получить остальные результаты).

        Успешный путь атомарен: все функции списка выполняются внутри одной
        пары BEGIN/COMMIT. При ошибке транзакция откатывается целиком и
        элементы повторяются по одному (как в ``submit``), поэтому успешные
        получают результат, а ошибочный Future — исключение. Переполнение
        очереди или остановленный writer выполняют список inline также одной
        транзакцией, с тем же поведением при ошибке.
        """
        items: list[_Item] = [(fn, Future()) for fn in fns]
        if not items:
            return []
        group: _Group = tuple(items)
        self._add_pending(len(items))

        inline = False
        if not self._accepting:
            inline = True
        else:
            try:
                self._ensure_started()
                self._queue.put_nowait(group)
            except queue.Full:
                self._count("overflow", len(items))
                inline = True
            except BaseException as exc:
                if not isinstance(exc, Exception):
                    # KeyboardInterrupt/SystemExit не превращаем в запись в БД.
                    self._finish_pending(len(items))
                    raise
                # Соединение writer'а не открылось: не теряем события.
                log.error("telemetry writer unavailable: %s", type(exc).__name__)
                self._count("overflow", len(items))
                inline = True

        if inline:
            self._run_inline_group(items)
        else:
            self._count("enqueued", len(items))

        futures = [future for _fn, future in items]
        if wait:
            for future in futures:
                # exception() ждёт завершения и возвращает исключение, не
                # пробрасывая его: ошибки элементов доступны через Future.
                future.exception(timeout=self.wait_timeout)
        return futures

    def flush(self, timeout: float = DEFAULT_FLUSH_TIMEOUT) -> bool:
        """Дождаться коммита всех принятых элементов.

        Возвращает ``True``, если очередь и текущая пачка опустели; ``False``
        при таймауте (элементы при этом не отменяются).
        """
        deadline = time.monotonic() + max(float(timeout), 0.0)
        with self._cond:
            while self._pending:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(remaining)
        return True

    def stop(self, timeout: float = DEFAULT_FLUSH_TIMEOUT) -> None:
        """Дослать очередь, остановить поток и закрыть соединение."""
        with self._state_lock:
            if not self._accepting and self._thread is None:
                return
            self._accepting = False
            thread = self._thread
        self.flush(timeout)
        if thread is not None and thread.is_alive():
            try:
                self._queue.put(_STOP, timeout=timeout)
            except queue.Full:  # pragma: no cover - writer обязан досасывать
                thread.join(timeout)
            thread.join(timeout)
            if thread.is_alive():  # pragma: no cover - защита от зависания
                log.error("telemetry writer did not stop in time")
        with self._state_lock:
            # Если поток не успел остановиться, оставляем ссылки: новый
            # submit уйдёт в синхронный fallback (см. `_accepting`), а не
            # создаст второй writer поверх того же соединения.
            if thread is None or not thread.is_alive():
                self._thread = None
                self._con = None

    def stats(self) -> dict[str, Any]:
        """Снимок счётчиков и состояния очереди (без данных пользователей)."""
        with self._cond:
            pending = self._pending
            counters = dict(self._stats)
        with self._state_lock:
            running = bool(self._thread and self._thread.is_alive())
        counters.update(
            {
                "pending": pending,
                "queue_size": self._queue.qsize(),
                "max_queue": self.queue_size,
                "batch_size": self.batch_size,
                "running": running,
            }
        )
        return counters

    # --- внутреннее ----------------------------------------------------

    def _count(self, name: str, amount: int = 1) -> None:
        with self._cond:
            self._stats[name] = self._stats.get(name, 0) + amount

    def _add_pending(self, amount: int = 1) -> None:
        with self._cond:
            self._pending += amount

    def _finish_pending(self, amount: int = 1) -> None:
        with self._cond:
            self._pending = max(0, self._pending - amount)
            self._cond.notify_all()

    def _ensure_started(self) -> None:
        with self._state_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            if self._con is not None:
                try:
                    self._con.close()
                except sqlite3.Error:
                    pass
                self._con = None
            # Соединение открывается в вызывающем потоке: ошибка открытия
            # должна быть видна submit и уйти в синхронный fallback, а не
            # подвесить Future в очереди.
            con = db.connect_writer(self.path)
            self._con = con
            self._thread = threading.Thread(
                target=self._loop,
                args=(con,),
                name="mais-mcp-telemetry-writer",
                daemon=True,
            )
            self._thread.start()

    def _commit(self, con: sqlite3.Connection) -> None:
        """Одна точка коммита: тесты подменяют метод, чтобы считать коммиты."""
        con.commit()
        self._count("commits")

    def _loop(self, con: sqlite3.Connection) -> None:
        try:
            while True:
                item = self._queue.get()
                if item is _STOP:
                    break
                batch: list[_Group] = [item]
                stop_after = False
                deadline = time.monotonic() + self.linger
                while len(batch) < self.batch_size:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    try:
                        nxt = self._queue.get(timeout=remaining)
                    except queue.Empty:
                        break
                    if nxt is _STOP:
                        stop_after = True
                        break
                    batch.append(nxt)
                self._run_batch(con, batch)
                if stop_after:
                    break
        except BaseException as exc:  # pragma: no cover - фатальный сбой потока
            log.error("telemetry writer stopped: %s", type(exc).__name__)
            self._fail_pending(exc)
        finally:
            try:
                con.close()
            except sqlite3.Error:
                pass
            with self._state_lock:
                self._con = None
            # Элементы, попавшие в очередь после STOP, не должны висеть.
            self._fail_pending(RuntimeError("telemetry writer stopped"))

    def _run_batch(self, con: sqlite3.Connection, batch: list[_Group]) -> None:
        self._count("batches")
        # Группа (submit_many) — единица неделимости: flatten'им её в общий
        # список, чтобы все элементы списка попали в ту же транзакцию.
        tasks: list[_Item] = [item for group in batch for item in group]
        started = time.monotonic()
        begin_ms = fn_ms = commit_ms = 0.0
        try:
            t0 = time.monotonic()
            con.execute("BEGIN IMMEDIATE")
            begin_ms = (time.monotonic() - t0) * 1000.0
            try:
                t0 = time.monotonic()
                values = [fn(con) for fn, _future in tasks]
                fn_ms = (time.monotonic() - t0) * 1000.0
            except BaseException:
                con.rollback()
                raise
            t0 = time.monotonic()
            self._commit(con)
            commit_ms = (time.monotonic() - t0) * 1000.0
        except BaseException as exc:
            self._count("batch_errors")
            # Значения/сообщения ошибок могут содержать данные — только тип.
            log.warning(
                "telemetry batch rolled back (%d items): %s",
                len(tasks),
                type(exc).__name__,
            )
            self._retry_individually(con, tasks)
            return
        self._add_timing(started, begin_ms, fn_ms, commit_ms)
        for (_fn, future), value in zip(tasks, values):
            future.set_result(value)
            self._count("items")
            self._finish_pending()

    def _add_timing(
        self, started: float, begin_ms: float, fn_ms: float, commit_ms: float
    ) -> None:
        total_ms = (time.monotonic() - started) * 1000.0
        with self._cond:
            self._stats["begin_ms"] += begin_ms
            self._stats["fn_ms"] += fn_ms
            self._stats["commit_ms"] += commit_ms
            self._stats["max_batch_ms"] = max(self._stats["max_batch_ms"], total_ms)

    def _retry_individually(self, con: sqlite3.Connection, batch: list[_Item]) -> None:
        """После отката пачки выполнить элементы по одному.

        Успешные коммитятся независимо, ошибочный Future получает исключение:
        один плохой элемент не теряет остальные события.
        """
        for fn, future in batch:
            try:
                con.execute("BEGIN IMMEDIATE")
                try:
                    value = fn(con)
                except BaseException:
                    con.rollback()
                    raise
                self._commit(con)
            except BaseException as exc:
                self._count("errors")
                log.warning("telemetry item failed: %s", type(exc).__name__)
                future.set_exception(exc)
            else:
                future.set_result(value)
                self._count("items")
            finally:
                self._finish_pending()

    def _run_inline(self, fn: Callable[[sqlite3.Connection], Any], future: Future) -> None:
        """Fallback: выполнить функцию синхронно в вызывающем потоке."""
        con: sqlite3.Connection | None = None
        try:
            con = db.connect()
            con.execute("BEGIN IMMEDIATE")
            try:
                value = fn(con)
            except BaseException:
                con.rollback()
                raise
            self._commit(con)
        except BaseException as exc:
            self._count("errors")
            log.warning("telemetry inline write failed: %s", type(exc).__name__)
            future.set_exception(exc)
        else:
            future.set_result(value)
            self._count("items")
        finally:
            if con is not None:
                con.close()

    def _run_inline_group(self, items: list[_Item]) -> None:
        """Fallback для списка: одна транзакция, при сбое — повтор по одному.

        Успешный путь не разбивает список на отдельные транзакции. Если
        транзакция падает, rollback и повтор по одному сохраняют успешные
        элементы; ошибочный Future получает исключение.
        """
        con: sqlite3.Connection | None = None
        try:
            con = db.connect()
            con.execute("BEGIN IMMEDIATE")
            try:
                values = [fn(con) for fn, _future in items]
            except BaseException:
                con.rollback()
                raise
            self._commit(con)
        except BaseException as exc:
            if con is None:
                log.warning(
                    "telemetry inline batch failed (%d items): %s",
                    len(items),
                    type(exc).__name__,
                )
                for _fn, future in items:
                    self._count("errors")
                    future.set_exception(exc)
                    self._finish_pending()
                return
            log.warning(
                "telemetry inline batch rolled back (%d items): %s",
                len(items),
                type(exc).__name__,
            )
            self._retry_individually(con, items)
        else:
            for (_fn, future), value in zip(items, values):
                future.set_result(value)
                self._count("items")
                self._finish_pending()
        finally:
            if con is not None:
                con.close()

    def _fail_pending(self, exc: BaseException) -> None:
        while True:
            try:
                group = self._queue.get_nowait()
            except queue.Empty:
                return
            if group is _STOP:
                continue
            for _fn, future in group:
                if not future.done():
                    future.set_exception(exc)
                self._finish_pending()


# --- общий экземпляр процесса -----------------------------------------

_instance: Writer | None = None
_instance_lock = threading.RLock()


def get_writer() -> Writer:
    """Writer текущего процесса, привязанный к актуальному пути БД.

    Тесты (и нагрузочный стенд) переключают ``MAIS_MCP_DB_PATH``: при смене
    пути старый writer досылает очередь, останавливается и создаётся новый.
    """
    global _instance
    with _instance_lock:
        path = str(db.db_path())
        if _instance is not None and _instance.path == path:
            return _instance
        old, _instance = _instance, None
        if old is not None:
            old.stop()
        _instance = Writer(path=path)
        return _instance


def flush(timeout: float = DEFAULT_FLUSH_TIMEOUT) -> bool:
    """Дослать телеметрию текущего writer'а (no-op, если он не создан)."""
    with _instance_lock:
        writer = _instance
    return writer.flush(timeout) if writer is not None else True


def shutdown(timeout: float = DEFAULT_FLUSH_TIMEOUT) -> None:
    """Остановить общий writer; регистрируется в ``atexit``."""
    global _instance
    with _instance_lock:
        writer, _instance = _instance, None
    if writer is not None:
        writer.stop(timeout)


atexit.register(shutdown)
