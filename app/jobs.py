"""Периодические задачи MAIS MCP: один поток-демон на job, без наложения.

Это библиотека, а не самозапускающийся компонент. Флаг
`MAIS_MCP_JOBS_ENABLED` (по умолчанию `false`) читает `jobs_enabled()`, но
модуль ничего не стартует сам и не регистрирует `atexit`: остановку делает
тот код, который вызвал `start()`. Так выключенный флаг гарантированно не
меняет поведение процесса.

`IntervalJob`:

* тики идут по интервалу от старта; если предыдущий вызов ещё выполняется,
  наступившие сроки не ставятся в очередь, а пропускаются и считаются в
  `skipped` — тики не накладываются друг на друга;
* исключение внутри callable не убивает цикл: оно логируется только типом
  (сообщение и аргументы не пишутся — в них могут быть данные провайдера),
  счётчик `errors` растёт, следующий тик выполняется как обычно;
* ожидание — `threading.Event.wait(...)`, без busy-wait; `stop()` будит поток
  сразу, не дожидаясь конца интервала;
* часы (`clock`) и событие остановки (`stop_event`) инъектируются, поэтому
  тесты идут на управляемом времени без реальных секунд.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable
from typing import Any

log = logging.getLogger(__name__)

# Флаг включает фоновые задачи в процессе; сам модуль их не запускает.
JOBS_FLAG = "MAIS_MCP_JOBS_ENABLED"
_TRUTHY = frozenset({"1", "true", "yes", "on"})


def jobs_enabled() -> bool:
    """Включены ли фоновые задачи (`MAIS_MCP_JOBS_ENABLED`, по умолчанию нет)."""
    raw = os.environ.get(JOBS_FLAG, "false")
    return str(raw).strip().lower() in _TRUTHY


class IntervalJob:
    """Периодический вызов callable в отдельном потоке-демоне.

    Параметры:

    * `name` — имя job'а; попадает в имя потока (`job:<name>`) и в лог;
    * `interval` — период в секундах, строго положительный;
    * `func` — callable без аргументов;
    * `clock` — источник времени (по умолчанию `time.monotonic`);
    * `stop_event` — событие остановки/ожидания (по умолчанию новый
      `threading.Event`). Инъекция нужна тестам, чтобы не ждать реальные
      секунды.

    Job одноразовый: после `stop()` повторный `start()` не перезапускает его
    (это защищает от двойного запуска по невнимательности), а просто
    возвращает `False`.
    """

    def __init__(
        self,
        name: str,
        interval: float,
        func: Callable[[], Any],
        *,
        clock: Callable[[], float] = time.monotonic,
        stop_event: threading.Event | None = None,
    ) -> None:
        if not str(name).strip():
            raise ValueError("job name must be a non-empty string")
        interval = float(interval)
        if interval <= 0:
            raise ValueError("interval must be a positive number of seconds")
        if not callable(func):
            raise TypeError("func must be callable")

        self.name = str(name)
        self.interval = interval
        self._func = func
        self._clock = clock
        self._stop = stop_event if stop_event is not None else threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._tick_lock = threading.Lock()
        self._runs = 0
        self._skipped = 0
        self._errors = 0

    # ------------------------------------------------------------------ API

    @property
    def thread(self) -> threading.Thread | None:
        """Поток job'а или `None`, если `start()` ещё не вызывали."""
        return self._thread

    def start(self) -> bool:
        """Запустить поток. `True` — поток создан этим вызовом.

        Повторный `start()` второй поток не создаёт и возвращает `False`.
        """
        with self._lock:
            if self._thread is not None:
                return False
            thread = threading.Thread(
                target=self._loop,
                name=f"job:{self.name}",
                daemon=True,
            )
            self._thread = thread
        thread.start()
        return True

    def stop(self, timeout: float | None = None) -> bool:
        """Разбудить и остановить поток. `True` — поток уже не живой.

        `timeout` ограничивает ожидание: остановка не блокирует вызывающего
        дольше указанного времени.
        """
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
        return not self.is_alive()

    def join(self, timeout: float | None = None) -> bool:
        """Дождаться потока. `True` — поток завершился (или не запускался)."""
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
        return not self.is_alive()

    def is_alive(self) -> bool:
        """Живой ли поток job'а."""
        thread = self._thread
        return thread is not None and thread.is_alive()

    def stats(self) -> dict[str, int]:
        """Снимок счётчиков: успешные тики, пропуски, ошибки."""
        with self._lock:
            return {
                "runs": self._runs,
                "skipped": self._skipped,
                "errors": self._errors,
            }

    # -------------------------------------------------------------- внутреннее

    def _bump(self, counter: str, amount: int = 1) -> None:
        with self._lock:
            setattr(self, f"_{counter}", getattr(self, f"_{counter}") + amount)

    def _loop(self) -> None:
        next_at = self._clock() + self.interval
        while not self._stop.is_set():
            delay = next_at - self._clock()
            if delay > 0 and self._stop.wait(delay):
                break
            if self._stop.is_set():
                break
            now = self._clock()
            lag = now - next_at
            # Пока предыдущий тик выполнялся, сроки прошли: они не встают в
            # очередь, а пропускаются — наложения тиков не бывает.
            if lag >= self.interval:
                missed = int(lag // self.interval)
                self._bump("skipped", missed)
                next_at += missed * self.interval
            self._run_tick()
            next_at += self.interval

    def _run_tick(self) -> None:
        # Защита от наложения, если тик запущен не только из цикла.
        if not self._tick_lock.acquire(blocking=False):
            self._bump("skipped")
            return
        try:
            self._func()
        except Exception as exc:  # noqa: BLE001 — цикл обязан выжить
            self._bump("errors")
            # Только тип: сообщение исключения может содержать данные провайдера.
            log.warning("job %s: tick failed with %s", self.name, type(exc).__name__)
        else:
            self._bump("runs")
        finally:
            self._tick_lock.release()
