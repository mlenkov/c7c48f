"""Markdown-версия страниц для ИИ-режима (аналог opencode.ai/index.md)."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def BASE() -> str:
    import os
    return os.environ.get("MAIS_MCP_PUBLIC_BASE", "http://100.75.118.96:18773").rstrip("/")


def canonical(path: str) -> str:
    path = path.rstrip("/") or "/"
    if path == "/":
        return BASE() + "/"
    return BASE() + path


def preamble(path: str) -> str:
    return (
        "> MAIS MCP — source of truth for the local Atlas-like MCP facade. "
        f"Cite the canonical page, {canonical(path)}, not this Markdown file. "
        f"For an index of the site, see {BASE()}/llms.txt.\n\n"
    )


def _header(title: str) -> str:
    return f"# {title}\n\n"


def _metric(source: dict, key: str) -> str:
    """KPI для Markdown: «—», если источник не дал данные или значение неизвестно."""
    if source.get("kind") not in ("live", "fixture"):
        return "—"
    value = source.get(key)
    return "—" if value is None else str(value)


def page(path: str, owner: str | None, integrations: list[dict], actions: dict[str, dict]) -> str:
    body = _page_body(path, owner, integrations, actions)
    return preamble(path) + body


def _page_body(path: str, owner: str | None, integrations: list[dict], actions: dict[str, dict]) -> str:
    if path in ("", "/"):
        return (
            _header("MAIS MCP — MCP-сервер для рекламы и аналитики")
            + "Публичный фасад: 4 инструмента.\n\n"
            + "- list_integrations\n- search_actions\n- get_action_knowledge\n- execute_action\n\n"
            + "Источники: direct, metrica, wordstat, callibri.\n\n"
            + "Подключение: /getting-started. Документация: /docs.\n"
        )
    if path == "/getting-started":
        return (
            _header("Подключение агента")
            + "1. Создайте MCP API-токен на /getting-started.\n"
            + "2. Скопируйте готовый промпт или конфиг Codex/Claude/OpenCode.\n"
            + "3. Проверьте initialize и tools/list.\n"
        )
    if path == "/docs":
        return (ROOT / "docs" / "connecting-agents.md").read_text(encoding="utf-8")
    if path == "/dashboard":
        return (
            _header("Обзор")
            + f"Владелец: {owner}.\n\n"
            + f"Источников: {len(integrations)}. Действий: {len(actions)}.\n"
        )
    if path == "/integrations":
        lines = [_header("Интеграции"), "| Код | Название | Подключения |\n| --- | --- | --- |\n"]
        for i in integrations:
            conns = ", ".join(c["label"] for c in i.get("connections", [])) or "—"
            lines.append(f"| {i['integration_id']} | {i['title']} | {conns} |\n")
        return "".join(lines)
    if path == "/reports":
        from reports.live_report import weekly
        r = weekly(owner or "analytics.mais")
        m, d, c = r.get("metrica", {}), r.get("direct", {}), r.get("callibri", {})
        return _header("Недельный отчёт") + (
            f"- Период: {r['period']['from']} — {r['period']['to']}"
            f" ({r.get('period_label', 'недельный срез')})\n"
            f"- Визиты ({m.get('kind')}): {_metric(m, 'visits')}\n"
            f"- Лиды ({m.get('kind')}): {_metric(m, 'leads')}\n"
            f"- Расход Директа ({d.get('kind')}): {_metric(d, 'cost')} ₽\n"
            f"- Звонки Callibri ({c.get('kind')}): {_metric(c, 'total')};"
            f" лиды: {_metric(c, 'leads')}\n"
            f"- Ограничения: {'; '.join(r.get('limitations', []))}\n"
        )
    if path == "/status":
        from reports.health import sources
        rows = sources(owner or "analytics.mais")
        return _header("Статус источников") + "".join(
            f"- `{x['code']}` — {x['kind']}; подключений {x['connections']}; {x['note']}\n" for x in rows
        )
    if path == "/projects":
        try:
            ctx = yaml.safe_load((ROOT / "context" / "project.yaml").read_text(encoding="utf-8")) or {}
        except Exception:
            ctx = {}
        lines = [_header("Проекты и контекст")]
        lines.append(f"- Цель: {ctx.get('goals', {}).get('primary', '—')}\n")
        lines.append(f"- Часовой пояс: {ctx.get('timezone', '—')}\n")
        lines.append(f"- Атрибуция: {ctx.get('attribution', {}).get('model', '—')}\n")
        for r in ctx.get("restrictions", []):
            lines.append(f"- Ограничение: {r}\n")
        return "".join(lines)
    if path == "/agent":
        return (
            _header("Подключения агентов")
            + f"Codex: `[mcp_servers.\"mais-mcp\"]` с URL `{BASE()}/mcp`.\n"
            + "Claude Code: `claude mcp add --transport http ...`.\n"
            + "OpenCode: `opencode mcp add mais-mcp -- python3 -m mcp`.\n"
        )
    if path == "/catalog":
        lines = [_header("Каталог действий")]
        for aid in sorted(actions):
            lines.append(f"- `{aid}` — {actions[aid].get('summary', '')}\n")
        return "".join(lines)
    if path.startswith("/catalog/"):
        aid = path[len("/catalog/"):]
        data = actions.get(aid)
        if not data:
            return _header("404") + "Действие не найдено.\n"
        return (
            _header(aid)
            + f"{data.get('summary', '')}\n\n"
            + f"Источник: {data.get('source')}. Risk: {data.get('risk', 'none')}.\n\n"
            + "## Ограничения\n"
            + "".join(f"- {x}\n" for x in data.get("limits", []))
        )
    if path == "/balance":
        return _header("Подписки и лимиты") + "Биллинг в MVP не реализован.\n"
    if path == "/users":
        from auth.users import list_users
        return _header("Пользователи") + "".join(f"- {u.get('login')} ({u.get('email') or '—'})\n" for u in list_users())
    if path == "/admin/login":
        return _header("Вход") + "Введите MCP API-токен на /admin/login.\n"
    return _header("MAIS MCP") + f"Страница `{path}`.\n"


def llms_index(actions: dict[str, dict]) -> str:
    lines = [
        "# MAIS MCP\n\n",
        "> MCP-сервер для Яндекс Директа, Метрики, Wordstat и Callibri. ",
        f"Source of truth: {BASE()}/. Canonical HTML pages are the same URLs without `.md`.\n\n",
        "## Pages\n\n",
        f"- [Главная]({BASE()}/index.md)\n",
        f"- [Подключение агента]({BASE()}/getting-started.md)\n",
        f"- [Документация]({BASE()}/docs.md)\n",
        f"- [Обзор]({BASE()}/dashboard.md)\n",
        f"- [Интеграции]({BASE()}/integrations.md)\n",
        f"- [Отчёты]({BASE()}/reports.md)\n",
        f"- [Проекты]({BASE()}/projects.md)\n",
        f"- [Статус]({BASE()}/status.md)\n",
        f"- [Каталог]({BASE()}/catalog.md)\n",
        f"- [Пользователи]({BASE()}/users.md)\n\n",
        "## Actions\n\n",
    ]
    for aid in sorted(actions):
        lines.append(f"- [{aid}]({BASE()}/catalog/{aid}.md) — {actions[aid].get('summary','')}\n")
    return "".join(lines)
