"""Окна лимитов тарифов и моменты сброса.

Чистая арифметика без БД и сети. Окна считаются в MSK (UTC+3, без перехода
на летнее время): день начинается в 00:00, неделя — в понедельник 00:00.
Месячное окно привязано к началу оплаченного периода подписки
(`period_start`) и длится 30 дней; у Free месячного окна нет. Предполагается,
что `period_start <= now < period_start + 30d` — истечение подписки
обрабатывается отдельно (Task 6), окна его не клампят.

Все входные `datetime` должны быть aware, иначе — `ValueError`. Результаты
`window_start`/`window_end` — aware `datetime` в MSK, `next_reset` — ISO 8601
в UTC с точностью до секунды и суффиксом `Z`.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

WINDOW_DAILY = "daily"
WINDOW_WEEKLY = "weekly"
WINDOW_MONTHLY = "monthly"

WINDOWS = (WINDOW_DAILY, WINDOW_WEEKLY, WINDOW_MONTHLY)
MSK = timezone(timedelta(hours=3))
MONTH_WINDOW_DAYS = 30


def _check_window(window: str) -> None:
    """Отклонить неизвестное имя окна."""
    if window not in WINDOWS:
        raise ValueError(f"unknown window: {window!r}")


def _require_aware(value: datetime, name: str) -> None:
    """Отклонить наивный datetime: без зоны окно не определено."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


def window_start(
    window: str,
    now: datetime,
    period_start: datetime | None = None,
) -> datetime:
    """Начало текущего окна в MSK.

    `daily` — 00:00 текущих суток, `weekly` — понедельник 00:00 текущей
    недели. `monthly` возвращает `period_start`, приведённый к MSK; без
    `period_start` месячного окна нет — `ValueError`.

    Для `monthly` предполагается `period_start <= now < period_start + 30d`.
    Истечение подписки обрабатывается отдельно (Task 6), поэтому окно не
    клампится по `now`.
    """
    _check_window(window)
    _require_aware(now, "now")

    if window == WINDOW_MONTHLY:
        if period_start is None:
            raise ValueError("monthly window requires period_start")
        _require_aware(period_start, "period_start")
        return period_start.astimezone(MSK)

    local = now.astimezone(MSK)
    if window == WINDOW_DAILY:
        return local.replace(hour=0, minute=0, second=0, microsecond=0)

    monday = local - timedelta(days=local.weekday())
    return monday.replace(hour=0, minute=0, second=0, microsecond=0)


def window_end(
    window: str,
    now: datetime,
    period_start: datetime | None = None,
) -> datetime:
    """Конец текущего окна в MSK — момент сброса лимита.

    День и неделя закрываются через 1 и 7 суток от начала, месяц — через
    30 суток от `period_start`.
    """
    start = window_start(window, now, period_start)

    if window == WINDOW_WEEKLY:
        return start + timedelta(days=7)
    if window == WINDOW_MONTHLY:
        return start + timedelta(days=MONTH_WINDOW_DAYS)
    return start + timedelta(days=1)


def window_limit(plan: dict, window: str) -> int | None:
    """Лимит units тарифа на окно; `None` — окно не ограничено.

    У Free `weekly_units` и `monthly_units` равны `None`.
    """
    _check_window(window)
    return plan.get(f"{window}_units")


def next_reset(
    window: str,
    now: datetime,
    period_start: datetime | None = None,
) -> str:
    """Момент сброса окна: ISO 8601 UTC, секунды, суффикс `Z`."""
    end = window_end(window, now, period_start)
    utc = end.astimezone(timezone.utc).replace(microsecond=0)
    return utc.isoformat().replace("+00:00", "Z")
