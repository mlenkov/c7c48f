"""Каталог тарифов MAIS MCP.

Чистые данные: цены в рублях, лимиты в units на окно. Free — только дневной
лимит, платные тарифы — три окна и период подписки 30 дней. Интеграции
безлимитны на всех тарифах (маркер `unlimited_integrations` в `features`).
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

PLAN_FREE = "free"
PLAN_START = "start"
PLAN_PRO = "pro"
PLAN_AGENCY = "agency"

PLANS: dict[str, dict] = {
    PLAN_FREE: {
        "code": PLAN_FREE,
        "name": "Free",
        "price_rub": 0,
        "period_days": None,
        "daily_units": 20,
        "weekly_units": None,
        "monthly_units": None,
        "features": ["read", "unlimited_integrations"],
        "active": True,
    },
    PLAN_START: {
        "code": PLAN_START,
        "name": "Старт",
        "price_rub": 690,
        "period_days": 30,
        "daily_units": 100,
        "weekly_units": 400,
        "monthly_units": 1200,
        "features": [
            "read",
            "reports",
            "wordstat_paid",
            "unlimited_integrations",
            "projects_3",
        ],
        "active": True,
    },
    PLAN_PRO: {
        "code": PLAN_PRO,
        "name": "Про",
        "price_rub": 1290,
        "period_days": 30,
        "daily_units": 300,
        "weekly_units": 1200,
        "monthly_units": 4000,
        "features": [
            "read",
            "reports",
            "write",
            "wordstat_paid",
            "priority",
            "export",
            "unlimited_integrations",
            "projects_10",
        ],
        "active": True,
    },
    PLAN_AGENCY: {
        "code": PLAN_AGENCY,
        "name": "Агентство",
        "price_rub": 2990,
        "period_days": 30,
        "daily_units": 1000,
        "weekly_units": 4000,
        "monthly_units": 15000,
        "features": [
            "read",
            "reports",
            "write",
            "wordstat_paid",
            "priority",
            "export",
            "agency_projects",
            "unlimited_integrations",
            "projects_50",
        ],
        "active": True,
    },
}


def get_plan(code: str) -> dict:
    """Вернуть копию тарифа по коду. Неизвестный код — `KeyError`."""
    plan = PLANS[code]
    return dict(plan, features=list(plan["features"]))


CATALOG_META_KEY = "plans_catalog_sha256"


def catalog_checksum() -> str:
    """Детерминированная SHA-256 каталога: версия для ленивого re-seed."""
    payload = json.dumps(
        PLANS, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def seed(con: Any) -> None:
    """Идемпотентно записать каталог в таблицу `plans`.

    Если сохранённая в `billing_meta` версия совпадает с текущим каталогом,
    запись пропускается: чтение из БД не должно платить за upsert при каждом
    подключении. При изменении каталога версия не совпадает и строки
    обновляются через `ON CONFLICT(code) DO UPDATE` — без удаления строк.
    """
    checksum = catalog_checksum()
    current = con.execute(
        "SELECT value FROM billing_meta WHERE key=?", (CATALOG_META_KEY,)
    ).fetchone()
    if current is not None and current[0] == checksum:
        return

    for plan in PLANS.values():
        con.execute(
            "INSERT INTO plans(code,name,price_rub,period_days,"
            "daily_units,weekly_units,monthly_units,features,active)"
            " VALUES(?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(code) DO UPDATE SET name=excluded.name,"
            " price_rub=excluded.price_rub, period_days=excluded.period_days,"
            " daily_units=excluded.daily_units, weekly_units=excluded.weekly_units,"
            " monthly_units=excluded.monthly_units, features=excluded.features,"
            " active=excluded.active",
            (
                plan["code"],
                plan["name"],
                plan["price_rub"],
                plan["period_days"],
                plan["daily_units"],
                plan["weekly_units"],
                plan["monthly_units"],
                json.dumps(list(plan["features"]), ensure_ascii=False),
                1 if plan["active"] else 0,
            ),
        )
    con.execute(
        "INSERT INTO billing_meta(key,value) VALUES(?,?)"
        " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (CATALOG_META_KEY, checksum),
    )
    con.commit()
