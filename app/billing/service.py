"""Подписки MAIS MCP: Free по умолчанию и переходы между тарифами.

Каждый owner получает бесплатную подписку при первом обращении. Платные
планы активируются через `subscribe`; `cancel` оставляет подписку активной
до конца оплаченного периода, а истечение обрабатывается лениво в
`expire_subscriptions` (вызывается из `current_subscription` и `check_limits`).
Все даты хранятся как ISO 8601 UTC с точностью до секунды и суффиксом `Z`.

Owner — непрозрачная строка (логин или синтетический идентификатор теста),
существование пользователя здесь не проверяется.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from billing.limits import (
    MONTH_WINDOW_DAYS,
    MSK,
    WINDOW_DAILY,
    WINDOW_MONTHLY,
    WINDOW_WEEKLY,
    next_reset,
    window_limit,
    window_start,
)
from billing.notifications import limit_warning, payment_receipt, renewal_due
from billing.plans import PLAN_FREE, get_plan
from billing.payments import (
    PAYMENT_APPLIED,
    PAYMENT_FAILED,
    PAYMENT_PAID,
    PAYMENT_PENDING,
    PAYMENT_REFUNDED,
    PAYMENT_SUCCEEDED,
    PAYMENT_UNKNOWN,
    APPLIED_STATES,
    PAID_STATES,
    payment_by_external_id,
    payment_by_id,
)
from billing.units import WRITE_MODES, units_for
from storage import db
from storage import writer as telemetry_writer

STATUS_ACTIVE = "active"
STATUS_PAST_DUE = "past_due"
# Сколько дней платные лимиты сохраняются после неудачного платежа.
GRACE_DAYS = 3
# Период подписки по умолчанию, если в каталоге он не задан.
DEFAULT_PERIOD_DAYS = 30
# Самое узкое окно проверяется первым: дневной лимит исчерпывается раньше.
LIMIT_WINDOWS = (WINDOW_DAILY, WINDOW_WEEKLY, WINDOW_MONTHLY)

SOURCE_LABELS = {
    "direct": "Яндекс Директ",
    "metrica": "Яндекс Метрика",
    "wordstat": "Wordstat",
    "callibri": "Callibri",
}
LIMIT_LABELS = {
    WINDOW_DAILY: "День",
    WINDOW_WEEKLY: "Неделя",
    WINDOW_MONTHLY: "Месяц",
}
USAGE_TOP_ACTIONS = 10
USAGE_TOP_PAYMENTS = 20
# Окно админ-агрегатов: последние 30 дней по UTC.
ADMIN_PERIOD_DAYS = 30

log = logging.getLogger(__name__)

# Тот же гейт, что и в mcp.handlers: уведомления пишутся только при
# включённом биллинге, чтобы выключенный флаг не менял поведение.
BILLING_FLAG = "MAIS_MCP_BILLING_ENABLED"


def billing_enabled() -> bool:
    """Включены ли тарифные лимиты и связанные с ними уведомления."""
    raw = os.environ.get(BILLING_FLAG, "false")
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def _notify_limits(owner: str, windows: list[tuple[str, int, int]], now: datetime) -> None:
    """Записать предупреждения по достигнутым лимитам, не ломая проверку.

    Уведомление — вторичный эффект: сбой записи не должен превращать
    разрешённый вызов в отказ (и наоборот).
    """
    if not billing_enabled():
        return
    for window, used, limit in windows:
        try:
            limit_warning(owner, window, used, limit, now=now)
        except Exception:  # pragma: no cover - защита от сбоя вторичного эффекта
            log.exception("limit warning failed owner=%s window=%s", owner, window)


def _notify_receipt(owner: str, payment_id: str) -> None:
    """Записать чек об оплате, не срывая применение платежа."""
    try:
        payment_receipt(owner, payment_id)
    except Exception:  # pragma: no cover - защита от сбоя вторичного эффекта
        log.exception("payment receipt failed owner=%s payment=%s", owner, payment_id)


def _notify_renewal(owner: str, subscription: dict, now: datetime) -> None:
    """Записать предупреждение о скором конце оплаченного периода.

    Уведомление вторично: сбой записи не должен мешать проверке лимитов.
    Дедупликация — по подписке и календарным суткам MSK (см.
    `billing.notifications.renewal_due`).
    """
    if not billing_enabled():
        return
    try:
        renewal_due(owner, subscription, now=now)
    except Exception:  # pragma: no cover - защита от сбоя вторичного эффекта
        log.exception("renewal notification failed owner=%s", owner)


def _owner(owner: str) -> str:
    """Проверить и нормализовать owner (непрозрачный непустой идентификатор)."""
    if not isinstance(owner, str) or not owner.strip():
        raise ValueError("owner must be a non-empty string")
    return owner.strip()


def _now(now: datetime | None) -> datetime:
    """Текущий момент или переданный aware `datetime`."""
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    return now


def _iso(value: datetime) -> str:
    """ISO 8601 UTC, секунды, суффикс `Z`."""
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


def _paid_plan(plan_code: str) -> dict:
    """Вернуть копию платного тарифа; Free и неизвестный код — `ValueError`."""
    try:
        plan = get_plan(plan_code)
    except KeyError:
        raise ValueError(f"unknown plan: {plan_code!r}") from None
    if not plan.get("active", True):
        raise ValueError(f"plan is not active: {plan_code!r}")
    if plan["price_rub"] <= 0:
        raise ValueError(f"plan is not paid: {plan_code!r}")
    return plan


_CURRENT_ROW_SQL = (
    "SELECT * FROM subscriptions WHERE owner=? AND status IN (?,?)"
    " ORDER BY CASE status WHEN ? THEN 0 ELSE 1 END, started_at DESC,"
    " rowid DESC LIMIT 1"
)


def _active_row_on(con: sqlite3.Connection, owner: str):
    """Текущая подписка владельца в переданном соединении или `None`.

    `past_due` — это ещё действующая подписка в grace-периоде: она даёт
    платные лимиты, поэтому читается наравне с `active`.
    """
    return con.execute(
        _CURRENT_ROW_SQL,
        (owner, STATUS_ACTIVE, STATUS_PAST_DUE, STATUS_ACTIVE),
    ).fetchone()


def _active_row(owner: str):
    """Текущая подписка владельца или `None` (отдельное соединение)."""
    return db.query_one(
        _CURRENT_ROW_SQL,
        (owner, STATUS_ACTIVE, STATUS_PAST_DUE, STATUS_ACTIVE),
    )


@contextmanager
def _write_transaction():
    """Одна write-транзакция: SELECT и INSERT/UPDATE не разрываются.

    `BEGIN IMMEDIATE` сразу берёт write-lock, поэтому параллельные создатели
    подписки сериализуются, а частичный уникальный индекс по `owner` служит
    последней защитой от двух активных строк.
    """
    con = db.connect()
    try:
        con.execute("BEGIN IMMEDIATE")
        yield con
        con.commit()
    except BaseException:
        con.rollback()
        raise
    finally:
        con.close()


def _period_end(now: datetime, plan: dict) -> str | None:
    """Конец оплаченного периода; у бессрочного Free — `None`."""
    days = plan.get("period_days")
    return _iso(now + timedelta(days=days)) if days else None


def _period_days(plan: dict) -> int:
    """Длительность платного периода в днях (fallback — 30)."""
    return int(plan.get("period_days") or DEFAULT_PERIOD_DAYS)


def _monthly_anchor(period_start: datetime | None, now: datetime) -> datetime | None:
    """Начало текущего 30-дневного цикла оплаченного периода.

    При раннем продлении `period_start` остаётся исходной датой, а
    `period_end` сдвигается вперёд. Месячное окно не должно навсегда
    «залипать» на первом цикле: каждый следующие 30 дней начинают новый
    цикл от той же даты-анниверсари. Для обычного периода (now внутри
    первых 30 дней) результат равен `period_start`.
    """
    if period_start is None:
        return None
    if now < period_start:
        return period_start
    elapsed = now - period_start
    cycles = elapsed // timedelta(days=MONTH_WINDOW_DAYS)
    return period_start + timedelta(days=MONTH_WINDOW_DAYS * int(cycles))


def _proration_credit(row, old_plan: dict, now: datetime) -> int:
    """Неиспользованный остаток оплаченного периода в целых рублях.

    Пропорционально оставшимся суткам, округление вниз. Считается в
    микросекундах, чтобы не терять точность на дробных днях.
    """
    end = _parse_stamp(row["period_end"])
    price = int(old_plan.get("price_rub") or 0)
    if end is None or price <= 0:
        return 0
    remaining = end - now
    if remaining <= timedelta(0):
        return 0
    period_us = _period_days(old_plan) * 86_400 * 1_000_000
    remaining_us = remaining // timedelta(microseconds=1)
    # Клэмп на [0, price]: часы/данные не должны кредитовать больше уплаченного.
    return max(0, min(price * remaining_us // period_us, price))


def _credit_remainder_on(
    con: sqlite3.Connection, owner: str, row, now: datetime, stamp: str
) -> int:
    """Начислить остаток оплаченного периода на `balance_rub` (общий путь)."""
    credit = _proration_credit(row, _plan_for(dict(row)), now)
    if credit > 0:
        con.execute(
            "UPDATE billing_accounts SET balance_rub=balance_rub+?,"
            " updated_at=? WHERE owner=?",
            (credit, stamp, owner),
        )
    return credit


def _switch_to_free_on(
    con: sqlite3.Connection,
    row,
    now: datetime,
    stamp: str,
    keep_pending: bool = False,
) -> None:
    """Сделать истёкшую строку подпиской Free (та же запись).

    `keep_pending=True` сохраняет выбранный пользователем тариф как намерение:
    после истечения без оплаты он остаётся виден на `/billing` и активируется
    более поздним успешным платежом.
    """
    pending = str(row["pending_plan_code"] or "").strip() if keep_pending else ""
    con.execute(
        "UPDATE subscriptions SET plan_code=?, status=?, period_start=?,"
        " period_end=NULL, cancel_at_period_end=0, pending_plan_code=?,"
        " grace_until='', updated_at=? WHERE subscription_id=?",
        (PLAN_FREE, STATUS_ACTIVE, _iso(now), pending, stamp, row["subscription_id"]),
    )


def _paid_in_period(owner: str, plan_code: str, row) -> bool:
    """Есть ли успешный платёж за тариф в текущем оплаченном периоде.

    Нужен, чтобы отложенный downgrade не начинал новый платный период без
    денег: переход выполняется только при уже поступившей оплате.
    """
    start, end = row["period_start"], row["period_end"]
    if not start or not end:
        return False
    return db.query_one(
        "SELECT 1 FROM payments WHERE owner=? AND plan_code=? AND status=?"
        " AND COALESCE(NULLIF(paid_at, ''), created_at)>=?"
        " AND COALESCE(NULLIF(paid_at, ''), created_at)<=?"
        " LIMIT 1",
        (owner, plan_code, PAYMENT_SUCCEEDED, start, end),
    ) is not None


def _expire_row_on(
    con: sqlite3.Connection, row, now: datetime, stamp: str
) -> bool:
    """Применить истечение к одной строке. `True` — строка изменена."""
    if row["status"] == STATUS_PAST_DUE:
        _switch_to_free_on(con, row, now, stamp)
        return True
    pending = str(row["pending_plan_code"] or "").strip()
    if row["cancel_at_period_end"] and pending:
        try:
            plan = _paid_plan(pending)
        except ValueError:
            # Удалённый/испорченный тариф: fail-closed на Free.
            _switch_to_free_on(con, row, now, stamp)
            return True
        start = _parse_stamp(row["period_end"])
        if start is None:
            _switch_to_free_on(con, row, now, stamp)
            return True
        if not _paid_in_period(row["owner"], plan["code"], row):
            # Без оплаты отложенный тариф не начинается: Free, но выбор
            # остаётся намерением и активируется будущим платежом.
            _switch_to_free_on(con, row, now, stamp, keep_pending=True)
            return True
        con.execute(
            "UPDATE subscriptions SET plan_code=?, status=?, period_start=?,"
            " period_end=?, cancel_at_period_end=0, pending_plan_code='',"
            " grace_until='', updated_at=? WHERE subscription_id=?",
            (
                plan["code"],
                STATUS_ACTIVE,
                _iso(start),
                _period_end(start, plan),
                stamp,
                row["subscription_id"],
            ),
        )
        return True
    _switch_to_free_on(con, row, now, stamp)
    return True


# Каждый branch — отдельный sargable range по своему частичному индексу:
# `OR` внутри общего WHERE заставлял SQLite сканировать всю таблицу.
# Пустой/NULL grace_until — два дешёвых равенства по тому же частичному
# индексу (`IS NULL OR grace_until=''` снова даёт SCAN).
_DUE_ROWS_SQL = (
    "SELECT * FROM subscriptions"
    " WHERE status=? AND period_end IS NOT NULL AND period_end<>''"
    " AND period_end<=?"
    " UNION ALL "
    "SELECT * FROM subscriptions"
    " WHERE status=? AND grace_until IS NOT NULL AND grace_until<>''"
    " AND grace_until<=?"
    " UNION ALL "
    "SELECT * FROM subscriptions WHERE status=? AND grace_until IS NULL"
    " UNION ALL "
    "SELECT * FROM subscriptions WHERE status=? AND grace_until=''"
)

# Одна ленивая уборка может пройти цепочку: отложенный тариф → его истечение.
MAX_EXPIRY_STEPS = 8


def _due_rows_params(stamp: str) -> tuple:
    return (
        STATUS_ACTIVE,
        stamp,
        STATUS_PAST_DUE,
        stamp,
        STATUS_PAST_DUE,
        STATUS_PAST_DUE,
    )


def _is_due(row, stamp: str) -> bool:
    """Строка подписки требует обработки на момент `stamp`."""
    if row["status"] == STATUS_PAST_DUE:
        return not row["grace_until"] or row["grace_until"] <= stamp
    if row["status"] != STATUS_ACTIVE:
        return False
    return bool(row["period_end"]) and row["period_end"] <= stamp


def expire_subscriptions(now: datetime | None = None) -> int:
    """Лениво закрыть истёкшие подписки и вернуть число изменённых строк.

    Правила:
    - `cancel_at_period_end` с `pending_plan_code` и успешной оплатой этого
      тарифа в текущем периоде — переключение на отложенный тариф с новым
      30-дневным периодом от старого `period_end`;
    - `cancel_at_period_end` с `pending_plan_code` без оплаты — Free, но
      `pending_plan_code` сохраняется как намерение на `/billing`;
    - `cancel_at_period_end` без pending — Free;
    - `past_due` после grace — Free;
    - истёкший платный тариф без продления — Free (fail-closed).
    Вызывается из `current_subscription`/`check_limits` и может вызываться
    cron/CLI. Без due-строк не берёт write-lock.
    """
    now = _now(now)
    stamp = _iso(now)
    params = _due_rows_params(stamp)
    if not db.query(_DUE_ROWS_SQL, params):
        return 0
    try:
        with _write_transaction() as con:
            rows = con.execute(_DUE_ROWS_SQL, params).fetchall()
            changed = 0
            for row in rows:
                # После переключения на отложенный тариф его период тоже
                # может оказаться истёкшим (очень поздний ленивый вызов).
                current = row
                was_changed = False
                for _ in range(MAX_EXPIRY_STEPS):
                    if current is None or not _is_due(current, stamp):
                        break
                    _expire_row_on(con, current, now, stamp)
                    was_changed = True
                    current = con.execute(
                        "SELECT * FROM subscriptions WHERE subscription_id=?",
                        (current["subscription_id"],),
                    ).fetchone()
                if was_changed:
                    changed += 1
            return changed
    except sqlite3.IntegrityError:
        # Параллельный писатель успел изменить строку — повторим лениво позже.
        return 0


def grace_until(subscription: dict) -> str | None:
    """Сохранённый конец grace-периода подписки или `None`."""
    value = dict(subscription or {}).get("grace_until")
    return str(value) if value else None


def _ensure_account_on(con: sqlite3.Connection, owner: str, stamp: str) -> None:
    """Создать billing-аккаунт, не затирая существующий баланс."""
    con.execute(
        "INSERT OR IGNORE INTO billing_accounts(owner,balance_rub,extra_usage,updated_at)"
        " VALUES(?,0,0,?)",
        (owner, stamp),
    )


def _insert_on(con: sqlite3.Connection, owner: str, plan: dict, now: datetime) -> None:
    """Создать подписку в переданном соединении."""
    stamp = _iso(now)
    con.execute(
        "INSERT INTO subscriptions(subscription_id,owner,plan_code,status,started_at,"
        "period_start,period_end,cancel_at_period_end,updated_at)"
        " VALUES(?,?,?,?,?,?,?,0,?)",
        (
            f"sub-{uuid.uuid4().hex}",
            owner,
            plan["code"],
            STATUS_ACTIVE,
            stamp,
            stamp,
            _period_end(now, plan),
            stamp,
        ),
    )


def _recover_active(owner: str, error: sqlite3.IntegrityError) -> dict:
    """После конфликта уникальности вернуть уже созданную текущую строку."""
    row = _active_row(owner)
    if row is None:
        raise error
    return dict(row)


def current_subscription(
    owner: str,
    now: datetime | None = None,
    *,
    expire: bool = True,
) -> dict:
    """Текущая подписка владельца; при отсутствии создаёт Free.

    Перед чтением лениво закрывает истёкшие/отменённые подписки, поэтому
    результат всегда отражает `now`, даже если cron ещё не запускался.
    `expire=False` — для вызывающих, которые уже сделали уборку сами:
    повторный проход за один вызов не нужен и стоит лишних запросов.
    """
    owner = _owner(owner)
    now = _now(now)
    if expire:
        expire_subscriptions(now)
    row = _active_row(owner)
    if row is not None:
        return dict(row)

    plan = get_plan(PLAN_FREE)
    try:
        with _write_transaction() as con:
            row = _active_row_on(con, owner)
            if row is None:
                _insert_on(con, owner, plan, now)
                row = _active_row_on(con, owner)
            return dict(row)
    except sqlite3.IntegrityError as exc:
        return _recover_active(owner, exc)


def account_balance(owner: str) -> int:
    """Доступный кредит владельца в целых рублях (0, если аккаунта нет).

    Кредит — остаток оплаченного периода при upgrade. В этой волне он только
    показывается: списания/применения к платежу нет, пока не построена
    инициация оплаты (D062).
    """
    owner = _owner(owner)
    row = db.query_one(
        "SELECT balance_rub FROM billing_accounts WHERE owner=?", (owner,)
    )
    return int(row["balance_rub"] or 0) if row is not None else 0


def _activate(owner: str, plan: dict, now: datetime) -> dict:
    """Создать/обновить подписку в одной транзакции.

    Раннее продление того же тарифа не теряет оплаченные дни: новый
    `period_end` считается от текущего `period_end`, а не от `now`.
    Повторный вызов на тот же момент/после уже продлённого периода не
    добавляет второй период.
    """
    period_start = _iso(now)
    try:
        with _write_transaction() as con:
            _ensure_account_on(con, owner, period_start)
            row = _active_row_on(con, owner)
            if (
                row is not None
                and row["plan_code"] == plan["code"]
                and row["period_start"] == period_start
                and row["status"] == STATUS_ACTIVE
            ):
                return dict(row)
            if row is not None:
                current_plan = _plan_for(dict(row))
                if (
                    row["status"] == STATUS_ACTIVE
                    and current_plan["price_rub"] > 0
                    and current_plan["price_rub"] > plan["price_rub"]
                ):
                    # Устаревший callback/повторная оплата не понижает
                    # действующий более дорогой тариф.
                    return dict(row)
                if (
                    row["status"] == STATUS_ACTIVE
                    and row["plan_code"] == plan["code"]
                ):
                    current_end = _parse_stamp(row["period_end"])
                    if current_end is not None and current_end > now:
                        if current_end - now > timedelta(days=_period_days(plan)):
                            # Уже оплачен следующий период: повтор не продлевает.
                            return dict(row)
                        con.execute(
                            "UPDATE subscriptions SET status=?,"
                            " period_end=?, cancel_at_period_end=0,"
                            " pending_plan_code='', grace_until='', updated_at=?"
                            " WHERE subscription_id=?",
                            (
                                STATUS_ACTIVE,
                                _iso(current_end + timedelta(days=_period_days(plan))),
                                period_start,
                                row["subscription_id"],
                            ),
                        )
                        return dict(_active_row_on(con, owner))
                if plan["price_rub"] > current_plan["price_rub"]:
                    # Оплаченный upgrade: остаток старого периода — в кредит.
                    _credit_remainder_on(con, owner, row, now, period_start)
            if row is None:
                _insert_on(con, owner, plan, now)
            else:
                con.execute(
                    "UPDATE subscriptions SET plan_code=?, status=?, period_start=?,"
                    " period_end=?, cancel_at_period_end=0, pending_plan_code='',"
                    " grace_until='', updated_at=? WHERE subscription_id=?",
                    (
                        plan["code"],
                        STATUS_ACTIVE,
                        period_start,
                        _period_end(now, plan),
                        period_start,
                        row["subscription_id"],
                    ),
                )
            return dict(_active_row_on(con, owner))
    except sqlite3.IntegrityError as exc:
        return _recover_active(owner, exc)


def subscribe(owner: str, plan_code: str, now: datetime | None = None) -> dict:
    """Активировать платный тариф с текущего момента.

    Повторный вызов с тем же `(owner, plan_code, period_start)` ничего не
    меняет. Раннее продление того же тарифа добавляет период к текущему
    `period_end`, не теряя оплаченные дни. Переход с другого тарифа обновляет
    существующую подписку, сохраняя `subscription_id` и `started_at`.
    """
    owner = _owner(owner)
    plan = _paid_plan(plan_code)
    now = _now(now)
    # Истёкшая строка не должна блокировать оплату нового периода как
    # «действующий более дорогой тариф».
    expire_subscriptions(now)
    return _activate(owner, plan, now)


def cancel(owner: str, now: datetime | None = None) -> dict:
    """Отменить продление: подписка остаётся активной до `period_end`.

    Отмена сильнее отложенного downgrade: `pending_plan_code` очищается,
    поэтому в конце периода подписка уходит на Free. Перечитывание строки
    под `BEGIN IMMEDIATE` не даёт пометить уже истёкшую Free-подписку.
    """
    owner = _owner(owner)
    now = _now(now)
    expire_subscriptions(now)
    stamp = _iso(now)
    try:
        with _write_transaction() as con:
            row = _active_row_on(con, owner)
            if row is None:
                _insert_on(con, owner, get_plan(PLAN_FREE), now)
                return dict(_active_row_on(con, owner))
            if _plan_for(dict(row))["price_rub"] <= 0:
                # Free отменять нечего: флаг на бессрочной подписке бессмыслен.
                return dict(row)
            con.execute(
                "UPDATE subscriptions SET cancel_at_period_end=1,"
                " pending_plan_code='', updated_at=? WHERE subscription_id=?",
                (stamp, row["subscription_id"]),
            )
            return dict(_active_row_on(con, owner))
    except sqlite3.IntegrityError as exc:
        return _recover_active(owner, exc)


def _apply_plan_change(
    owner: str, plan: dict, observed_code: str, now: datetime
) -> tuple[dict, bool]:
    """Применить смену тарифа, перечитав строку внутри write-транзакции.

    Классификация upgrade/downgrade, сделанная до транзакции, здесь
    перепроверяется по актуальной строке. Это закрывает гонку двойного
    кредита и не даёт устаревшему downgrade отменить чужой upgrade.
    Возвращает `(подписка, применено_ли_изменение)`.
    """
    stamp = _iso(now)
    try:
        with _write_transaction() as con:
            _ensure_account_on(con, owner, stamp)
            row = _active_row_on(con, owner)
            if row is None:
                _insert_on(con, owner, plan, now)
                return dict(_active_row_on(con, owner)), True
            if row["plan_code"] == plan["code"]:
                # Тот же тариф: повторный/параллельный вызов не кредитует дважды.
                return dict(row), False
            current_plan = _plan_for(dict(row))
            if (
                row["plan_code"] != observed_code
                and current_plan["price_rub"] > plan["price_rub"]
            ):
                # Пока мы читали строку, её повысили: устаревшее понижение
                # не должно отменить более дорогой тариф.
                return dict(row), False
            if plan["price_rub"] >= current_plan["price_rub"]:
                if row["plan_code"] == observed_code:
                    # Кредит только за тот период, который мы действительно
                    # наблюдали: иначе двойной upgrade начислит его дважды.
                    _credit_remainder_on(con, owner, row, now, stamp)
                con.execute(
                    "UPDATE subscriptions SET plan_code=?, status=?,"
                    " period_start=?, period_end=?, cancel_at_period_end=0,"
                    " pending_plan_code='', grace_until='', updated_at=?"
                    " WHERE subscription_id=?",
                    (
                        plan["code"],
                        STATUS_ACTIVE,
                        stamp,
                        _period_end(now, plan),
                        stamp,
                        row["subscription_id"],
                    ),
                )
            else:
                con.execute(
                    "UPDATE subscriptions SET pending_plan_code=?,"
                    " cancel_at_period_end=1, updated_at=?"
                    " WHERE subscription_id=?",
                    (plan["code"], stamp, row["subscription_id"]),
                )
            return dict(_active_row_on(con, owner)), True
    except sqlite3.IntegrityError as exc:
        return _recover_active(owner, exc), False


def _upgrade(
    owner: str, plan: dict, observed_code: str, now: datetime
) -> tuple[dict, bool]:
    """Upgrade-ветка; фактическое решение перепроверяется в транзакции."""
    return _apply_plan_change(owner, plan, observed_code, now)


def _schedule_downgrade(
    owner: str, plan: dict, observed_code: str, now: datetime
) -> tuple[dict, bool]:
    """Downgrade-ветка; фактическое решение перепроверяется в транзакции."""
    return _apply_plan_change(owner, plan, observed_code, now)


def change_plan(owner: str, plan_code: str, now: datetime | None = None) -> dict:
    """Сменить тариф: upgrade сразу, downgrade — в конце оплаченного периода.

    Повышение списывает остаток текущего периода в `balance_rub`
    пропорционально оставшимся суткам и начинает новый период с `now`.
    Понижение только фиксирует `pending_plan_code`; переключение выполняет
    `expire_subscriptions` на `period_end`. Тот же тариф — no-op.
    В результат добавлен `applied`: `False` для no-op/отклонённой гонки.
    """
    owner = _owner(owner)
    plan = _paid_plan(plan_code)
    now = _now(now)
    observed = current_subscription(owner, now)
    if observed["plan_code"] == plan["code"]:
        return dict(observed, applied=False)
    if plan["price_rub"] >= _plan_for(observed)["price_rub"]:
        row, applied = _upgrade(owner, plan, observed["plan_code"], now)
    else:
        row, applied = _schedule_downgrade(owner, plan, observed["plan_code"], now)
    return dict(row, applied=applied)


def mark_past_due(owner: str, now: datetime | None = None) -> dict | None:
    """Перевести действующий платный тариф в `past_due` с grace на 3 дня.

    Платные лимиты сохраняются до `grace_until`, после чего
    `expire_subscriptions` переводит подписку на Free. Повторный сбой не
    продлевает уже начатый grace. Для Free/отсутствующей подписки — `None`.
    """
    owner = _owner(owner)
    now = _now(now)
    stamp = _iso(now)
    grace = _iso(now + timedelta(days=GRACE_DAYS))
    try:
        with _write_transaction() as con:
            row = _active_row_on(con, owner)
            if row is None or _plan_for(dict(row))["price_rub"] <= 0:
                return None
            if row["status"] == STATUS_PAST_DUE and row["grace_until"]:
                return dict(row)
            con.execute(
                "UPDATE subscriptions SET status=?, grace_until=?, updated_at=?"
                " WHERE subscription_id=?",
                (STATUS_PAST_DUE, grace, stamp, row["subscription_id"]),
            )
            return dict(_active_row_on(con, owner))
    except sqlite3.IntegrityError as exc:
        return _recover_active(owner, exc)


def _failure_matches_subscription(owner: str, now: datetime) -> bool:
    """Сбой оплаты относится к окну продления текущей подписки.

    Один и тот же сбой в середине оплаченного периода не должен отзывать
    сервис: `past_due` открывается только в окне
    `[period_end - GRACE_DAYS, period_end + GRACE_DAYS]`. Окно сохраняет и
    прежнюю защиту от чужого/устаревшего failed-callback.
    """
    row = _active_row(owner)
    if row is None:
        return False
    plan = _plan_for(dict(row))
    if plan["price_rub"] <= 0:
        return False
    end = _parse_stamp(row["period_end"])
    if end is None:
        return False
    window = timedelta(days=GRACE_DAYS)
    return now - window <= end <= now + window


def _plan_for(subscription: dict) -> dict:
    """Тариф подписки; неизвестный/удалённый код трактуется как Free.

    Fail-closed: повреждённая или устаревшая строка подписки не должна
    открывать безлимит. Free даёт самые строгие лимиты.
    """
    try:
        return get_plan(subscription["plan_code"])
    except KeyError:
        return get_plan(PLAN_FREE)


def plan_feature(plan_code: str, feature: str) -> bool:
    """Входит ли `feature` в тариф `plan_code`.

    Неизвестный тариф читается как Free (fail-closed), неизвестная
    возможность — `False`: расширение каталога не открывает доступ само
    по себе.
    """
    try:
        plan = get_plan(plan_code)
    except KeyError:
        plan = get_plan(PLAN_FREE)
    return feature in plan.get("features", [])


def _is_reports_action(action_id: str) -> bool:
    """Отчётные действия Direct и Метрики (платная возможность `reports`)."""
    action = str(action_id or "")
    return action.startswith("direct.reports.") or action == "metrica.reports.get"


def _required_feature(plan_code: str, action_id: str, mode: str) -> str | None:
    """Первая недоступная возможность для действия или `None`.

    Порядок стабилен: запись → платный Wordstat → отчёты. Возвращается имя
    возможности, чтобы клиент мог показать, что именно не входит в тариф.
    """
    if mode in WRITE_MODES and not plan_feature(plan_code, "write"):
        return "write"
    if str(action_id or "").startswith("wordstat.semantics") and not plan_feature(
        plan_code, "wordstat_paid"
    ):
        return "wordstat_paid"
    if _is_reports_action(action_id) and not plan_feature(plan_code, "reports"):
        return "reports"
    return None


# Extra Usage на старте выключен и включается только явным флагом окружения.
EXTRA_USAGE_FLAG = "MAIS_MCP_EXTRA_USAGE_ENABLED"


def extra_usage_allowed(owner: str) -> bool:
    """Можно ли владельцу превышать лимит за дополнительную плату.

    В этой волне Extra Usage недоступен всегда: `charge_extra` не
    реализован, поэтому превышение лимита остаётся `quota_exceeded` даже при
    поднятом `MAIS_MCP_EXTRA_USAGE_ENABLED`. Флаг читается только как
    задел следующей волны и намеренно не учитывается.
    """
    _owner(owner)
    os.environ.get(EXTRA_USAGE_FLAG, "false")  # not honored yet
    return False


def _parse_stamp(value: str | None) -> datetime | None:
    """Разобрать ISO 8601 с суффиксом `Z`; пустое значение — `None`."""
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _active_subscription(owner: str) -> dict | None:
    """Текущая строка подписки без побочных эффектов (без создания Free).

    `record_usage` может вызываться раньше `check_limits`; чтение не должно
    само создавать подписку или закрывать истёкшие строки.
    """
    row = _active_row(owner)
    return dict(row) if row is not None else None


def _rollup_bucket(window: str, start: datetime) -> str:
    """Ключ bucket rollup: MSK-дата дня/недели, ISO-начало периода для month.

    Для monthly используется полный ISO-штамп, а не дата: смена тарифа в тот
    же календарный день начинает новый период, и общая дата смешала бы units
    двух разных оплаченных периодов.
    """
    if window == WINDOW_MONTHLY:
        return _iso(start)
    return start.date().isoformat()


def _rollup_targets(
    owner: str, at: datetime, subscription: dict | None = None
) -> dict[str, tuple[datetime, str]]:
    """Окна rollup на момент `at`: `{window: (начало, bucket)}`.

    daily/weekly определяются календарём MSK. monthly добавляется только если
    тариф реально ограничивает месяц (у Free месячного окна нет) — bucket
    равен началу текущего цикла оплаченного периода.
    """
    at = _now(at)
    if subscription is None:
        subscription = _active_subscription(owner)
    starts = {
        WINDOW_DAILY: window_start(WINDOW_DAILY, at),
        WINDOW_WEEKLY: window_start(WINDOW_WEEKLY, at),
    }
    if subscription:
        plan = _plan_for(dict(subscription))
        if window_limit(plan, WINDOW_MONTHLY) is not None:
            anchor = _monthly_anchor(_parse_stamp(subscription.get("period_start")), at)
            if anchor is not None:
                starts[WINDOW_MONTHLY] = anchor
    return {
        window: (start, _rollup_bucket(window, start))
        for window, start in starts.items()
    }


def rollup_buckets(
    owner: str, at: datetime, subscription: dict | None = None
) -> dict[str, str]:
    """Bucket-ключи rollup `{window: bucket}` на момент `at`.

    Один источник истины для записи и чтения: `record_usage` инкрементирует
    ровно эти строки, `check_limits` читает ровно их. `subscription` можно
    передать уже прочитанной строкой, чтобы не делать лишний запрос.
    """
    owner = _owner(owner)
    return {
        window: bucket
        for window, (_start, bucket) in _rollup_targets(
            owner, at, subscription=subscription
        ).items()
    }


def _units_since(owner: str, start: datetime) -> int:
    """Сумма units владельца начиная с начала окна."""
    row = db.query_one(
        "SELECT COALESCE(SUM(units), 0) AS n FROM usage_events"
        " WHERE owner=? AND at>=?",
        (owner, _iso(start)),
    )
    return int(row["n"] or 0)


def _rollup_row(owner: str, window: str, bucket: str):
    """Строка rollup окна или `None`; один SELECT без ленивых эффектов."""
    return db.query_one(
        "SELECT units, calls, cost_rub FROM usage_rollups"
        " WHERE owner=? AND window=? AND bucket=?",
        (owner, window, bucket),
    )


def _window_totals(owner: str, start: datetime) -> tuple[int, int, float]:
    """История окна: `(units, calls, cost_rub)` по `usage_events`."""
    row = db.query_one(
        "SELECT COALESCE(SUM(units), 0) AS units, COUNT(*) AS calls,"
        " COALESCE(SUM(cost_rub), 0) AS cost FROM usage_events"
        " WHERE owner=? AND at>=?",
        (owner, _iso(start)),
    )
    return (
        int(row["units"] or 0),
        int(row["calls"] or 0),
        float(row["cost"] or 0.0),
    )


def _insert_rollup(
    owner: str, window: str, bucket: str, totals: tuple[int, int, float]
) -> None:
    """Ленивая инициализация rollup-строки без перезаписи конкурентной."""
    db.execute(
        "INSERT INTO usage_rollups(owner,window,bucket,units,calls,cost_rub)"
        " VALUES(?,?,?,?,?,?) ON CONFLICT(owner,window,bucket) DO NOTHING",
        (owner, window, bucket, totals[0], totals[1], totals[2]),
    )


def _rollup_units(owner: str, window: str, start: datetime, bucket: str) -> int:
    """Расход окна из rollup; при отсутствии строки — ленивое восстановление.

    Старые данные (события до появления `usage_rollups`) ещё не имеют
    агрегата. Тогда SUM считается один раз по `usage_events`, результат
    сохраняется через `ON CONFLICT DO NOTHING`, и строка перечитывается.
    Конкурентная запись `record_usage` сама инициализирует отсутствующую
    строку вместе с историей, поэтому проигранный конфликт не теряет units.
    """
    row = _rollup_row(owner, window, bucket)
    if row is not None:
        return int(row["units"] or 0)

    totals = _window_totals(owner, start)
    _insert_rollup(owner, window, bucket, totals)
    row = _rollup_row(owner, window, bucket)
    if row is not None:
        return int(row["units"] or 0)
    return totals[0]


def check_limits(
    owner: str,
    action_id: str,
    mode: str = "read",
    now: datetime | None = None,
    context: dict | None = None,
) -> dict:
    """Проверить лимиты тарифа перед вызовом провайдера.

    Окна проверяются от самого узкого к широкому. Для ответа `allowed=True`
    возвращается первое (самое узкое) окно с лимитом, чтобы вызывающий видел
    ближайший сброс. `status`/`reconcile` бесплатны и разрешены всегда.
    Отказ по тарифу возвращает `reason="plan_required"` и `feature` до
    проверки окон: units при этом не списываются.

    `context` — необязательный out-параметр: переданный словарь заполняется
    уже прочитанными подпиской, bucket'ами и rollup-агрегатами. Тот же словарь
    можно передать в `record_usage`/`build_usage_write`, и запись не будет
    повторно читать подписку и наличие rollup-строк. Без контекста поведение
    и SQL прежние.
    """
    owner = _owner(owner)
    now = _now(now)
    # Явное закрытие истёкших подписок до чтения тарифа: лимиты не должны
    # оставаться платными после `period_end`/grace. Уборка ровно одна:
    # `current_subscription` вызывается с `expire=False`.
    expire_subscriptions(now)
    subscription = current_subscription(owner, now, expire=False)
    plan = _plan_for(subscription)
    _notify_renewal(owner, subscription, now)
    units = units_for(action_id, mode)
    if context is not None:
        context.update(
            owner=owner,
            now=now,
            subscription=subscription,
            plan_code=plan["code"],
        )
    result = {
        "allowed": True,
        "plan": plan["code"],
        "window": None,
        "limit": None,
        "used": 0,
        "reset_at": None,
        "units": units,
    }
    if units <= 0:
        return result

    # Feature-гейты идут до окон лимитов: тариф может вообще не включать
    # действие, и тогда units не важны. status/reconcile остаются бесплатными
    # и разрешёнными (units=0 вернулись выше).
    feature = _required_feature(plan["code"], action_id, mode)
    if feature is not None:
        result.update({"allowed": False, "reason": "plan_required", "feature": feature})
        return result

    period_start = _parse_stamp(subscription.get("period_start"))
    monthly_start = _monthly_anchor(period_start, now)
    targets = _rollup_targets(owner, now, subscription=subscription)
    buckets = {
        window: bucket for window, (_start, bucket) in targets.items()
    }
    cached_used: dict[str, int] = {}
    if context is not None:
        # Контекст читает все окна записи один раз: заодно становится
        # известна инициализация отсутствующих строк, поэтому `record_usage`
        # не повторяет SELECT'ы подписки и наличия rollup.
        prepared: list[tuple[str, str, tuple[int, int, float] | None]] = []
        for window, (start, bucket) in targets.items():
            row = _rollup_row(owner, window, bucket)
            if row is not None:
                prepared.append((window, bucket, None))
                cached_used[window] = int(row["units"] or 0)
                continue
            totals = _window_totals(owner, start)
            if window_limit(plan, window) is not None:
                # Окно проверяется лимитом: восстанавливаем строку сразу,
                # как это делает `_rollup_units` без контекста.
                _insert_rollup(owner, window, bucket, totals)
                row = _rollup_row(owner, window, bucket)
                if row is not None:
                    prepared.append((window, bucket, None))
                    cached_used[window] = int(row["units"] or 0)
                    continue
            prepared.append((window, bucket, totals))
            cached_used[window] = totals[0]
        context.update(
            targets=targets,
            buckets=buckets,
            prepared=prepared,
            units=dict(cached_used),
        )
    reported = False
    reached = []
    for window in LIMIT_WINDOWS:
        limit = window_limit(plan, window)
        if limit is None:
            continue
        if window == WINDOW_MONTHLY and monthly_start is None:
            continue
        start = window_start(window, now, monthly_start)
        # O(1): одна строка агрегата вместо SUM(units) по всей истории окна.
        bucket = buckets.get(window) or _rollup_bucket(window, start)
        if window in cached_used:
            used = cached_used[window]
        else:
            used = _rollup_units(owner, window, start, bucket)
        status = {
            "window": window,
            "limit": limit,
            "used": used,
            "reset_at": next_reset(window, now, monthly_start),
        }
        if not reported:
            result.update(status)
            reported = True
        if used + units > limit:
            result.update(status)
            result["allowed"] = False
            # Блокировка — повод для предупреждения на 80/100%. Считаем
            # расход, который был бы после вызова: иначе 100% не появится,
            # пока следующий запрос не увидит уже исчерпанное окно.
            would_be = min(used + units, limit)
            _notify_limits(owner, [(window, would_be, limit)], now)
            return result
        reached.append((window, used, limit))
    # Разрешённый вызов пишет предупреждение только на 80% и выше;
    # limit_warning сам отбрасывает окна ниже порога и дубликаты за сутки.
    _notify_limits(owner, reached, now)
    return result


def _limited_windows(
    owner: str, now: datetime, subscription: dict | None = None
) -> tuple[dict, dict, dict[str, tuple[datetime, str, int]]]:
    """Окна с лимитом тарифа: (subscription, plan, {window:(start,bucket,limit)})."""
    owner = _owner(owner)
    now = _now(now)
    if subscription is None:
        subscription = current_subscription(owner, now, expire=False)
    plan = _plan_for(subscription)
    period_start = _parse_stamp(subscription.get("period_start"))
    monthly_start = _monthly_anchor(period_start, now)
    targets = _rollup_targets(owner, now, subscription=subscription)
    limited: dict[str, tuple[datetime, str, int]] = {}
    for window in LIMIT_WINDOWS:
        limit = window_limit(plan, window)
        if limit is None:
            continue
        if window == WINDOW_MONTHLY and monthly_start is None:
            continue
        start, bucket = targets[window]
        limited[window] = (start, bucket, int(limit))
    return subscription, plan, limited


def reserve_usage(
    owner: str,
    source: str | None = None,
    units: int | None = None,
    *,
    action_id: str = "",
    mode: str = "read",
    now: datetime | None = None,
    cost_rub: float = 0.0,
    context: dict | None = None,
    window: str | None = None,
    bucket: str | None = None,
    limit: int | None = None,
) -> dict:
    """Атомарно зарезервировать units в rollup ДО вызова провайдера.

    Для каждого ограниченного окна выполняется условный UPDATE:
    `units = units + ? WHERE ... AND units + ? <= limit`.
    rowcount==1 => окно зарезервировано; rowcount==0 => quota_exceeded.
    Все окна резервируются в одной IMMEDIATE-транзакции; при отказе
    предыдущие инкременты откатываются.

    Схема rollup — (owner, window, bucket) без колонки source/limit,
    поэтому `source` принимается для совместимости сигнатуры, а лимит
    берётся из тарифа (как в check_limits). На успех возвращается
    reservation-контекст для compensate_usage/finalize_usage.

    Поддерживает прямой режим (window/bucket/limit заданы явно) и режим
    по action_id/mode (лимиты и окна берутся из тарифа).
    """
    owner = _owner(owner)
    now = _now(now)
    if units is None:
        units = units_for(action_id, mode)
    units = max(int(units or 0), 0)
    cost = float(cost_rub or 0.0)
    action = str(action_id or source or "")
    source_code = str(source or action_id or "").split(".")[0]

    # Прямой режим: явный window/bucket/limit (используется тестами/низкоуровнево).
    if window is not None and bucket is not None and limit is not None:
        reservation = {
            "owner": owner,
            "units": units,
            "cost_rub": cost,
            "source": source_code,
            "action_id": action,
            "at": _iso(now),
            "windows": [{"window": window, "bucket": bucket, "limit": int(limit)}],
        }
        if units <= 0:
            return {"allowed": True, "reserved": False, "units": units, "reservation": reservation}
        with _write_transaction() as con:
            row = con.execute(
                "SELECT units FROM usage_rollups WHERE owner=? AND window=? AND bucket=?",
                (owner, window, bucket),
            ).fetchone()
            if row is None:
                con.execute(
                    "INSERT INTO usage_rollups(owner,window,bucket,units,calls,cost_rub)"
                    " VALUES(?,?,?,?,?,?) ON CONFLICT(owner,window,bucket) DO NOTHING",
                    (owner, window, bucket, 0, 0, 0.0),
                )
                row = con.execute(
                    "SELECT units FROM usage_rollups WHERE owner=? AND window=? AND bucket=?",
                    (owner, window, bucket),
                ).fetchone()
            used = int((row["units"] if row is not None else 0) or 0)
            cur = con.execute(
                "UPDATE usage_rollups SET units=units+?, calls=calls+1, cost_rub=cost_rub+?"
                " WHERE owner=? AND window=? AND bucket=? AND units+?<=?",
                (units, cost, owner, window, bucket, units, int(limit)),
            )
            if cur.rowcount != 1:
                con.rollback()
                return {
                    "allowed": False,
                    "reserved": False,
                    "window": window,
                    "limit": int(limit),
                    "used": used,
                    "units": units,
                    "reservation": reservation,
                }
        return {
            "allowed": True,
            "reserved": True,
            "window": window,
            "limit": int(limit),
            "used": used + units,
            "units": units,
            "reservation": reservation,
        }

    expire_subscriptions(now)
    subscription = current_subscription(owner, now, expire=False)
    plan = _plan_for(subscription)
    _notify_renewal(owner, subscription, now)

    result = {
        "allowed": True,
        "reserved": False,
        "plan": plan["code"],
        "window": None,
        "limit": None,
        "used": 0,
        "reset_at": None,
        "units": units,
        "cost_rub": cost,
        "owner": owner,
        "source": source_code,
        "action_id": action,
        "mode": mode,
        "at": _iso(now),
    }
    if context is not None:
        context.update(result, subscription=subscription)

    if units <= 0:
        return result

    feature = _required_feature(plan["code"], action, mode)
    if feature is not None:
        result.update({"allowed": False, "reason": "plan_required", "feature": feature})
        if context is not None:
            context.update(result)
        return result

    period_start = _parse_stamp(subscription.get("period_start"))
    monthly_start = _monthly_anchor(period_start, now)
    targets = _rollup_targets(owner, now, subscription=subscription)

    limited: list[tuple[str, datetime, str, int]] = []
    for win in LIMIT_WINDOWS:
        lim = window_limit(plan, win)
        if lim is None:
            continue
        if win == WINDOW_MONTHLY and monthly_start is None:
            continue
        start, buck = targets[win]
        limited.append((win, start, buck, int(lim)))

    # Нет ограниченных окон (безлимитный план) — резерв не нужен.
    if not limited:
        if context is not None:
            context.update(result, targets=targets, buckets={w: b for w, (_s, b) in targets.items()})
        return result

    with _write_transaction() as con:
        for win, start, buck, lim in limited:
            row = con.execute(
                "SELECT units FROM usage_rollups WHERE owner=? AND window=? AND bucket=?",
                (owner, win, buck),
            ).fetchone()
            if row is None:
                totals = _window_totals_on(con, owner, start)
                con.execute(
                    "INSERT INTO usage_rollups(owner,window,bucket,units,calls,cost_rub)"
                    " VALUES(?,?,?,?,?,?) ON CONFLICT(owner,window,bucket) DO NOTHING",
                    (owner, win, buck, totals[0], totals[1], totals[2]),
                )
                row = con.execute(
                    "SELECT units FROM usage_rollups WHERE owner=? AND window=? AND bucket=?",
                    (owner, win, buck),
                ).fetchone()
            used = int((row["units"] if row is not None else 0) or 0)
            # Атомарный debit: условие в WHERE не даёт превысить лимит.
            cur = con.execute(
                "UPDATE usage_rollups SET units=units+?, calls=calls+1, cost_rub=cost_rub+?"
                " WHERE owner=? AND window=? AND bucket=? AND units+?<=?",
                (units, cost, owner, win, buck, units, lim),
            )
            if cur.rowcount != 1:
                con.rollback()
                # used может быть stale, если row был None и totals были вставлены конкурентно;
                # перечитаем best-effort вне транзакции не нужно - мы в rollback.
                result.update(
                    {
                        "allowed": False,
                        "reserved": False,
                        "window": win,
                        "limit": lim,
                        "used": used,
                        "reset_at": next_reset(win, now, monthly_start),
                    }
                )
                would_be = min(used + units, lim)
                _notify_limits(owner, [(win, would_be, lim)], now)
                if context is not None:
                    context.update(result)
                return result

    reservation = {
        "owner": owner,
        "units": units,
        "cost_rub": cost,
        "source": source_code,
        "action_id": action,
        "at": _iso(now),
        "windows": [
            {"window": w, "bucket": b, "start": _iso(s), "limit": lim}
            for (w, s, b, lim) in limited
        ],
        "targets": {w: (_iso(s), b) for (w, s, b, _lim) in limited},
    }
    first = limited[0]
    first_row = _rollup_row(owner, first[0], first[2])
    first_used = int((first_row["units"] if first_row else 0) or 0)
    result.update(
        {
            "allowed": True,
            "reserved": True,
            "window": first[0],
            "limit": first[3],
            "used": first_used,
            "reset_at": next_reset(first[0], now, monthly_start),
            "reservation": reservation,
        }
    )
    if context is not None:
        context.update(result, targets=targets, buckets={w: b for w, (_s, b) in targets.items()})
    return result


def compensate_usage(
    reservation_or_owner: dict | str | None = None,
    source: str | None = None,
    units: int | None = None,
    *,
    owner: str | None = None,
    reservation: dict | None = None,
    windows: list[dict] | None = None,
    cost_rub: float | None = None,
    window: str | None = None,
    bucket: str | None = None,
) -> dict:
    """Компенсировать резерв: откатить units в rollup с guard `units>=0`.

    Принимает reservation dict от reserve_usage или явные аргументы
    (owner/source/units/window/bucket). Возвращает число компенсированных окон.
    """
    if reservation is None and isinstance(reservation_or_owner, dict):
        reservation = reservation_or_owner
        reservation_or_owner = None
    if reservation is None:
        reservation = {}
    owner = _owner(str(owner or reservation.get("owner") or reservation_or_owner or ""))
    units = max(int((reservation.get("units") if units is None else units) or 0), 0)
    cost = float((reservation.get("cost_rub") if cost_rub is None else cost_rub) or 0.0)
    entries = windows or reservation.get("windows") or []
    if not entries and window and bucket:
        entries = [{"window": window, "bucket": bucket}]
    if units <= 0 or not entries:
        return {"compensated": 0, "owner": owner, "units": units}

    compensated = 0
    with _write_transaction() as con:
        for entry in entries:
            window = entry["window"]
            bucket = entry["bucket"]
            cur = con.execute(
                "UPDATE usage_rollups SET units=units-?, calls=CASE WHEN calls>0 THEN calls-1 ELSE 0 END,"
                " cost_rub=CASE WHEN cost_rub>=? THEN cost_rub-? ELSE 0 END"
                " WHERE owner=? AND window=? AND bucket=? AND units>=?",
                (units, cost, cost, owner, window, bucket, units),
            )
            if cur.rowcount == 1:
                compensated += 1
    return {"compensated": compensated, "owner": owner, "units": units}


def finalize_usage(
    reservation: dict,
    *,
    outcome: str,
    request_id: str | None = None,
) -> None:
    """Записать usage_event после резерва без повторного инкремента rollup.

    Инвариант: reserve увеличил rollup на units, finalize добавляет событие
    на те же units => rollup == Σ events. При провале вызывается
    compensate_usage (rollup -= units) и finalize_usage с units=0.
    """
    owner = _owner(str(reservation.get("owner") or ""))
    units = max(int(reservation.get("units") or 0), 0)
    cost = float(reservation.get("cost_rub") or 0.0)
    action_id = str(reservation.get("action_id") or "")
    source_code = str(reservation.get("source") or action_id.split(".")[0])
    stamp = str(reservation.get("at") or _iso(_now(None)))
    with _write_transaction() as con:
        con.execute(
            "INSERT INTO usage_events(owner,at,action_id,source,units,cost_rub,outcome,"
            "request_id) VALUES(?,?,?,?,?,?,?,?)",
            (owner, stamp, action_id, source_code, units, cost, outcome, request_id),
        )


def _window_totals_on(con: sqlite3.Connection, owner: str, start: datetime) -> tuple[int, int, float]:
    """История окна (units,calls,cost) внутри переданного соединения."""
    row = con.execute(
        "SELECT COALESCE(SUM(units), 0) AS units, COUNT(*) AS calls,"
        " COALESCE(SUM(cost_rub), 0) AS cost FROM usage_events"
        " WHERE owner=? AND at>=?",
        (owner, _iso(start)),
    ).fetchone()
    return (
        int(row["units"] or 0),
        int(row["calls"] or 0),
        float(row["cost"] or 0.0),
    )


def _usage_rollup_plan(
    owner: str, now: datetime, context: dict | None
) -> tuple[
    dict[str, tuple[datetime, str]],
    list[tuple[str, str, tuple[int, int, float] | None]],
]:
    """Окна и подготовленные rollup-строки для записи usage.

    Контекст `check_limits` переиспользуется, только если окна на момент
    записи совпали: иначе bucket успел смениться и план читается заново.
    Подписка из контекста всё равно экономит SELECT.
    """
    subscription = context.get("subscription") if context else None
    targets = _rollup_targets(
        owner,
        now,
        subscription=subscription if isinstance(subscription, dict) else None,
    )
    if context is not None and targets == context.get("targets"):
        prepared = context.get("prepared") or []
        if len(prepared) == len(targets):
            return targets, list(prepared)
    return targets, _prepared_rollups(owner, targets)


def build_usage_write(
    owner: str,
    action_id: str,
    source: str | None,
    units: int,
    cost_rub: float,
    outcome: str,
    request_id: str | None = None,
    *,
    context: dict | None = None,
    increment_rollup: bool = True,
) -> Callable[[sqlite3.Connection], None]:
    """Собрать write-функцию usage без обращений к БД в writer-потоке.

    Все чтения (наличие rollup-строк и история окна для ленивой
    инициализации) выполняются здесь, при построении. Возвращённая функция
    только пишет `usage_events` и UPSERT'ит `usage_rollups`, поэтому её можно
    объединить с аудитом в один `submit_many` и один коммит.

    `increment_rollup=False` — только событие (rollup уже зарезервирован).

    `context` — результат `check_limits(context=...)`: подписка, bucket'ы и
    наличие rollup-строк уже прочитаны, повторные SELECT'ы не нужны. Если
    момент записи попал в другое окно (например, через полночь MSK), план
    окон пересчитывается, чтобы событие не попало в чужой bucket.

    Отказ по тарифу (`outcome="plan_required"`) не расходует units: это
    отказ до вызова провайдера.
    """
    owner = _owner(owner)
    if outcome == "plan_required":
        units = 0
    units = max(int(units or 0), 0)
    cost = float(cost_rub or 0.0)
    source_code = str(source or action_id or "").split(".")[0]
    now = datetime.now(timezone.utc)
    stamp = _iso(now)
    targets, prepared = (None, [])
    if increment_rollup:
        targets, prepared = _usage_rollup_plan(owner, now, context)

    def write(con: sqlite3.Connection) -> None:
        if increment_rollup:
            _write_usage_on(
                con,
                owner=owner,
                stamp=stamp,
                action_id=action_id,
                source_code=source_code,
                units=units,
                cost=cost,
                outcome=outcome,
                request_id=request_id,
                prepared=prepared,
            )
            return
        # Rollup уже зарезервирован до вызова провайдера: пишем только событие,
        # чтобы сохранить инвариант rollup == Σ usage_events.
        con.execute(
            "INSERT INTO usage_events(owner,at,action_id,source,units,cost_rub,outcome,"
            "request_id) VALUES(?,?,?,?,?,?,?,?)",
            (owner, stamp, action_id, source_code, units, cost, outcome, request_id),
        )

    return write


def record_usage(
    owner: str,
    action_id: str,
    mode: str,
    outcome: str,
    units: int | None = None,
    cost_rub: float = 0.0,
    request_id: str | None = None,
    source: str | None = None,
    *,
    context: dict | None = None,
    increment_rollup: bool = True,
) -> None:
    """Записать usage-событие и инкремент rollup одной транзакцией.

    `units=None` означает стоимость по каталогу (`units_for`). Нулевые
    события (status/reconcile) пишутся намеренно: activity видит вызовы,
    но лимиты не тратятся.

    Запись идёт через батчевый writer телеметрии: построение записи
    (`build_usage_write`) выполняет все чтения до постановки в очередь, а в
    writer уходит одна функция с INSERT события и UPDATE/INSERT агрегатов.
    Пачка коммитится group commit, что убирает сериализацию `BEGIN IMMEDIATE`
    на каждом вызове. `wait=True` сохраняет read-after-write: после возврата
    строка уже закоммичена (иначе `check_limits` и activity сразу после
    вызова видели бы устаревшие данные). Флаг
    `MAIS_MCP_TELEMETRY_ASYNC=0` возвращает прежнюю прямую запись.

    Ленивая инициализация отсутствующей rollup-строки суммой истории остаётся
    безопасной: запись идёт UPSERT'ом, поэтому конкурирующее событие, успевшее
    создать строку, не перезаписывается и units не теряются.

    `check_limits` по-прежнему проверяет лимит до записи события: несколько
    параллельных вызовов, прошедших проверку до коммита, могут дать
    небольшой overshoot. Это существующая гонка check-then-record, она не
    увеличивается намеренно (writer лишь уменьшает окно видимости).

    `context` — результат `check_limits(context=...)`: подписка и наличие
    rollup-строк уже прочитаны, повторные SELECT'ы пропускаются.
    """
    if units is None:
        units = units_for(action_id, mode)
    write = build_usage_write(
        owner,
        action_id,
        source,
        units,
        cost_rub,
        outcome,
        request_id=request_id,
        context=context,
        increment_rollup=increment_rollup,
    )
    if telemetry_writer.telemetry_async():
        telemetry_writer.get_writer().submit(write, wait=True)
        return
    with _write_transaction() as con:
        write(con)


def _prepared_rollups(
    owner: str, targets: dict[str, tuple[datetime, str]]
) -> list[tuple[str, str, tuple[int, int, float] | None]]:
    """Прочитать всё, что нужно для записи rollup, ДО очереди writer'а.

    Для существующей строки достаточно факта наличия; для отсутствующей —
    сумма истории окна, которой она инициализируется. Сама запись потом
    идёт в writer-потоке, где никаких чтений подписки/истории уже нет.
    """
    prepared: list[tuple[str, str, tuple[int, int, float] | None]] = []
    for window, (start, bucket) in targets.items():
        existing = db.query_one(
            "SELECT 1 FROM usage_rollups WHERE owner=? AND window=? AND bucket=?",
            (owner, window, bucket),
        )
        totals = None
        if existing is None:
            row = db.query_one(
                "SELECT COALESCE(SUM(units), 0) AS units, COUNT(*) AS calls,"
                " COALESCE(SUM(cost_rub), 0) AS cost FROM usage_events"
                " WHERE owner=? AND at>=?",
                (owner, _iso(start)),
            )
            totals = (
                int(row["units"] or 0),
                int(row["calls"] or 0),
                float(row["cost"] or 0.0),
            )
        prepared.append((window, bucket, totals))
    return prepared


def _write_usage_on(
    con: sqlite3.Connection,
    *,
    owner: str,
    stamp: str,
    action_id: str,
    source_code: str,
    units: int,
    cost: float,
    outcome: str,
    request_id: str | None,
    prepared: list[tuple[str, str, tuple[int, int, float] | None]],
) -> None:
    """INSERT события и инкремент rollup в уже открытой транзакции.

    Одна UPSERT-строка на окно вместо SELECT+INSERT+UPDATE: меньше работы
    writer-потока на событие (он общий для всех вызовов). Если строки ещё нет,
    INSERT кладёт историю окна (`totals`) плюс текущее событие; если строка
    появилась параллельно — `DO UPDATE` инкрементирует её, не перезаписывая
    чужие units.
    """
    for window, bucket, totals in prepared:
        if totals is None:
            values = (owner, window, bucket, units, 1, cost)
        else:
            values = (
                owner, window, bucket, totals[0] + units, totals[1] + 1,
                totals[2] + cost,
            )
        con.execute(
            "INSERT INTO usage_rollups(owner,window,bucket,units,calls,cost_rub)"
            " VALUES(?,?,?,?,?,?)"
            " ON CONFLICT(owner,window,bucket) DO UPDATE SET"
            " units=units+?, calls=calls+1, cost_rub=cost_rub+?",
            values + (units, cost),
        )
    con.execute(
        "INSERT INTO usage_events(owner,at,action_id,source,units,cost_rub,outcome,"
        "request_id) VALUES(?,?,?,?,?,?,?,?)",
        (owner, stamp, action_id, source_code, units, cost, outcome, request_id),
    )


def _usage_day(value: str | None) -> str | None:
    """Дата usage-события по MSK: те же сутки, что и дневной лимит."""
    parsed = _parse_stamp(value)
    if parsed is None:
        return None
    return parsed.astimezone(MSK).date().isoformat()


def _usage_share(value: int, whole: int) -> float:
    """Доля в процентах с одним знаком; нулевая база — 0.0."""
    return round(value / whole * 100, 1) if whole else 0.0


def _limit_summary(owner: str, plan: dict, subscription: dict, now: datetime) -> list:
    """Действующие окна лимитов с расходом и моментом сброса."""
    period_start = _parse_stamp(subscription.get("period_start"))
    monthly_start = _monthly_anchor(period_start, now)
    limits = []
    for window in LIMIT_WINDOWS:
        limit = window_limit(plan, window)
        if limit is None:
            continue
        if window == WINDOW_MONTHLY and monthly_start is None:
            continue
        start = window_start(window, now, monthly_start)
        used = _units_since(owner, start)
        limits.append(
            {
                "window": window,
                "label": LIMIT_LABELS[window],
                "limit": limit,
                "used": used,
                "remaining": max(limit - used, 0),
                "pct": _usage_share(used, limit),
                "reset_at": next_reset(window, now, monthly_start),
            }
        )
    return limits


def usage_summary(owner: str, days: int = 30) -> dict:
    """Активность владельца за период: дни, источники, действия и лимиты.

    Читает только `usage_events` (не `audit_events`), поэтому сумма совпадает
    с тем, что списывает `check_limits`. Сутки считаются по MSK — там же,
    где начинается дневное окно лимита. Возвращает агрегаты без owner и без
    содержимого запросов.
    """
    owner = _owner(owner)
    try:
        days = int(days)
    except (TypeError, ValueError):
        raise ValueError("days must be a positive integer") from None
    if days <= 0:
        raise ValueError("days must be a positive integer")

    now = _now(None)
    subscription = current_subscription(owner, now)
    plan = _plan_for(subscription)
    today = now.astimezone(MSK).date()
    day_list = [
        (today - timedelta(days=offset)).isoformat()
        for offset in range(days - 1, -1, -1)
    ]
    window_start_at = window_start(WINDOW_DAILY, now) - timedelta(days=days - 1)
    rows = db.query(
        "SELECT at, action_id, source, units, cost_rub FROM usage_events"
        " WHERE owner=? AND at>=? ORDER BY at",
        (owner, _iso(window_start_at)),
    )

    daily: dict[str, dict[str, int]] = {day: {} for day in day_list}
    by_source: dict[str, dict[str, int]] = {}
    by_action: dict[str, dict[str, int]] = {}
    total_units = 0
    total_calls = 0
    total_cost = 0.0
    for row in rows:
        units = max(int(row["units"] or 0), 0)
        action_id = str(row["action_id"] or "")
        source = str(row["source"] or action_id.split(".")[0])
        total_units += units
        total_calls += 1
        total_cost += float(row["cost_rub"] or 0.0)

        bucket = by_source.setdefault(source, {"units": 0, "calls": 0})
        bucket["units"] += units
        bucket["calls"] += 1
        if action_id:
            action = by_action.setdefault(action_id, {"units": 0, "calls": 0})
            action["units"] += units
            action["calls"] += 1

        day = _usage_day(row["at"])
        if day in daily:
            daily[day][source] = daily[day].get(source, 0) + units

    source_rows = [
        {
            "code": code,
            "label": SOURCE_LABELS.get(code, code),
            "units": values["units"],
            "calls": values["calls"],
            "share": _usage_share(values["units"], total_units),
        }
        for code, values in sorted(
            by_source.items(), key=lambda item: (-item[1]["units"], item[0])
        )
    ]
    action_rows = [
        {
            "action_id": action_id,
            "units": values["units"],
            "calls": values["calls"],
            "share": _usage_share(values["units"], total_units),
        }
        for action_id, values in sorted(
            by_action.items(),
            key=lambda item: (-item[1]["units"], -item[1]["calls"], item[0]),
        )[:USAGE_TOP_ACTIONS]
    ]

    return {
        "days": [
            {
                "date": day,
                "total": sum(daily[day].values()),
                "sources": dict(daily[day]),
            }
            for day in day_list
        ],
        "totals": {
            "units": total_units,
            "calls": total_calls,
            "cost_rub": round(total_cost, 2),
            "active_days": sum(1 for payload in daily.values() if any(payload.values())),
        },
        "by_source": source_rows,
        "by_action": action_rows,
        "limits": _limit_summary(owner, plan, subscription, now),
        "plan": plan,
        # owner/subscription_id — внутренние ключи: страница и JSON их не отдают.
        "subscription": {
            key: value
            for key, value in dict(subscription).items()
            if key not in ("owner", "subscription_id")
        },
    }


def payments_for(owner: str, limit: int = USAGE_TOP_PAYMENTS) -> list[dict]:
    """Платежи владельца без секретов провайдера и хешей callback.

    `external_id` и `raw_sha256` остаются в аудит-слое и не попадают ни в
    страницу, ни в JSON. `amount_rub` — целые копейки (историческое имя
    колонки), поэтому в ответ добавлен явный `amount_unit`.
    """
    owner = _owner(owner)
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        raise ValueError("limit must be a positive integer") from None
    if limit <= 0:
        raise ValueError("limit must be a positive integer")
    rows = db.query(
        "SELECT payment_id, provider, amount_rub, status, kind, plan_code,"
        " created_at, paid_at FROM payments WHERE owner=?"
        " ORDER BY created_at DESC, rowid DESC LIMIT ?",
        (owner, limit),
    )
    return [dict(row, amount_unit="kopecks") for row in rows]


def _rubles_from_kopecks(value: int) -> int:
    """Сумма в копейках → целые рубли (округление вниз).

    Админка не показывает дробные рубли: копейки отбрасываются, чтобы
    агрегат не выглядел точнее, чем он есть.
    """
    return int(value or 0) // 100


def _current_subscriptions() -> dict[str, dict]:
    """Текущая подписка каждого владельца: `active` важнее `past_due`.

    Уникальный индекс гарантирует одну `active` строку на owner; `past_due`
    строка — это та же подписка в grace-периоде. Сортировка повторяет
    `_CURRENT_ROW_SQL`, чтобы админка видела ту же строку, что и сервис.
    """
    rows = db.query(
        "SELECT * FROM subscriptions WHERE status IN (?,?)"
        " ORDER BY CASE status WHEN ? THEN 0 ELSE 1 END, started_at DESC, rowid DESC",
        (STATUS_ACTIVE, STATUS_PAST_DUE, STATUS_ACTIVE),
    )
    current: dict[str, dict] = {}
    for row in rows:
        current.setdefault(row["owner"], dict(row))
    return current


def _usage_by_owner(start: datetime) -> dict[str, int]:
    """Сумма units по владельцам начиная с `start`."""
    # INDEXED BY: без подсказки SQLite выбирает idx_usage_owner_at и сканирует
    # все owner; админскому срезу нужен range scan по времени.
    rows = db.query(
        "SELECT owner, COALESCE(SUM(units), 0) AS n FROM usage_events"
        " INDEXED BY idx_usage_at WHERE at>=? GROUP BY owner",
        (_iso(start),),
    )
    return {row["owner"]: int(row["n"] or 0) for row in rows}


def _payments_total(start: datetime) -> int:
    """Сумма успешных платежей (в копейках) начиная с `start`."""
    row = db.query_one(
        "SELECT COALESCE(SUM(amount_rub), 0) AS n FROM payments"
        " WHERE status=? AND COALESCE(NULLIF(paid_at, ''), created_at)>=?",
        (PAYMENT_SUCCEEDED, _iso(start)),
    )
    return int(row["n"] or 0)



def reconcile_payments(
    provider: object | None = None,
    now: datetime | None = None,
    limit: int = 100,
) -> dict:
    """D6 reconciliation: close paid-but-not-applied window.

    - Pulls provider status for pending/unknown rows when provider is given.
    - Applies payments in `paid` state exactly once (idempotent).
    - Safe to run as cron/manual job; returns counters for observability.

    `provider` is a PaymentProvider-like object with `fetch_status(external_id)`.
    """
    now = _now(now)
    report = {
        "checked": 0,
        "applied": 0,
        "repaired": 0,
        "duplicates": 0,
        "failed": 0,
        "skipped": 0,
    }
    rows = db.query(
        "SELECT * FROM payments WHERE status IN (?,?,?,?) ORDER BY created_at LIMIT ?",
        (PAYMENT_PAID, PAYMENT_PENDING, PAYMENT_SUCCEEDED, PAYMENT_UNKNOWN, int(limit)),
    )
    for row in rows:
        report["checked"] += 1
        payment = dict(row)
        status = str(payment.get("status") or "")

        # Provider pull for non-confirmed records.
        if provider is not None and status in (PAYMENT_PENDING, PAYMENT_UNKNOWN) and payment.get("external_id"):
            try:
                fetched = provider.fetch_status(str(payment["external_id"]))
            except Exception:
                log.exception("reconcile fetch failed payment_id=%s", payment.get("payment_id"))
                report["failed"] += 1
                continue
            fetched_status = str((fetched or {}).get("status") or "").lower()
            if fetched_status not in (PAYMENT_SUCCEEDED, PAYMENT_PAID, "succeeded", "paid"):
                report["skipped"] += 1
                continue
            # Normalize into apply_payment event.
            event = {
                "payment_id": payment.get("payment_id"),
                "external_id": payment.get("external_id"),
                "owner": payment.get("owner"),
                "plan_code": payment.get("plan_code"),
                "amount_rub": payment.get("amount_rub"),
                "status": PAYMENT_SUCCEEDED,
                "provider": payment.get("provider") or "fake",
                "paid_at": payment.get("paid_at") or _iso(now),
                "raw_sha256": payment.get("raw_sha256"),
            }
            res = apply_payment(event)
            if res.get("applied") or res.get("activated") or res.get("plan_changed"):
                report["applied"] += 1
            elif res.get("reason") == "duplicate":
                report["duplicates"] += 1
            elif res.get("reason") == "activation_failed":
                report["failed"] += 1
            else:
                report["skipped"] += 1
            continue

        if status in (PAYMENT_PAID, PAYMENT_SUCCEEDED):
            # Succeeded may be legacy-applied or a stuck row; _activate/_repair is idempotent.
            if status == PAYMENT_SUCCEEDED:
                try:
                    repaired = _repair_activation(payment)
                except Exception:
                    log.exception("reconcile repair failed payment_id=%s", payment.get("payment_id"))
                    report["failed"] += 1
                    continue
                if repaired:
                    report["repaired"] += 1
                else:
                    report["duplicates"] += 1
                continue
            res = _activate_paid_payment(payment, now)
            if res.get("applied"):
                report["applied"] += 1
            elif res.get("reason") == "activation_failed":
                report["failed"] += 1
            else:
                report["skipped"] += 1
            continue

        report["skipped"] += 1
    return report

def admin_overview(now: datetime | None = None) -> dict:
    """Подписки и выручка для `/admin/billing`: агрегаты и строки владельцев.

    MRR — сумма `price_rub` только действующих платных подписок (`active`).
    Free не считается выручкой, а `past_due` отчитывается отдельно, хотя
    платные лимиты в grace-периоде ещё действуют.

    В строке владельца только логин (`owner`), тариф, статус, конец периода и
    units за 30 дней. Email, имя, токены, `external_id` и хеши платежей сюда
    не попадают. Владельцы без текущей подписки в таблицу не входят: это
    отчёт по подпискам, а не по всем зарегистрированным пользователям.
    """
    now = _now(now)
    expire_subscriptions(now)
    start = now - timedelta(days=ADMIN_PERIOD_DAYS)
    current = _current_subscriptions()
    usage = _usage_by_owner(start)

    active_paid = free = past_due = mrr = 0
    owners = []
    for owner, row in current.items():
        plan = _plan_for(row)
        price = int(plan["price_rub"] or 0)
        if row["status"] == STATUS_PAST_DUE:
            past_due += 1
            priority = 0
        elif price > 0:
            active_paid += 1
            mrr += price
            priority = 1
        else:
            free += 1
            priority = 2
        owners.append(
            {
                "owner": owner,
                "plan": plan["code"],
                "status": row["status"],
                "period_end": row["period_end"] or None,
                "usage_30d": usage.get(owner, 0),
                "_priority": priority,
            }
        )
    owners.sort(key=lambda item: (item["_priority"], -item["usage_30d"], item["owner"]))
    for item in owners:
        del item["_priority"]

    return {
        "active_paid": active_paid,
        "free": free,
        "mrr_rub": mrr,
        "past_due": past_due,
        "payments_30d": _rubles_from_kopecks(_payments_total(start)),
        "owners": owners,
    }


def _payment_matches(existing: dict, owner: str, plan_code: str, amount: int) -> bool:
    """Созданный ранее платёж относится к тому же owner/плану/сумме."""
    return (
        existing.get("owner") == owner
        and existing.get("plan_code") == plan_code
        and int(existing.get("amount_rub") or 0) == amount
    )


def _find_payment(external_id: str, payment_id: str = "") -> dict | None:
    """Idempotency key: provider_payment_id (external_id) or payment_id."""
    row = payment_by_external_id(external_id) if external_id else None
    if row is None and payment_id:
        row = payment_by_id(payment_id)
    return row


def _mark_payment_status(payment_id: str, status: str, *, paid_at: str | None = None, raw_sha256: str | None = None) -> None:
    fields = ["status=?"]
    args: list = [status]
    if paid_at is not None:
        fields.append("paid_at=?")
        args.append(paid_at)
    if raw_sha256 is not None:
        fields.append("raw_sha256=?")
        args.append(raw_sha256)
    args.append(payment_id)
    db.execute(f"UPDATE payments SET {', '.join(fields)} WHERE payment_id=?", tuple(args))


def _activate_paid_payment(payment: dict, now: datetime | None = None) -> dict:
    """Apply subscription for a paid (money-confirmed) payment.

    Atomically claims paid->applied transition so parallel workers cannot both
    apply. On activation failure the record is returned to paid for
    reconciliation (D6).
    """
    owner = str(payment.get("owner") or "")
    plan_code = str(payment.get("plan_code") or "")
    if not owner or not plan_code:
        return {"applied": False, "reason": "invalid_event", "plan_changed": False}
    try:
        plan = _paid_plan(plan_code)
    except ValueError:
        _mark_payment_status(payment["payment_id"], PAYMENT_FAILED)
        return {"applied": False, "reason": "invalid_plan", "plan_changed": False}

    # Claim the payment atomically: only one worker may activate.
    with _write_transaction() as con:
        cur = con.execute(
            "UPDATE payments SET status=? WHERE payment_id=? AND status=?",
            (PAYMENT_SUCCEEDED, payment["payment_id"], PAYMENT_PAID),
        )
        if cur.rowcount == 0:
            row = con.execute(
                "SELECT status FROM payments WHERE payment_id=?", (payment["payment_id"],)
            ).fetchone()
            st = str(row["status"]) if row else ""
            if st in APPLIED_STATES:
                return {"applied": False, "reason": "duplicate", "plan_changed": False}
            return {"applied": False, "reason": "invalid_state", "plan_changed": False}

    when = _now(now)
    before = _active_row(owner)
    try:
        subscribe(owner, plan["code"], when)
    except Exception:
        # D6: return to paid for reconciliation (money fact remains).
        log.exception("payment activation failed payment_id=%s owner=%s", payment.get("payment_id"), owner)
        try:
            _mark_payment_status(payment["payment_id"], PAYMENT_PAID)
        except Exception:
            log.exception("payment rollback-to-paid failed payment_id=%s", payment.get("payment_id"))
        return {"applied": False, "reason": "activation_failed", "plan_changed": False}

    after = _active_row(owner)
    plan_changed = bool(after is not None and (before is None or before["plan_code"] != after["plan_code"]))
    result: dict = {"applied": True, "plan_changed": plan_changed}
    if after is not None and after["plan_code"] != plan["code"]:
        result["reason"] = "plan_kept"
    _notify_receipt(owner, payment["payment_id"])
    return result


def _rollback_payment(external_id: str, had_pending: bool) -> None:
    """Вернуть платёж в исходное состояние, если активация не удалась.

    `paid_at` и `raw_sha256` не стираются: это аудит подтверждённой оплаты,
    даже если подписка ещё не активирована.
    """
    try:
        if had_pending:
            db.execute(
                "UPDATE payments SET status='pending'"
                " WHERE external_id=? AND status=?",
                (external_id, PAYMENT_SUCCEEDED),
            )
        else:
            db.execute("DELETE FROM payments WHERE external_id=?", (external_id,))
    except Exception:  # pragma: no cover - компенсация не должна маскировать ошибку
        pass


def _repair_activation(payment: dict) -> bool:
    """Довести до подписки платёж, у которого оплата уже записана.

    Так закрывается окно между `status='succeeded'` и `subscribe`: повторный
    callback не теряет оплату. Free-подписку (созданную автоматически) заменяем
    оплаченной, но активный платный тариф не понижаем — это Task 6.
    Возвращает `False`, если активация не требуется; ошибки `subscribe`
    пробрасываются, чтобы callback ответил 500 и банк повторил запрос.
    """
    owner = str(payment.get("owner") or "")
    if not owner:
        return False
    active = _active_row(owner)
    if (
        active is not None
        and active["status"] == STATUS_ACTIVE
        and active["plan_code"] != PLAN_FREE
    ):
        # Действующий платный тариф не понижаем устаревшим callback; а вот
        # `past_due` повторно оплаченный платёж вправе восстановить.
        return False
    paid_at = _parse_stamp(payment.get("paid_at")) or _now(None)
    subscribe(owner, payment["plan_code"], paid_at)
    return True


def apply_payment(event: dict) -> dict:
    """Идемпотентно применить событие оплаты.

    State machine (D6): created/pending -> paid (money confirmed) -> applied
    (subscription activated). On activation failure the record stays `paid` for
    reconciliation. Idempotent by provider_payment_id (external_id) or payment_id.

    `event` — результат `verify_callback` провайдера: `external_id`,
    `payment_id` (optional), `owner`, `plan_code`, `amount_rub` (копейки),
    `status`.
    """
    if not isinstance(event, dict):
        raise ValueError("payment event must be a dict")
    owner = _owner(event.get("owner"))
    external_id = str(event.get("external_id") or "").strip()
    payment_id = str(event.get("payment_id") or "").strip()
    now = _now(None)
    if not external_id and not payment_id:
        return {"applied": False, "reason": "invalid_event", "plan_changed": False}

    status = str(event.get("status") or "")
    if status == PAYMENT_REFUNDED:
        existing = _find_payment(external_id, payment_id)
        if existing is None:
            return {"applied": False, "reason": "unknown_payment", "plan_changed": False}
        if existing["status"] == PAYMENT_REFUNDED:
            return {"applied": False, "reason": "duplicate", "plan_changed": False}
        db.execute(
            "UPDATE payments SET status=? WHERE payment_id=? AND status<>?",
            (PAYMENT_REFUNDED, existing["payment_id"], PAYMENT_REFUNDED),
        )
        return {"applied": True, "reason": "refunded", "plan_changed": False}

    if status not in (PAYMENT_SUCCEEDED, PAYMENT_PAID, PAYMENT_APPLIED):
        # Provider-side failure / unknown: do not mutate successful payments.
        existing = _find_payment(external_id, payment_id)
        if existing is None and status in (PAYMENT_FAILED, "failed"):
            # Record failed event only when we know the payment.
            pass
        if _failure_matches_subscription(owner, now):
            mark_past_due(owner, now)
        return {"applied": False, "reason": "not_succeeded", "plan_changed": False}

    plan_code = str(event.get("plan_code") or "")
    try:
        plan = _paid_plan(plan_code)
    except ValueError:
        return {"applied": False, "reason": "invalid_plan", "plan_changed": False}
    try:
        amount = int(event.get("amount_rub") or 0)
    except (TypeError, ValueError):
        return {"applied": False, "reason": "invalid_amount", "plan_changed": False}
    if amount <= 0:
        return {"applied": False, "reason": "invalid_amount", "plan_changed": False}

    existing = _find_payment(external_id, payment_id)
    if existing is not None and str(existing.get("status") or "") in APPLIED_STATES:
        # Duplicate callback: already applied. Repair if activation was lost.
        if not _payment_matches(existing, owner, plan["code"], amount):
            return {"applied": False, "reason": "payment_mismatch", "plan_changed": False}
        try:
            repaired = _repair_activation(existing)
        except Exception:
            return {"applied": False, "reason": "activation_failed", "plan_changed": False}
        result = {"applied": False, "reason": "duplicate", "plan_changed": bool(repaired)}
        if repaired:
            result["activated"] = True
        _notify_receipt(owner, existing["payment_id"])
        return result

    if existing is not None and str(existing.get("status") or "") == PAYMENT_PAID:
        # Money confirmed but not applied yet (crash window / reconciliation).
        if not _payment_matches(existing, owner, plan["code"], amount):
            return {"applied": False, "reason": "payment_mismatch", "plan_changed": False}
        return _activate_paid_payment(existing, now)

    if existing is not None and not _payment_matches(existing, owner, plan["code"], amount):
        return {"applied": False, "reason": "payment_mismatch", "plan_changed": False}

    paid_at = str(event.get("paid_at") or _iso(now))
    raw_sha256 = event.get("raw_sha256")
    payment_id = payment_id or str(existing.get("payment_id") if existing else "") or f"pay-{uuid.uuid4().hex[:24]}"
    kind = str(event.get("kind") or "subscription")
    provider = str(event.get("provider") or "fake")
    try:
        with _write_transaction() as con:
            # Re-read under lock for idempotency/race.
            row = None
            if external_id:
                row = con.execute(
                    "SELECT * FROM payments WHERE external_id=? ORDER BY rowid DESC LIMIT 1",
                    (external_id,),
                ).fetchone()
            if row is None and payment_id:
                row = con.execute("SELECT * FROM payments WHERE payment_id=? LIMIT 1", (payment_id,)).fetchone()
            if row is not None:
                rowd = dict(row)
                if str(rowd.get("status") or "") in APPLIED_STATES:
                    existing = rowd
                    payment = rowd
                    payment_id = rowd["payment_id"]
                    # fall through to duplicate handling below after tx
                    pass
                elif str(rowd.get("status") or "") == PAYMENT_PAID:
                    existing = rowd
                    payment_id = rowd["payment_id"]
                else:
                    if not _payment_matches(rowd, owner, plan["code"], amount):
                        return {"applied": False, "reason": "payment_mismatch", "plan_changed": False}
                    con.execute(
                        "UPDATE payments SET status=?, paid_at=?, raw_sha256=?, provider=?, kind=?, plan_code=?, owner=?, amount_rub=? WHERE payment_id=?",
                        (PAYMENT_PAID, paid_at, raw_sha256, provider, kind, plan["code"], owner, amount, rowd["payment_id"]),
                    )
                    payment_id = rowd["payment_id"]
                    existing = dict(rowd, status=PAYMENT_PAID, paid_at=paid_at, raw_sha256=raw_sha256)
            else:
                con.execute(
                    "INSERT INTO payments(payment_id,owner,provider,amount_rub,status,kind,plan_code,external_id,created_at,paid_at,raw_sha256)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (payment_id, owner, provider, amount, PAYMENT_PAID, kind, plan["code"], external_id or None, _iso(now), paid_at, raw_sha256),
                )
                existing = None
    except sqlite3.IntegrityError:
        # Unique conflict on external_id/payment_id => concurrent insert.
        existing = _find_payment(external_id, payment_id)
        if existing is None:
            return {"applied": False, "reason": "duplicate", "plan_changed": False}

    # Reload after tx.
    payment = _find_payment(external_id, payment_id)
    if payment is None:
        return {"applied": False, "reason": "unknown_payment", "plan_changed": False}
    if str(payment.get("status") or "") in APPLIED_STATES:
        if not _payment_matches(payment, owner, plan["code"], amount):
            return {"applied": False, "reason": "payment_mismatch", "plan_changed": False}
        try:
            repaired = _repair_activation(payment)
        except Exception:
            return {"applied": False, "reason": "activation_failed", "plan_changed": False}
        result = {"applied": False, "reason": "duplicate", "plan_changed": bool(repaired)}
        if repaired:
            result["activated"] = True
        _notify_receipt(owner, payment["payment_id"])
        return result
    if str(payment.get("status") or "") != PAYMENT_PAID:
        # Unknown state - do not double-apply blindly.
        return {"applied": False, "reason": "invalid_state", "plan_changed": False}
    if not _payment_matches(payment, owner, plan["code"], amount):
        return {"applied": False, "reason": "payment_mismatch", "plan_changed": False}
    return _activate_paid_payment(payment, now)
