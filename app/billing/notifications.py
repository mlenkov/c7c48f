"""Уведомления владельца: предупреждения о лимитах и чеки об оплате.

В этой волне нет email/Telegram: запись идёт только в таблицу
`notifications`, а непрочитанные показываются баннером на `/billing`.
Прочитанными их помечает отдельный POST `/billing/notifications/read`
(GET страницы ничего не меняет).

Дедупликация не требует отдельной колонки: `kind` — машинный ключ.

- `limit_warning:<80|100>:<window>` — не чаще одного раза на
  owner/порог/окно в календарные сутки MSK (там же, где сбрасывается
  дневной лимит);
- `payment_receipt:<payment_id>` — идемпотентность по платежу;
- `renewal_due:<subscription_id>:<день MSK>` — окончание оплаченного периода
  в ближайшие 3 дня, не чаще раза в сутки на подписку.

Тексты только на русском и без секретов: суммы, тариф, окно и статус.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from billing.limits import MSK, WINDOWS
from billing.payments import PAYMENT_SUCCEEDED, payment_by_id
from billing.plans import get_plan
from storage import db

# Порог считается достигнутым, когда израсходовано не меньше этой доли.
THRESHOLDS = (80, 100)
WINDOW_LABELS = {
    "daily": "День",
    "weekly": "Неделя",
    "monthly": "Месяц",
}
MONTHS = ["янв", "фев", "мар", "апр", "мая", "июн",
          "июл", "авг", "сен", "окт", "ноя", "дек"]
DEFAULT_LIMIT = 20
# За сколько дней до конца оплаченного периода предупреждать о продлении.
RENEWAL_WINDOW_DAYS = 3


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


def _day_start(now: datetime) -> str:
    """Начало суток MSK: граница дедупликации дневных предупреждений."""
    local = now.astimezone(MSK)
    return _iso(local.replace(hour=0, minute=0, second=0, microsecond=0))


def _num(value: int) -> str:
    """Целое с пробелами между разрядами."""
    return f"{int(value):,}".replace(",", " ")


def _rub(kopecks) -> str:
    """Копейки из БД в рубли без потери точности."""
    value = int(kopecks or 0)
    if value % 100 == 0:
        return f"{_num(value // 100)} ₽"
    return f"{value / 100:,.2f}".replace(",", " ").replace(".", ",") + " ₽"


def _date(value: str | None) -> str:
    """ISO 8601 → «5 дек 2026» (MSK); пустое значение — «—»."""
    if not value:
        return "—"
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return "—"
    local = parsed.astimezone(MSK)
    return f"{local.day} {MONTHS[local.month - 1]} {local.year}"


def _plan_name(code: str) -> str:
    """Человекочитаемое имя тарифа; неизвестный код показываем как есть."""
    try:
        return get_plan(code)["name"]
    except KeyError:
        return code or "—"


def _exists(owner: str, kind: str, since: str) -> bool:
    """Есть ли уже такое уведомление за окно (дешёвая проверка до INSERT)."""
    return db.query_one(
        "SELECT 1 FROM notifications WHERE owner=? AND kind=? AND created_at>=?"
        " LIMIT 1",
        (owner, kind, since),
    ) is not None


def _insert_once(
    owner: str,
    kind: str,
    title: str,
    body: str,
    stamp: str,
    since: str | None = None,
) -> bool:
    """Вставить уведомление, если такого ключа ещё нет.

    `since` ограничивает поиск дубликата (сутки для лимитов). Проверка и
    вставка — один INSERT ... WHERE NOT EXISTS, поэтому параллельные
    проверки не дают двух одинаковых записей.
    """
    sql = (
        "INSERT INTO notifications(owner,kind,title,body,created_at,read_at)"
        " SELECT ?,?,?,?,?,NULL"
        " WHERE NOT EXISTS(SELECT 1 FROM notifications WHERE owner=? AND kind=?"
    )
    params = [owner, kind, title, body, stamp, owner, kind]
    if since is not None:
        sql += " AND created_at>=?"
        params.append(since)
    sql += ")"
    return db.execute(sql, tuple(params)) == 1


def notifications(owner: str, limit: int = DEFAULT_LIMIT) -> list[dict]:
    """Уведомления владельца, новые сверху (id, kind, title, body, read_at)."""
    owner = _owner(owner)
    limit = int(limit)
    if limit <= 0:
        raise ValueError("limit must be a positive integer")
    rows = db.query(
        "SELECT id, kind, title, body, created_at, read_at FROM notifications"
        " WHERE owner=? ORDER BY id DESC LIMIT ?",
        (owner, limit),
    )
    return [dict(row) for row in rows]


def unread(owner: str, limit: int = DEFAULT_LIMIT) -> list[dict]:
    """Непрочитанные уведомления владельца, новые сверху."""
    owner = _owner(owner)
    limit = int(limit)
    if limit <= 0:
        raise ValueError("limit must be a positive integer")
    rows = db.query(
        "SELECT id, kind, title, body, created_at, read_at FROM notifications"
        " WHERE owner=? AND read_at IS NULL ORDER BY id DESC LIMIT ?",
        (owner, limit),
    )
    return [dict(row) for row in rows]


def mark_read(owner: str, now: datetime | None = None) -> int:
    """Пометить все непрочитанные уведомления владельца; вернуть их число."""
    owner = _owner(owner)
    return db.execute(
        "UPDATE notifications SET read_at=? WHERE owner=? AND read_at IS NULL",
        (_iso(_now(now)), owner),
    )


def limit_warning(
    owner: str,
    window: str,
    used: int,
    limit: int | None,
    now: datetime | None = None,
) -> dict | None:
    """Записать предупреждение о лимите на 80% и/или 100%.

    Срабатывает только когда доля достигла порога; ниже 80% — `None`.
    Повторные проверки в те же сутки MSK не плодят записи. Если первый
    замер сразу выше 100%, пишутся оба рубежа (80 и 100) и возвращается
    последний созданный. `limit=None/0` — окно без ограничения, `None`.
    """
    owner = _owner(owner)
    if window not in WINDOWS:
        raise ValueError(f"unknown window: {window!r}")
    try:
        limit_value = int(limit) if limit is not None else 0
        used_value = int(used or 0)
    except (TypeError, ValueError):
        raise ValueError("used and limit must be integers") from None
    if limit_value <= 0:
        return None
    moment = _now(now)
    stamp = _iso(moment)
    since = _day_start(moment)
    share = used_value / limit_value * 100
    label = WINDOW_LABELS[window]
    created = None
    for threshold in THRESHOLDS:
        if share < threshold:
            continue
        if threshold == 100:
            title = f"Лимит «{label}» исчерпан (100%)"
        else:
            title = f"Лимит «{label}» израсходован на {threshold}%"
        body = (
            f"Использовано {_num(used_value)} из {_num(limit_value)} units"
            f" за окно «{label.lower()}». Подробности — в разделе"
            " «Тариф и лимиты»."
        )
        kind = f"limit_warning:{threshold}:{window}"
        # Дешёвый SELECT отсекает повторные вызовы на каждом запросе при
        # ≥80%; атомарный INSERT ... WHERE NOT EXISTS остаётся для гонки.
        if _exists(owner, kind, since):
            continue
        if _insert_once(owner, kind, title, body, stamp, since):
            created = {
                "kind": kind,
                "title": title,
                "body": body,
                "created_at": stamp,
                "read_at": None,
            }
    return created


def payment_receipt(
    owner: str, payment_id: str, now: datetime | None = None
) -> dict | None:
    """Записать чек об успешном платеже; идемпотентно по `payment_id`.

    Пишется только для `succeeded`-платежа этого владельца. Неизвестный,
    чужой или незавершённый платёж — `None`. В тексте только сумма, тариф
    и дата: без `external_id`, хешей callback и данных карты.
    """
    owner = _owner(owner)
    payment_id = str(payment_id or "").strip()
    if not payment_id:
        raise ValueError("payment_id must be a non-empty string")
    payment = payment_by_id(payment_id)
    if (
        payment is None
        or payment.get("owner") != owner
        or payment.get("status") != PAYMENT_SUCCEEDED
    ):
        return None
    moment = _now(now)
    stamp = _iso(moment)
    amount = _rub(payment.get("amount_rub"))
    plan = _plan_name(str(payment.get("plan_code") or ""))
    paid = _date(payment.get("paid_at") or payment.get("created_at"))
    kind = f"payment_receipt:{payment_id}"
    title = f"Оплата {amount} принята"
    body = (
        f"Тариф «{plan}», {amount}, {paid}. Чек доступен в разделе"
        " «Тариф и лимиты»."
    )
    if not _insert_once(owner, kind, title, body, stamp):
        return None
    return {
        "kind": kind,
        "title": title,
        "body": body,
        "created_at": stamp,
        "read_at": None,
    }


def renewal_due(
    owner: str, subscription: dict, now: datetime | None = None
) -> dict | None:
    """Предупредить, что оплаченный период заканчивается в ближайшие 3 дня.

    Не чаще одного раза на подписку в календарные сутки MSK: `kind` включает
    `subscription_id` и дату. Период не продлевается автоматически, поэтому
    текст говорит о новой оплате, а не о списании. Free и отсутствующий
    `period_end` — `None`.
    """
    owner = _owner(owner)
    data = dict(subscription or {})
    period_end = data.get("period_end")
    plan_code = str(data.get("plan_code") or "")
    try:
        plan = get_plan(plan_code)
    except KeyError:
        return None
    if plan["price_rub"] <= 0 or not period_end:
        return None
    try:
        end = datetime.fromisoformat(str(period_end).replace("Z", "+00:00"))
    except ValueError:
        return None
    moment = _now(now)
    remaining = end - moment
    if remaining <= timedelta(0) or remaining > timedelta(days=RENEWAL_WINDOW_DAYS):
        return None
    subscription_id = str(data.get("subscription_id") or "").strip()
    if not subscription_id:
        return None
    day = moment.astimezone(MSK).date().isoformat()
    kind = f"renewal_due:{subscription_id}:{day}"
    title = f"Оплаченный период заканчивается {_date(period_end)}"
    body = (
        f"Тариф «{plan['name']}» оплачен до {_date(period_end)}. Продление —"
        " только после новой оплаты; автоматического списания нет."
    )
    stamp = _iso(moment)
    if not _insert_once(owner, kind, title, body, stamp):
        return None
    return {
        "kind": kind,
        "title": title,
        "body": body,
        "created_at": stamp,
        "read_at": None,
    }
