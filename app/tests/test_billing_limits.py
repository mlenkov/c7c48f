"""Task 2 gate: окна лимитов и моменты сброса.

Все функции `billing.limits` чистые: принимают aware `datetime` и не трогают
ни БД, ни сеть. Окна считаются в MSK (UTC+3, без перехода на летнее время).
"""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from billing.limits import (
    WINDOW_DAILY,
    WINDOW_MONTHLY,
    WINDOW_WEEKLY,
    next_reset,
    window_end,
    window_limit,
    window_start,
)
from billing.plans import get_plan

MSK = timezone(timedelta(hours=3))


def msk(*args: int) -> datetime:
    """Собрать aware datetime в MSK из позиционных аргументов."""
    return datetime(*args, tzinfo=MSK)


class DailyWindowTest(unittest.TestCase):
    def test_daily_starts_midnight_msk(self):
        now = datetime(2026, 12, 5, 15, 30, tzinfo=MSK)
        self.assertEqual(window_start(WINDOW_DAILY, now).hour, 0)
        self.assertEqual(window_end(WINDOW_DAILY, now).day, 6)

    def test_daily_exact_bounds(self):
        now = msk(2026, 12, 5, 15, 30)
        start = window_start(WINDOW_DAILY, now)
        end = window_end(WINDOW_DAILY, now)
        self.assertEqual(start, msk(2026, 12, 5, 0, 0))
        self.assertEqual(end, msk(2026, 12, 6, 0, 0))
        self.assertEqual(start.utcoffset(), timedelta(hours=3))

    def test_daily_reset_is_iso_utc(self):
        now = msk(2026, 12, 5, 15, 30)
        # 2026-12-06 00:00 MSK == 2026-12-05 21:00 UTC
        self.assertEqual(next_reset(WINDOW_DAILY, now), "2026-12-05T21:00:00Z")
        parsed = datetime.fromisoformat(next_reset(WINDOW_DAILY, now))
        self.assertEqual(parsed.utcoffset(), timedelta(0))

    def test_utc_input_is_converted_to_msk(self):
        now = datetime(2026, 12, 5, 12, 30, tzinfo=timezone.utc)  # 15:30 MSK
        start = window_start(WINDOW_DAILY, now)
        self.assertEqual(start, msk(2026, 12, 5, 0, 0))
        self.assertEqual(start.utcoffset(), timedelta(hours=3))


class WeeklyWindowTest(unittest.TestCase):
    def test_weekly_starts_monday(self):
        now = datetime(2026, 12, 5, 15, 30, tzinfo=MSK)  # Saturday
        start = window_start(WINDOW_WEEKLY, now)
        self.assertEqual(start.weekday(), 0)
        self.assertEqual(start.hour, 0)

    def test_sunday_to_monday_boundary(self):
        # Воскресенье 2026-12-06 23:59 MSK — ещё неделя с понедельника 30 ноября.
        sunday = msk(2026, 12, 6, 23, 59)
        self.assertEqual(sunday.weekday(), 6)
        self.assertEqual(window_start(WINDOW_WEEKLY, sunday), msk(2026, 11, 30, 0, 0))
        self.assertEqual(window_end(WINDOW_WEEKLY, sunday), msk(2026, 12, 7, 0, 0))

        # Понедельник 2026-12-07 00:00 MSK — уже новая неделя.
        monday = msk(2026, 12, 7, 0, 0)
        self.assertEqual(window_start(WINDOW_WEEKLY, monday), msk(2026, 12, 7, 0, 0))
        self.assertEqual(window_end(WINDOW_WEEKLY, monday), msk(2026, 12, 14, 0, 0))

    def test_weekly_reset_is_iso_utc(self):
        now = msk(2026, 12, 6, 23, 59)
        # 2026-12-07 00:00 MSK == 2026-12-06 21:00 UTC
        self.assertEqual(next_reset(WINDOW_WEEKLY, now), "2026-12-06T21:00:00Z")


class MonthlyWindowTest(unittest.TestCase):
    def test_month_starts_at_period_start(self):
        period_start = msk(2026, 11, 20, 10, 0)
        now = msk(2026, 12, 5, 15, 30)
        self.assertEqual(window_start(WINDOW_MONTHLY, now, period_start), period_start)
        self.assertEqual(
            window_end(WINDOW_MONTHLY, now, period_start),
            msk(2026, 12, 20, 10, 0),
        )

    def test_month_without_period_start_raises(self):
        now = msk(2026, 12, 5, 15, 30)
        for func in (window_start, window_end, next_reset):
            with self.assertRaises(ValueError):
                func(WINDOW_MONTHLY, now)

    def test_monthly_reset_is_period_start_plus_30_days(self):
        period_start = msk(2026, 11, 20, 10, 0)
        now = msk(2026, 12, 5, 15, 30)
        # 2026-12-20 10:00 MSK == 2026-12-20 07:00 UTC
        self.assertEqual(
            next_reset(WINDOW_MONTHLY, now, period_start),
            "2026-12-20T07:00:00Z",
        )

    def test_microsecond_period_start_truncated_to_seconds(self):
        period_start = msk(2026, 11, 20, 10, 0, 0, 123456)
        now = msk(2026, 12, 5, 15, 30)
        reset = next_reset(WINDOW_MONTHLY, now, period_start)
        self.assertEqual(reset, "2026-12-20T07:00:00Z")
        self.assertNotIn(".", reset)

    def test_expired_period_is_not_clamped(self):
        # Предусловие нарушено: now за пределами period_start + 30d. Поведение
        # зафиксировано явно: окно остаётся на period_start, истечение — Task 6.
        period_start = msk(2026, 10, 1, 10, 0)
        now = msk(2026, 12, 5, 15, 30)
        self.assertEqual(
            window_start(WINDOW_MONTHLY, now, period_start), period_start
        )
        self.assertEqual(
            window_end(WINDOW_MONTHLY, now, period_start),
            msk(2026, 10, 31, 10, 0),
        )
        self.assertEqual(
            next_reset(WINDOW_MONTHLY, now, period_start),
            "2026-10-31T07:00:00Z",
        )

    def test_period_start_in_utc_is_normalized_to_msk(self):
        period_start = datetime(2026, 11, 20, 7, 0, tzinfo=timezone.utc)
        now = msk(2026, 12, 5, 15, 30)
        start = window_start(WINDOW_MONTHLY, now, period_start)
        self.assertEqual(start, msk(2026, 11, 20, 10, 0))


class WindowLimitTest(unittest.TestCase):
    def test_free_has_no_monthly_limit(self):
        self.assertIsNone(window_limit(get_plan("free"), WINDOW_MONTHLY))

    def test_free_weekly_limit_is_none(self):
        self.assertIsNone(window_limit(get_plan("free"), WINDOW_WEEKLY))

    def test_free_daily_limit(self):
        self.assertEqual(window_limit(get_plan("free"), WINDOW_DAILY), 20)

    def test_paid_plan_limits(self):
        plan = get_plan("start")
        self.assertEqual(window_limit(plan, WINDOW_DAILY), 100)
        self.assertEqual(window_limit(plan, WINDOW_WEEKLY), 400)
        self.assertEqual(window_limit(plan, WINDOW_MONTHLY), 1200)

    def test_unknown_window_raises(self):
        with self.assertRaises(ValueError):
            window_limit(get_plan("start"), "yearly")


class ValidationTest(unittest.TestCase):
    def test_naive_datetime_rejected(self):
        naive = datetime(2026, 12, 5, 15, 30)
        for func in (window_start, window_end, next_reset):
            with self.assertRaises(ValueError):
                func(WINDOW_DAILY, naive)

    def test_naive_period_start_rejected(self):
        now = msk(2026, 12, 5, 15, 30)
        with self.assertRaises(ValueError):
            window_start(WINDOW_MONTHLY, now, datetime(2026, 11, 20, 10, 0))

    def test_unknown_window_raises(self):
        now = msk(2026, 12, 5, 15, 30)
        for func in (window_start, window_end, next_reset):
            with self.assertRaises(ValueError):
                func("yearly", now)


if __name__ == "__main__":
    unittest.main()
