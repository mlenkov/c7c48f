"""Планировщик периодических задач: интервалы, пропуски, ошибки, остановка.

Тесты держат `jobs.IntervalJob` в рамках P0: тик не должен накладываться на
предыдущий, ошибка провайдера не должна убивать цикл и не должна утекать в
лог, а `stop()` обязан будить поток сразу, без ожидания конца интервала.

Большинство сценариев идёт на инъектированных часах и событии (`FakeClock`,
`FedEvent`), поэтому прогон не тратит реальные секунды и не зависит от
таймингов машины. Реальное время используется только там, где проверяется
сама вытесняемость: долгий тик и остановка длинного интервала.
"""

from __future__ import annotations

import atexit
import importlib
import os
import threading
import time
import unittest
from unittest.mock import patch

import jobs
from jobs import IntervalJob, jobs_enabled


class FakeClock:
    """Управляемые часы: время двигает только тест или фейковое событие."""

    def __init__(self, start: float = 0.0):
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += float(seconds)


class FedEvent:
    """Событие с бюджетом ожиданий — стенд-ин для `threading.Event`.

    Первые `budget` вызовов `wait()` возвращают False и сдвигают фейковые
    часы на запрошенный таймаут (так моделируется ход времени), затем
    `wait()` возвращает True, то есть поток останавливается. Все таймауты
    запоминаются, чтобы проверить отсутствие busy-wait.
    """

    def __init__(self, clock: FakeClock, budget: int):
        self._clock = clock
        self._budget = budget
        self._waits = 0
        self._set = False
        self.timeouts: list[float | None] = []

    def wait(self, timeout: float | None = None) -> bool:
        self._waits += 1
        self.timeouts.append(timeout)
        if self._set or self._waits > self._budget:
            return True
        if timeout:
            self._clock.advance(timeout)
        return False

    def is_set(self) -> bool:
        return self._set

    def set(self) -> None:
        self._set = True


class IntervalJobRunTest(unittest.TestCase):
    """Плановое поведение: тики идут по интервалу и не накладываются."""

    def test_runs_repeatedly_on_interval(self):
        clock = FakeClock()
        event = FedEvent(clock, budget=5)
        calls: list[float] = []

        job = IntervalJob(
            "tick",
            interval=0.1,
            func=lambda: calls.append(clock()),
            clock=clock,
            stop_event=event,
        )

        self.assertTrue(job.start())
        self.assertTrue(job.join(timeout=2.0))

        stats = job.stats()
        self.assertEqual(stats["runs"], 5)
        self.assertEqual(stats["skipped"], 0)
        self.assertEqual(stats["errors"], 0)
        self.assertEqual(calls, [0.1 * i for i in range(1, 6)])
        # Ждали интервал через событие, а не крутились в цикле.
        self.assertTrue(event.timeouts)
        for timeout in event.timeouts:
            self.assertIsNotNone(timeout)
            self.assertGreater(timeout, 0)
        self.assertAlmostEqual(event.timeouts[0], 0.1, places=6)

    def test_long_tick_skips_due_ticks_instead_of_queueing(self):
        first = threading.Event()
        slow_calls: list[float] = []

        def slow_tick():
            slow_calls.append(time.monotonic())
            if not first.is_set():
                first.set()
                time.sleep(0.12)

        job = IntervalJob("slow", interval=0.02, func=slow_tick)
        self.addCleanup(job.stop, 2.0)

        self.assertTrue(job.start())
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and job.stats()["skipped"] == 0:
            time.sleep(0.01)

        self.assertTrue(job.stop(timeout=2.0))
        stats = job.stats()
        self.assertGreater(stats["skipped"], 0)
        self.assertGreaterEqual(stats["runs"], 1)
        self.assertEqual(stats["errors"], 0)
        # Наложения нет: тик, пришедший во время долгого вызова, не выполнялся.
        self.assertEqual(len(slow_calls), stats["runs"])


class IntervalJobErrorTest(unittest.TestCase):
    """Ошибка внутри callable не должна ни убивать цикл, ни утекать в лог."""

    def test_error_is_logged_without_data_and_loop_survives(self):
        clock = FakeClock()
        event = FedEvent(clock, budget=4)
        calls: list[float] = []

        def boom():
            calls.append(clock())
            if len(calls) == 1:
                raise ValueError("secret-token-123")

        job = IntervalJob(
            "boom", interval=0.05, func=boom, clock=clock, stop_event=event
        )

        with self.assertLogs("jobs", level="WARNING") as captured:
            self.assertTrue(job.start())
            self.assertTrue(job.join(timeout=2.0))

        self.assertEqual(len(calls), 4)
        stats = job.stats()
        self.assertEqual(stats["errors"], 1)
        self.assertEqual(stats["runs"], 3)

        logged = "\n".join(captured.output)
        self.assertIn("ValueError", logged)
        self.assertIn("boom", logged)
        self.assertNotIn("secret-token-123", logged)


class IntervalJobStopTest(unittest.TestCase):
    """Остановка по событию: поток завершается за timeout."""

    def test_stop_finishes_thread_within_timeout(self):
        job = IntervalJob("stopper", interval=0.02, func=lambda: None)
        self.assertTrue(job.start())
        self.assertTrue(job.is_alive())

        self.assertTrue(job.stop(timeout=2.0))
        self.assertFalse(job.is_alive())

    def test_stop_wakes_worker_before_interval_elapses(self):
        job = IntervalJob("idle", interval=30.0, func=lambda: None)
        self.assertTrue(job.start())
        self.assertTrue(job.is_alive())

        started = time.monotonic()
        self.assertTrue(job.stop(timeout=1.0))
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertFalse(job.is_alive())

    def test_stop_without_start_is_noop(self):
        job = IntervalJob("never", interval=1.0, func=lambda: None)
        self.assertTrue(job.stop(timeout=0.1))
        self.assertFalse(job.is_alive())
        self.assertEqual(job.stats(), {"runs": 0, "skipped": 0, "errors": 0})


class IntervalJobLifecycleTest(unittest.TestCase):
    """Повторный start() не должен плодить потоки."""

    def test_second_start_does_not_create_another_thread(self):
        clock = FakeClock()
        event = FedEvent(clock, budget=3)
        job = IntervalJob(
            "single",
            interval=0.1,
            func=lambda: None,
            clock=clock,
            stop_event=event,
        )

        self.assertTrue(job.start())
        thread = job.thread
        self.assertIsInstance(thread, threading.Thread)
        self.assertTrue(thread.daemon)

        self.assertFalse(job.start())
        self.assertIs(job.thread, thread)

        self.assertTrue(job.join(timeout=2.0))
        self.assertEqual(job.stats()["runs"], 3)

    def test_stats_is_a_snapshot(self):
        job = IntervalJob("snapshot", interval=1.0, func=lambda: None)
        snapshot = job.stats()
        snapshot["runs"] = 99
        self.assertEqual(job.stats()["runs"], 0)


class IntervalJobValidationTest(unittest.TestCase):
    """Некорректная конфигурация падает сразу, а не в потоке."""

    def test_rejects_non_positive_interval(self):
        for interval in (0, -1, -0.5):
            with self.subTest(interval=interval):
                with self.assertRaises(ValueError):
                    IntervalJob("bad", interval=interval, func=lambda: None)

    def test_rejects_not_callable(self):
        with self.assertRaises(TypeError):
            IntervalJob(  # type: ignore[arg-type]
                "bad", interval=1.0, func="not-callable"
            )

    def test_rejects_empty_name(self):
        for name in ("", "   "):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    IntervalJob(name, interval=1.0, func=lambda: None)


class JobsEnabledTest(unittest.TestCase):
    """Флаг `MAIS_MCP_JOBS_ENABLED`: по умолчанию выключен."""

    def test_flag_parsing(self):
        cases = {
            "0": False,
            "false": False,
            "FALSE": False,
            "no": False,
            "off": False,
            "": False,
            "  ": False,
            "1": True,
            "true": True,
            "True": True,
            "TRUE": True,
            "yes": True,
            "on": True,
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                with patch.dict(os.environ, {jobs.JOBS_FLAG: raw}):
                    self.assertIs(jobs_enabled(), expected)

    def test_default_is_disabled(self):
        clean = {k: v for k, v in os.environ.items() if k != jobs.JOBS_FLAG}
        with patch.dict(os.environ, clean, clear=True):
            self.assertFalse(jobs_enabled())


class JobsAtexitTest(unittest.TestCase):
    """Библиотека не регистрирует atexit: остановку делает вызывающий код."""

    def test_import_does_not_register_atexit_hooks(self):
        with patch.object(atexit, "register") as register:
            importlib.reload(jobs)
        register.assert_not_called()


if __name__ == "__main__":
    unittest.main()
