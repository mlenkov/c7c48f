"""Три сквозных сценария из кейсов Atlas.

Все числа вычисляются из данных, полученных через execute_action(mode=read).
Никаких констант «для примера». Ограничения передаются вместе с результатом.
"""

from __future__ import annotations

from typing import Any


def _sum(rows: list[dict], field: str) -> float:
    return sum(float(r[field]) for r in rows)


def weekly_report(direct_rows: list[dict], metrica_rows: list[dict], period: dict) -> dict:
    cost = _sum(direct_rows, "Cost")
    clicks = _sum(direct_rows, "Clicks")
    impressions = _sum(direct_rows, "Impressions")
    visits = _sum(metrica_rows, "Visits")
    leads = _sum(metrica_rows, "Goals")
    return {
        "period": period,
        "impressions": impressions,
        "clicks": clicks,
        "cost": cost,
        "visits": visits,
        "leads": leads,
        "ctr": clicks / impressions if impressions else None,
        "cost_per_click": cost / clicks if clicks else None,
        "limitations": [
            "Данные из локального тестового набора, не из живого кабинета",
            "CTR и CPC вычислены из полей Impressions/Clicks/Cost",
            "Цель lead выбрана из контекста проекта, маппинг не подтверждён провайдером",
        ],
    }


def lead_price(direct_rows: list[dict], metrica_rows: list[dict], period: dict) -> dict:
    cost = _sum(direct_rows, "Cost")
    leads = _sum(metrica_rows, "Goals")
    return {
        "period": period,
        "cost": cost,
        "leads": leads,
        "lead_price": cost / leads if leads else None,
        "formula": "sum(direct.Cost) / sum(metrica.Goals[goal_name=lead])",
        "limitations": [
            "Поле конверсий Директа не определено (UQ-05); используется цель Метрики",
            "Если leads == 0, цена лида возвращается как null, а не 0",
            "Тестовые данные, не факт аккаунта",
        ],
    }


def budget_remainders(budgets: list[dict]) -> dict:
    items = [
        {
            "campaign_id": b["CampaignId"],
            "remaining": b["Remaining"],
            "daily_limit": b["DailyLimit"],
        }
        for b in budgets
    ]
    total = sum(i["remaining"] for i in items)
    return {
        "items": items,
        "total_remaining": total,
        "limitations": [
            "Остатки из локального тестового набора",
            "Не учитываются уже потраченные сегодня средства и НДС",
        ],
    }


def as_markdown(report: dict[str, Any]) -> str:
    lines = []
    for key, value in report.items():
        lines.append(f"- **{key}**: {value}")
    return "\n".join(lines)
