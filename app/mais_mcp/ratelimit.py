"""In-process rate limit по владельцу для MCP-вызовов.

Лимит — анти-abuse предохранитель перед провайдером, а не замена тарифным
окнам: 10 запросов в секунду на owner. Состояние живёт в процессе, поэтому
несколько воркеров считают независимо; для одного процесса этого достаточно.

Память ограничена: пустые/устаревшие корзины удаляются при каждом обращении
и принудительно, если число владельцев превышает `max_owners`.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Callable

from mais_mcp.errors import quota_exceeded

RATE_LIMIT_PER_SECOND = 10
RATE_LIMIT_WINDOW_SECONDS = 1.0
MAX_TRACKED_OWNERS = 10_000


class OwnerRateLimiter:
    """Скользящее окно: не более `limit` запросов на owner за `window` секунд.

    Часы инжектируются для тестов. `check` бросает ``quota_exceeded`` с
    ``retry_after=1``; отклонённые запросы в окно не попадают.
    """

    def __init__(
        self,
        limit: int = RATE_LIMIT_PER_SECOND,
        window: float = RATE_LIMIT_WINDOW_SECONDS,
        clock: Callable[[], float] | None = None,
        max_owners: int = MAX_TRACKED_OWNERS,
    ):
        if limit <= 0:
            raise ValueError("limit must be positive")
        if window <= 0:
            raise ValueError("window must be positive")
        self.limit = int(limit)
        self.window = float(window)
        self.max_owners = max(int(max_owners), 1)
        self._clock = clock or time.monotonic
        self._buckets: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    @property
    def tracked_owners(self) -> int:
        """Сколько владельцев сейчас в памяти (для проверки уборки)."""
        with self._lock:
            return len(self._buckets)

    def check(self, owner: str, now: float | None = None) -> None:
        """Учесть запрос владельца; при превышении — ``quota_exceeded``."""
        moment = self._clock() if now is None else float(now)
        with self._lock:
            bucket = self._buckets.setdefault(owner, deque())
            cutoff = moment - self.window
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.limit:
                raise quota_exceeded(
                    f"Owner rate limit exceeded ({len(bucket)}/{self.limit} per second).",
                    retry_after=1,
                    window="second",
                    limit=self.limit,
                    used=len(bucket),
                    hint="Too many requests from this owner; retry after one second.",
                )
            bucket.append(moment)
            self._evict(moment)

    def reset(self) -> None:
        """Очистить состояние (тесты и graceful restart)."""
        with self._lock:
            self._buckets.clear()

    def _evict(self, moment: float) -> None:
        """Убрать устаревшие корзины и ограничить число владельцев.

        Вызывается под блокировкой. При переполнении сначала удаляются пустые
        и неактивные корзины, затем самые старые, пока словарь не уменьшится
        до `max_owners`.
        """
        if len(self._buckets) <= self.max_owners:
            return
        cutoff = moment - self.window
        stale = [
            key
            for key, bucket in self._buckets.items()
            if not bucket or bucket[-1] <= cutoff
        ]
        for key in stale:
            self._buckets.pop(key, None)
        while len(self._buckets) > self.max_owners:
            oldest = min(
                self._buckets,
                key=lambda key: self._buckets[key][-1]
                if self._buckets[key]
                else float("-inf"),
            )
            self._buckets.pop(oldest, None)


# Общий лимитер процесса: протокол использует его на каждый tools/call.
LIMITER = OwnerRateLimiter()
