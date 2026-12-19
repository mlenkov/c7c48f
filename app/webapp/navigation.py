"""Навигация и общий контекст страниц кабинета."""

from __future__ import annotations

from auth import admins as admin_store
from storage import cabinet as store

PROMPTS = [
    "Работай через MAIS MCP. Сделай сводку по всем моим кабинетам Яндекс Директа за вчера: расход, клики, конверсии и цена конверсии.",
    "Работай через MAIS MCP. Проверь остатки бюджета во всех кабинетах Яндекс Директа. Где денег осталось меньше чем на 3 дня?",
    "Работай через MAIS MCP. Собери через Вордстат популярные запросы по теме «[ваша тема] [город]» и сгруппируй их по смыслу.",
]


def build_nav(owner: str, active: str) -> list[dict]:
    nav = [{"section": "Основное"},
           {"href": "/integrations", "key": "integrations", "label": "Интеграции"},
           {"href": "/projects", "key": "projects", "label": "Проекты"},
           {"href": "/agent", "key": "agent", "label": "Подключения"},
           {"href": "/billing", "key": "billing", "label": "Тариф и лимиты"},
           {"section": "Инструменты"},
           {"href": "/catalog", "key": "catalog", "label": "Каталог действий"},
           {"href": "/reports", "key": "reports", "label": "Отчёты"},
           {"href": "/activity", "key": "activity", "label": "Журнал активности"}]
    if admin_store.is_admin(owner):
        nav.append({"section": "Администрирование"})
        nav.append({"href": "/admin/users", "key": "admin-users",
                    "label": "Пользователи"})
        nav.append({"href": "/admin/oauth-apps", "key": "admin-oauth-apps",
                    "label": "OAuth-приложения"})
        nav.append({"href": "/admin/plugins", "key": "admin-plugins",
                    "label": "Плагины"})
        nav.append({"href": "/admin/data", "key": "data", "label": "Данные"})
    nav.append({"href": "/docs", "key": "docs", "label": "Документация"})
    return nav


def page_context(owner: str, active: str) -> dict:
    from flask import session

    user = store.settings(owner)
    impersonator = session.get("impersonator")
    return {
        "nav": build_nav(owner, active),
        "active": active,
        "user_name": user["display_name"],
        "onboarding": store.onboarding(owner),
        "onboarding_prompts": PROMPTS,
        "impersonating": bool(impersonator and owner),
        "impersonator": impersonator or "",
        "effective_owner": owner,
    }
