"""Публичная аналитика по интеграциям (/data). Только агрегаты вызовов."""

from __future__ import annotations

import copy
import os
import threading
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone

from reports.public_status import FAILURES, SOURCE_LABELS
from storage import db

# Публичный /data открыт без авторизации, а агрегат сканирует audit_events.
# TTL-кэш убирает полный скан с каждого запроса и закрывает DoS-вектор
# «дёргать страницу в цикле». Окно 30–60 с: данные и так запаздывают на
# время батчевой записи телеметрии, поэтому свежесть не страдает.
DEFAULT_CACHE_TTL_SECONDS = 45.0
# Ключ — days; потолок на всякий случай, чтобы произвольные значения не
# раздували память (штатно используется только days=30).
MAX_CACHE_ENTRIES = 8

_cache_lock = threading.Lock()
# days -> (expires_at monotonic, ключ БД, готовый payload).
# Ключ БД отсекает данные чужой БД: тесты и смена MAIS_MCP_DB_PATH не должны
# получать закэшированный ответ предыдущего файла.
_cache: "OrderedDict[int, tuple[float, str, dict]]" = OrderedDict()

COLORS = {
    "direct": "#ed6aff",
    "metrica": "#ff8904",
    "wordstat": "#51a2ff",
    "callibri": "#00bc7d",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _cache_ttl() -> float:
    """TTL кэша из MAIS_MCP_PUBLIC_DATA_CACHE_TTL (секунды, default 45).

    ``0`` (или меньше) отключает кэш — оперативный обход без рестарта.
    Некорректное значение трактуется как default.
    """
    raw = os.environ.get("MAIS_MCP_PUBLIC_DATA_CACHE_TTL")
    if raw is None or not raw.strip():
        return DEFAULT_CACHE_TTL_SECONDS
    try:
        ttl = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_CACHE_TTL_SECONDS
    if ttl != ttl:  # NaN
        return DEFAULT_CACHE_TTL_SECONDS
    return max(0.0, ttl)


def _db_key() -> str:
    return os.path.abspath(str(db.db_path()))


def _iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _fmt(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def _week_start(d: str) -> str:
    from datetime import date
    try:
        dt = date.fromisoformat(d)
    except ValueError:
        return d
    return (dt - timedelta(days=dt.weekday())).isoformat()


def clear_cache() -> None:
    """Сбросить кэш агрегата (тесты, ручная инвалидация)."""
    with _cache_lock:
        _cache.clear()


def overview(days: int = 30) -> dict:
    """Агрегат /data с TTL-кэшем по ``days``.

    Свежий расчёт идёт под замком: параллельные первые запросы не создают
    лавину одинаковых сканов audit_events. Ошибка БД не кэшируется.
    """
    ttl = _cache_ttl()
    if ttl <= 0:
        return _compute_overview(days)
    key = int(days)
    db_key = _db_key()
    now = time.monotonic()
    with _cache_lock:
        cached = _cache.get(key)
        if cached is not None:
            expires_at, cached_db_key, payload = cached
            if cached_db_key == db_key and now < expires_at:
                _cache.move_to_end(key)
                # Копия: вызывающий не должен портить закэшированный ответ.
                return copy.deepcopy(payload)
            _cache.pop(key, None)
        payload = _compute_overview(days)
        _cache[key] = (now + ttl, db_key, payload)
        _cache.move_to_end(key)
        while len(_cache) > MAX_CACHE_ENTRIES:
            _cache.popitem(last=False)
        return copy.deepcopy(payload)


def _compute_overview(days: int) -> dict:
    today = _now().date()
    day_list = [(today - timedelta(days=i)).isoformat() for i in range(days - 1, -1, -1)]
    _window = days
    since = _iso(_now() - timedelta(days=max(days, 14)))
    # Диапазонный predicate at>=? даёт SQLite возможность взять idx_audit_at,
    # когда индекс появится (A1); без индекса запрос работает как раньше.
    rows = db.query(
        "SELECT at, action_id, outcome FROM audit_events"
        " WHERE action_id LIKE '%.%' AND at>=? ORDER BY at", (since,))
    daily = {d: {c: 0 for c in SOURCE_LABELS} for d in day_list}
    totals = {c: 0 for c in SOURCE_LABELS}
    week = {c: 0 for c in SOURCE_LABELS}
    prev_week = {c: 0 for c in SOURCE_LABELS}
    reliability = {c: {"ok": 0, "fail": 0} for c in SOURCE_LABELS}
    actions: dict[str, int] = {}
    week_ago = _now() - timedelta(days=7)
    two_weeks_ago = _now() - timedelta(days=14)
    for r in rows:
        source = (r["action_id"] or "").split(".")[0]
        if source not in SOURCE_LABELS:
            continue
        totals[source] += 1
        d = (r["at"] or "")[:10]
        if d in daily:
            daily[d][source] += 1
        at = _parse(r["at"])
        if at:
            if at >= week_ago:
                week[source] += 1
            elif at >= two_weeks_ago:
                prev_week[source] += 1
        if r["outcome"] == "ok":
            reliability[source]["ok"] += 1
        elif r["outcome"] in FAILURES:
            reliability[source]["fail"] += 1
        if at and at >= week_ago:
            actions[r["action_id"]] = actions.get(r["action_id"], 0) + 1

    active = [d for d in day_list if sum(daily[d].values())]
    if active:
        first = active[0]
        start = min(first, (today - timedelta(days=2)).isoformat())
        trimmed = [d for d in day_list if d >= start]
        if trimmed:
            day_list = trimmed
            daily = {d: daily[d] for d in day_list}
    total = sum(totals.values())
    ranked = sorted(SOURCE_LABELS, key=lambda c: totals[c], reverse=True)
    leader = ranked[0] if total else None
    top_actions = sorted(actions.items(), key=lambda kv: kv[1], reverse=True)[:10]
    max_day = max((sum(v.values()) for v in daily.values()), default=0)
    days_payload = [
        {"date": d, "total": sum(daily[d].values()),
         "sources": {c: daily[d][c] for c in SOURCE_LABELS}} for d in day_list
    ]
    weekly_map: dict[str, dict] = {}
    for row in days_payload:
        wk = _week_start(row["date"])
        slot = weekly_map.setdefault(wk, {"week": wk, "total": 0,
                                          "sources": {c: 0 for c in SOURCE_LABELS}})
        slot["total"] += row["total"]
        for c in SOURCE_LABELS:
            slot["sources"][c] += row["sources"][c]
    weekly = sorted(weekly_map.values(), key=lambda r: r["week"])[-10:]
    accounts = {c: 0 for c in SOURCE_LABELS}
    for r in db.query("SELECT source, COUNT(*) n FROM connections GROUP BY source"):
        if r["source"] in accounts:
            accounts[r["source"]] = r["n"]
    errors_7d = sum(data["fail"] for data in reliability.values())
    active_actions = len(actions)

    table = [row for row in days_payload if row["total"] > 0][-14:]
    max_total = max((r["total"] for r in table), default=1)
    return {
        "updated": _iso(_now()),
        "days": days_payload,
        "max_day": max_day,
        "totals": totals,
        "total": total,
        "week": week,
        "prev_week": prev_week,
        "reliability": reliability,
        "top_actions": top_actions,
        "max_action": top_actions[0][1] if top_actions else 1,
        "table": table,
        "max_total": max_total,
        "leader": leader,
        "labels": SOURCE_LABELS,
        "colors": COLORS,
        "first_day": next((d["date"] for d in days_payload if d["total"]), None),
        "weekly": weekly,
        "accounts": accounts,
        "errors_7d": errors_7d,
        "active_actions": active_actions,
    }


def _parse(value: str | None):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def summary(data: dict) -> str:
    labels = data["labels"]
    ranked = sorted(labels, key=lambda c: data["week"][c], reverse=True)
    ranked = [c for c in ranked if data["week"][c] > 0]
    if not ranked:
        return "Пока нет вызовов интеграций за последние 7 дней."
    parts = [f"{labels[c]} — {_fmt(data['week'][c])}" for c in ranked[:3]]
    return ("За последние 7 дней больше всего вызовов у " + ", далее ".join(parts[:-1]) +
            (" и " if len(parts) > 1 else "") + parts[-1] + ".")
