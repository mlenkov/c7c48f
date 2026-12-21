"""Реализации четырёх инструментов фасада (схемы Atlas 2026-11-30)."""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import threading
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from auth.store import STORE
from auth import admins as auth_admins
from billing import service as billing_service
from billing.units import EXPECTED_COST_RUB, SOURCE_UNIT_QUOTAS, units_for
from catalog import loader
from mais_mcp import audit, evidence, telemetry_health
from mais_mcp.errors import (
    ToolError,
    connection_required,
    forbidden_token_scope,
    intent_not_found,
    invalid_confirmation,
    invalid_input,
    knowledge_required,
    mode_not_allowed,
    plan_required,
    quota_exceeded,
    unknown_action,
    write_disabled,
    tool_not_found,
)
from mais_mcp.validators import validate_schema
from providers.yandex.fixture import METHODS
from reports.intents import STORE as INTENTS
from reports.intents import write_enabled
from storage import cabinet, db
from storage import writer as telemetry_writer

log = logging.getLogger(__name__)

CONNECTIONS_PAGE_SIZE = 100
CURSOR_PREFIX = "v1:"

_INTEGRATIONS_CACHE: tuple[tuple[str, str, str, bool], ...] | None = None


def _integrations() -> tuple[tuple[str, str, str, bool], ...]:
    global _INTEGRATIONS_CACHE
    if _INTEGRATIONS_CACHE is None:
        from integrations import registry

        _INTEGRATIONS_CACHE = tuple(
            (d.code, d.title, d.summary, d.requires_connection) for d in registry.available()
        )
    return _INTEGRATIONS_CACHE


# Параллелизм по источнику/семейству действий. Значения — source-owned policy
# (лимит отчётов задаётся в integrations/plugins/<source>/limits.json); механизм generic.
_SOURCE_SEMAPHORES: dict[str, threading.Semaphore] = {}
_SOURCE_SEMAPHORES_LOCK = threading.Lock()


def _load_source_limits() -> dict[str, int]:
    from pathlib import Path as _Path

    root = _Path(__file__).resolve().parents[1] / "integrations" / "plugins"
    limits: dict[str, int] = {}
    if not (root.exists() and root.is_dir()):
        return limits
    for plugin_dir in sorted(root.iterdir(), key=lambda p: p.name):
        if not plugin_dir.is_dir():
            continue
        path = plugin_dir / "limits.json"
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"{path}: invalid limits.json: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"{path}: limits.json must be a JSON object")
        rc = data.get("reports_concurrency")
        if rc is None:
            continue
        if isinstance(rc, bool) or not isinstance(rc, int) or rc < 1:
            raise ValueError(f"{path}: reports_concurrency must be a positive int")
        key = f"{plugin_dir.name}:reports"
        existing = limits.get(key)
        if existing is not None and existing != rc:
            raise ValueError(f"{path}: conflicting reports_concurrency for {key!r}")
        limits[key] = rc
    return limits


_SOURCE_LIMITS = _load_source_limits()

# Per-source daily unit quotas (core mechanism generic; config is source-owned).
_SOURCE_UNIT_QUOTAS = SOURCE_UNIT_QUOTAS


def _source_limit_key(action: dict) -> str:
    source = str(action.get("source") or "unknown")
    action_id = str(action.get("action_id") or "")
    kind = str(action.get("kind") or "")
    is_report = kind == "report" or ".reports." in action_id or action_id.endswith(".report")
    if is_report:
        return f"{source}:reports"
    return source


def _acquire_source_slot(action: dict):
    key = _source_limit_key(action)
    limit = _SOURCE_LIMITS.get(key)
    if limit is None:
        return None
    with _SOURCE_SEMAPHORES_LOCK:
        sem = _SOURCE_SEMAPHORES.get(key)
        if sem is None:
            sem = threading.Semaphore(limit)
            _SOURCE_SEMAPHORES[key] = sem
    sem.acquire()
    return sem


def _accountless_sources() -> frozenset[str]:
    return frozenset(code for code, _title, _summary, requires in _integrations() if not requires)


# READ_DISPATCH_SOURCES is derived from providers.registry (backended sources
# minus wordstat, which has an alternate XMLRiver backend branch). Exposed via
# __getattr__ for compat; source of truth is providers.registry._BACKENDS.


def _backend_mode(source: str | None) -> str:
    """Режим источника: ``"live"`` или ``"fixture"``.

    Единственная формула выбора бэкенда: её используют и вызов провайдера,
    и ``list_integrations``, чтобы ответ не расходился с фактическим чтением.
    """
    backend = os.environ.get("MAIS_MCP_PROVIDER_BACKEND", "fixture")
    live_sources = {
        x.strip()
        for x in os.environ.get("MAIS_MCP_LIVE_SOURCES", "").split(",")
        if x.strip()
    }
    return "live" if backend == "live" or source in live_sources else "fixture"


# Куда вести пользователя при исчерпании лимита тарифа.
UPGRADE_URL = "/billing"


def encode_cursor(offset: int) -> str:
    """URL-safe base64 от ``v1:<offset>`` без padding."""
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise invalid_input("Cursor offset must be a non-negative integer")
    raw = f"{CURSOR_PREFIX}{offset}".encode("ascii")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(cursor: str | None) -> int:
    """Разобрать курсор; ``None`` — начало списка, мусор — ``invalid_input``."""
    if cursor is None:
        return 0
    if not isinstance(cursor, str) or not cursor:
        raise invalid_input("Invalid cursor", "Use next_cursor from the previous response.")
    padded = cursor + "=" * (-len(cursor) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii")).decode("ascii")
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise invalid_input(
            "Invalid cursor", "Use next_cursor from the previous response."
        ) from exc
    if not raw.startswith(CURSOR_PREFIX):
        raise invalid_input(
            "Invalid cursor", "Use next_cursor from the previous response."
        )
    try:
        offset = int(raw[len(CURSOR_PREFIX):])
    except ValueError as exc:
        raise invalid_input(
            "Invalid cursor", "Use next_cursor from the previous response."
        ) from exc
    if offset < 0:
        raise invalid_input("Invalid cursor", "Use next_cursor from the previous response.")
    return offset


def _goals(value) -> list:
    try:
        parsed = json.loads(value or "[]")
    except (TypeError, ValueError):
        return []
    return parsed if isinstance(parsed, list) else []


def _unique(items: list) -> list:
    seen: set[str] = set()
    out: list = []
    for item in items:
        key = json.dumps(item, ensure_ascii=False, sort_keys=True, default=str)
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


def _owner_context(owner: str) -> dict:
    """Контекст владельца без токенов, email, логинов и паролей."""
    # Списки проектов и подключений — проекции без тел. Проектный
    # ``context_md`` здесь не нужен и не читается; подключения отдают
    # ``context_md`` намеренно — это смысл include_context и публичный
    # контракт list_integrations (см. tests/test_contract_parity.py).
    projects = cabinet.projects(owner)
    meta_rows = db.query(
        "SELECT c.connection_id, c.source,"
        " COALESCE(m.context_md, '') AS context_md,"
        " COALESCE(m.goals, '[]') AS goals,"
        " COALESCE(m.validation_state, 'unchecked') AS validation_state"
        " FROM connections c LEFT JOIN account_meta m ON m.connection_id=c.connection_id"
        " WHERE c.owner=? ORDER BY c.connection_id",
        (owner,),
    )
    goals_by_connection: dict[str, list] = {}
    accounts: list[dict] = []
    all_goals: list = []
    for row in meta_rows:
        goals = _goals(row["goals"])
        goals_by_connection[row["connection_id"]] = goals
        accounts.append(
            {
                "connection_id": row["connection_id"],
                "source": row["source"],
                "context_md": row["context_md"] or "",
                "goals": goals,
                "validation_state": row["validation_state"] or "unchecked",
            }
        )
        all_goals.extend(goals)
    project_items = []
    for project in projects:
        project_goals: list = []
        for connection_id in project.get("account_ids") or []:
            project_goals.extend(goals_by_connection.get(connection_id, []))
        project_items.append(
            {
                "project_id": project["project_id"],
                "name": project["name"],
                "description": project["description"] or "",
                "goals": _unique(project_goals),
            }
        )
    account_context = (
        {"accounts": accounts, "goals": _unique(all_goals)} if accounts else None
    )
    return {"projects": project_items, "account_context": account_context}


def _list_integrations_for_owner(owner: str, params: dict) -> dict:
    limit = params.get("limit", CONNECTIONS_PAGE_SIZE)
    offset = decode_cursor(params.get("cursor"))
    connection_offset = params.get("connection_offset", 0)
    all_integrations = _integrations()
    page = all_integrations[offset : offset + limit]
    integrations = []
    for code, title, summary, requires_connection in page:
        if not requires_connection:
            integrations.append(
                {
                    "integration_id": code,
                    "title": title,
                    "summary": summary,
                    "backend": _backend_mode(code),
                    "connections": [],
                    "connection_id": None,
                    "requires_connection": False,
                    "next_connection_offset": None,
                    "partial": False,
                }
            )
            continue
        all_connections = STORE.connections_for(owner, code)
        end = connection_offset + CONNECTIONS_PAGE_SIZE
        connections = [
            {
                "connection_id": c["connection_id"],
                "label": c["label"],
                "status": "active",
                "full_access": c["full_access"],
            }
            for c in all_connections[connection_offset:end]
        ]
        next_offset = end if len(all_connections) > end else None
        integrations.append(
            {
                "integration_id": code,
                "title": title,
                "summary": summary,
                "backend": _backend_mode(code),
                "connections": connections,
                "requires_connection": True,
                "next_connection_offset": next_offset,
                "partial": next_offset is not None,
            }
        )

    more_integrations = offset + limit < len(all_integrations)
    next_cursor = encode_cursor(offset + limit) if more_integrations else None
    truncated = more_integrations or any(i.get("partial") for i in integrations)
    result = {
        "integrations": integrations,
        "next_cursor": next_cursor,
        "partial": truncated,
    }

    limitations = ["Публичные connection_id выдаются только этим инструментом"]
    if params.get("include_context"):
        context = _owner_context(owner)
        result["context"] = context
        if not context["projects"] and context["account_context"] is None:
            limitations.append("Контекст владельца не настроен: нет проектов и account_meta")
    # Данные живут в SQLite (таблица connections); legacy JSON — только
    # источник одноразовой миграции при старте, поэтому в локаторе его нет.
    result["evidence"] = evidence.local_fixture(
        "sqlite:connections::ConnectionStore.connections_for(owner)", limitations
    )
    return result


def list_integrations(params: dict, ctx: dict) -> dict:
    return _list_integrations_for_owner(ctx["owner"], params)


def _norm_search(text: str) -> str:
    return " ".join(str(text).lower().replace("_", " ").replace("-", " ").replace(".", " ").split())


def _search_score(query: str, action_id: str, title: str, summary: str, tags: list[str], aliases: list[str]) -> int:
    """Детерминированный скоринг релевантности (больше = релевантнее)."""
    q = _norm_search(query)
    if not q:
        return 0
    q_compact = q.replace(" ", "")
    words = [w for w in q.split() if len(w) >= 2]
    aid = _norm_search(action_id)
    title_n = _norm_search(title)
    summary_n = _norm_search(summary)
    tags_n = [_norm_search(t) for t in tags]
    aliases_n = [_norm_search(a) for a in aliases]

    score = 0
    # action_id
    if q == aid or q_compact == aid.replace(" ", ""):
        score += 1200
    elif aid.startswith(q) or q in aid:
        score += 700
    # title
    if q == title_n:
        score += 1100
    elif q and q in title_n:
        score += 500
    # aliases (gate: alias query must find action)
    for alias in aliases_n:
        if not alias:
            continue
        if q == alias:
            score += 1300
        elif alias.startswith(q) or q in alias:
            score += 800
        elif words and all(any(w in aw for aw in alias.split()) for w in words):
            score += 600
    # summary
    if q and q in summary_n:
        score += 300
    # tags
    for tag in tags_n:
        if q == tag:
            score += 400
        elif q and q in tag:
            score += 200
    # token overlap fallback (keeps legacy fuzzy behavior)
    if score == 0 and words:
        hay = " ".join([aid, title_n, summary_n, " ".join(tags_n), " ".join(aliases_n)])
        hay_tokens = [t for t in hay.split() if t]
        overlap = sum(1 for w in words if any(t.startswith(w) or w in t for t in hay_tokens))
        if overlap:
            score += overlap * 50
    return score


def search_actions(params: dict, ctx: dict) -> dict:
    filters = {str(tag).strip().lower() for tag in (params.get("tags") or []) if str(tag).strip()}
    from providers.registry import is_xmlriver_action, xmlriver_enabled

    candidates: list[dict] = []
    for action_id, data in list(loader.load_actions().items()):
        if is_xmlriver_action(action_id) and not xmlriver_enabled():
            continue
        if params.get("integration_id") and data.get("source") != params["integration_id"]:
            continue
        tags = data.get("tags", [data.get("source", "yandex")])
        if filters and not filters.issubset({str(tag).lower() for tag in tags}):
            continue
        title = data.get("title", data.get("summary", action_id)[:128])
        summary = data.get("summary", "")
        aliases = list(data.get("aliases", []))
        item = {
            "action_id": action_id,
            "integration_id": data.get("source"),
            "version": data.get("version", "1.0.0"),
            "title": title,
            "summary": summary,
            "tags": tags,
            "access_mode": data.get("access_mode", "standard"),
            "kind": data.get("kind", "change" if "set" in action_id else "read"),
            "risk": data.get("risk", "medium" if "set" in action_id else "none"),
            "requires_full_access": bool(data.get("requires_full_access", False)),
            "source_account_kind": data.get("source_account_kind", "none" if not data.get("requires_connection", True) else "from_request"),
        }
        candidates.append({"item": item, "aliases": aliases, "title": title, "summary": summary, "tags": tags})

    q = str(params.get("query") or "")
    scored: list[tuple[int, str, dict]] = []
    for c in candidates:
        item = c["item"]
        score = _search_score(q, item["action_id"], c["title"], c["summary"], c["tags"], c["aliases"])
        if q and score <= 0:
            continue
        scored.append((score, item["action_id"], item))

    # Ранжирование: релевантность desc, затем action_id asc (стабильные курсоры).
    scored.sort(key=lambda x: (-x[0], x[1]))
    actions = [item for _score, _aid, item in scored]

    offset = decode_cursor(params.get("cursor"))
    limit = params.get("limit", 20)
    page = actions[offset : offset + limit]
    more = offset + limit < len(actions)
    return {
        "actions": page,
        "next_cursor": encode_cursor(offset + limit) if more else None,
        "partial": more,
        "evidence": evidence.local_catalog("catalog/actions::search()", [
            "Схема ответа приведена к живому контракту Atlas 2026-11-30"
        ]),
    }


def get_action_knowledge(params: dict, ctx: dict) -> dict:
    action_id = params["action_id"]
    data = loader.load_actions().get(action_id)
    if data is None:
        raise unknown_action(action_id)
    STORE.mark_knowledge(ctx["owner"], action_id)
    is_change = "set" in action_id
    return {
        "action_id": action_id,
        "version": data.get("version", "1.0.0"),
        "integration_id": data.get("source"),
        "title": data.get("title", data.get("summary", action_id)[:128]),
        "summary": data.get("summary", ""),
        "description": data.get("description", data.get("summary", "")),
        "aliases": data.get("aliases", []),
        "tags": data.get("tags", [data.get("source", "yandex")]),
        "when_to_use": data.get("when_to_use", [data.get("summary", "")]),
        "when_not_to_use": data.get("when_not_to_use", []),
        "constraints": data.get("limits", []),
        "limitations": data.get("limits", []),
        "limits": data.get("limits", []),
        "risk": data.get("risk", "medium" if is_change else "none"),
        "requires_full_access": bool(data.get("requires_full_access", False)),
        "examples": data.get("examples", []),
        "errors": data.get("errors", [
            {"code": "invalid_input", "summary": "Параметры не прошли проверку", "retryable": False}
        ]),
        "permissions": {
            "scope": "user",
            "access_mode": "bootstrap" if action_id.startswith("context.") else "standard",
            "connection_required_for_execute": bool(data.get("requires_connection", True)),
            "knowledge_grants_access": False,
        },
        "usage_rules": data.get("usage_rules", {"mode": "none", "applies_only_to_execute": True}),
        "confirmation_rules": data.get(
            "confirmation_rules",
            {"required_for_execute": is_change, "mode": "agent_chat_confirmed" if is_change else "none"},
        ),
        "input_schema": data.get("input_schema", {}),
        "output_schema": data.get("output_schema", {}),
        "confirmation": data.get("confirmation", {"required": False}),
        "evidence": evidence.local_catalog(f"catalog/actions/{action_id}.json", [
            "Карточка содержит входную схему, ограничения, примеры и правила подтверждения"
        ]),
    }


def _requires_connection(action: dict) -> bool:
    """Нужно ли действию подключение; неизвестный источник — fail-closed."""
    explicit = action.get("requires_connection")
    if isinstance(explicit, bool):
        return explicit
    return action.get("source") not in _accountless_sources()


def call_provider(action: dict, arguments: dict, connection: dict | None = None) -> dict:
    """Единая точка вызова адаптера; токены не передаются и не логируются.

    Dispatch унифицирован: live-источники идут через Provider.read(action_id, args, context)
    (выбор backend'а — в providers.registry, источник правды — каталог).
    """
    from mais_mcp.errors import provider_unavailable
    from providers.base import ConnectionContext
    from providers.registry import (
        backend_for,
        is_xmlriver_action,
        supports_live_action,
        xmlriver_enabled,
    )
    from providers.yandex.common import ProviderError, redact

    backend = os.environ.get("MAIS_MCP_PROVIDER_BACKEND", "fixture")
    source = action.get("source")
    action_id = action["action_id"]
    xmlriver_action = is_xmlriver_action(action_id)
    use_live = _backend_mode(source) == "live"
    token_ref = str((connection or {}).get("token_ref") or "")
    if use_live and _requires_connection(action):
        # Граница аккаунта (D005): в live-режиме токен провайдера берётся
        # только из подключения. Без подключения или без token_ref контекст
        # нельзя оставлять на значении по умолчанию — иначе читается
        # аккаунт по умолчанию, минуя проверку владельца.
        if connection is None:
            raise connection_required(action_id, source)
        if not token_ref:
            error = provider_unavailable(
                f"Provider token is not configured for this connection ({action_id})."
            )
            error.details.update(
                {"action_id": action_id, "reason": "token_missing",
                 "requestState": "not_sent", "stage": "validation"}
            )
            raise error

    context = ConnectionContext.from_connection(source, connection)
    xmlriver_marks = []
    source_sem = _acquire_source_slot(action)
    with context.apply():
        try:
            if not use_live:
                if backend != "fixture":
                    raise provider_unavailable(f"Unknown provider backend: {backend}")
                method_name = action.get("provider", {}).get("method", "generic_read")
                # generic_read/callibri_* в фикстуре зарегистрированы по action_id.
                if method_name in ("generic_read", "callibri_statistics", "callibri_sites"):
                    method_name = action_id.replace(".", "_")
                fn = METHODS.get(method_name) or METHODS.get(action_id.replace(".", "_"))
                if fn is None:
                    raise provider_unavailable("Provider method is not registered.")
                return fn(arguments)

            # Live dispatch: единый контракт Provider.read(action_id, args, context).
            # XMLRiver is a source-owned alternate backend for Wordstat actions;
            # selection/gate is centralized in providers.registry helpers.
            if xmlriver_action:
                if not xmlriver_enabled():
                    raise provider_unavailable(
                        "XMLRiver Wordstat actions require MAIS_MCP_WORDSTAT_BACKEND=xmlriver"
                    )
                from providers.xmlriver.live import BACKEND as XMLRIVER_LIVE
                from providers.xmlriver.live import (
                    set_credentials_from_env as xmlriver_credentials,
                )

                impl = XMLRIVER_LIVE
                xmlriver_marks = xmlriver_credentials()
            else:
                if not supports_live_action(action_id):
                    error = provider_unavailable(
                        f"Live method is not implemented for {action_id}"
                    )
                    error.details["action_id"] = action_id
                    raise error
                try:
                    impl = backend_for(source)
                except KeyError:
                    error = provider_unavailable(
                        f"Live backend is not registered for source '{source}'"
                    )
                    error.details["action_id"] = action_id
                    raise error

            if not hasattr(impl, "read"):
                raise provider_unavailable("Provider method is not registered.")
            try:
                return impl.read(action_id, arguments, context=context)
            except TypeError as exc:
                # Совместимость со старыми backend'ами без параметра context.
                if "context" not in str(exc):
                    raise
                return impl.read(action_id, arguments)
        except ToolError:
            raise
        except ProviderError as exc:
            details = {
                "retryable": exc.retryable,
                "status": exc.status,
                "requestState": exc.request_state or "sent",
                "stage": exc.stage or "provider",
                **(exc.details or {}),
            }
            raise ToolError(exc.code, exc.message, details=details) from exc
        except Exception as exc:
            error = provider_unavailable(redact(str(exc)))
            error.details.update({"requestState": "sent", "stage": "provider"})
            raise error from exc
        finally:
            for mark in xmlriver_marks:
                mark.var.reset(mark)
            if source_sem is not None:
                source_sem.release()


MSK = ZoneInfo("Europe/Moscow")


def _utc_iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _quota_windows(now: datetime) -> dict[str, tuple[datetime, datetime]]:
    """Текущие окна в МСК: сутки, неделя с понедельника, календарный месяц.

    Месячное окно станет анниверсари подписки в биллинге; здесь оно
    намеренно изолировано, чтобы замена затронула только эту функцию.
    """
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = day_start - timedelta(days=now.weekday())
    month_start = day_start.replace(day=1)
    next_day = day_start + timedelta(days=1)
    next_week = week_start + timedelta(days=7)
    if month_start.month == 12:
        next_month = month_start.replace(year=month_start.year + 1, month=1)
    else:
        next_month = month_start.replace(month=month_start.month + 1)
    return {
        "daily": (day_start, next_day),
        "weekly": (week_start, next_week),
        "monthly": (month_start, next_month),
    }


def _env_limit(name: str, default, cast):
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = cast(raw)
    except (TypeError, ValueError):
        return default
    return max(value, 0)


def _retry_after(now: datetime, reset: datetime) -> int:
    return max(1, int((reset - now).total_seconds()))


def _request_count(owner: str, start: datetime) -> int:
    row = db.query_one(
        "SELECT COUNT(*) AS n FROM usage_events WHERE owner=? AND at>=?",
        (owner, _utc_iso(start)),
    )
    return int(row["n"] or 0)


def _units_used(owner: str, source: str, start: datetime) -> int:
    row = db.query_one(
        "SELECT COALESCE(SUM(units), 0) AS n FROM usage_events"
        " WHERE owner=? AND source=? AND at>=?",
        (owner, source, _utc_iso(start)),
    )
    return int(row["n"] or 0)


def _cost_used(owner: str, start: datetime) -> float:
    row = db.query_one(
        "SELECT COALESCE(SUM(cost_rub), 0) AS n FROM usage_events"
        " WHERE owner=? AND at>=?",
        (owner, _utc_iso(start)),
    )
    return float(row["n"] or 0.0)


def _legacy_rollup_rows(
    owner: str, buckets: dict[str, str]
) -> dict[str, object]:
    """Строки `usage_rollups` для legacy daily/weekly окон.

    Legacy-квоты считают вызовы, units и стоимость по тем же календарным
    окнам MSK, что и rollup (`daily`/`weekly`, bucket — дата начала).
    Один запрос на оба окна; отсутствующая строка означает, что rollup ещё
    не создан (старые данные), и вызывающий использует COUNT/SUM fallback.
    """
    if not buckets:
        return {}
    clauses = " OR ".join("(window=? AND bucket=?)" for _ in buckets)
    params: list[object] = [owner]
    for window, bucket in buckets.items():
        params.extend((window, bucket))
    rows = db.query(
        "SELECT window, calls, units, cost_rub FROM usage_rollups"
        f" WHERE owner=? AND ({clauses})",
        tuple(params),
    )
    return {row["window"]: row for row in rows}


def expected_cost_for(action_id: str) -> float:
    """Ожидаемая стоимость действия до ответа провайдера."""
    return EXPECTED_COST_RUB.get(action_id, 0.0)


def _result_cost(result: dict | None, fallback: float) -> float:
    """Взять фактическую стоимость из ``result.usage.cost_rub``, если она есть."""
    usage = result.get("usage") if isinstance(result, dict) else None
    value = usage.get("cost_rub") if isinstance(usage, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return fallback
    return max(float(value), 0.0)


def check_quota(owner: str, source: str, units: int = 1, cost_rub: float = 0.0) -> None:
    """Проверить дневные/недельные/месячные лимиты по ``usage_events``.

    Запросы считаются по числу событий, Wordstat — дополнительно по units,
    платный бюджет — по ``cost_rub``. Нарушение — предсказуемый
    ``quota_exceeded`` с окном, лимитом, использованием и ``retry_after``.

    Daily/weekly счётчики берутся из `usage_rollups` (calls/cost_rub) — это
    тот же календарный MSK-бакет, что пишет `record_usage`; при отсутствии
    строки — прежний COUNT/SUM по событиям. Месячное окно legacy остаётся по
    событиям: у платных тарифов bucket привязан к периоду подписки, у Free
    месяца в rollup нет. Wordstat units тоже считаются по событиям: rollup
    не хранит разрез по source, а лимит — source-scoped.

    При включённом `MAIS_MCP_BILLING_ENABLED` тарифные лимиты авторитетны:
    legacy request-caps и дневной Wordstat-лимит units не применяются, чтобы
    не перекрывать оплаченный тариф. Денежный cost-cap остаётся всегда как
    защита от перерасхода. При выключенном флаге поведение прежнее.
    """
    source_code = str(source or "").split(".")[0]
    now = datetime.now(timezone.utc).astimezone(MSK)
    windows = _quota_windows(now)
    billing_on = _billing_enabled()
    cost_limit = _env_limit("MAIS_MCP_DAILY_COST_RUB", 0.0, float)
    # Daily/weekly bucket rollup — MSK-дата начала окна (см. `_rollup_bucket`).
    rollups = (
        _legacy_rollup_rows(
            owner,
            {
                "daily": windows["daily"][0].date().isoformat(),
                "weekly": windows["weekly"][0].date().isoformat(),
            },
        )
        if not billing_on or cost_limit > 0
        else {}
    )
    if not billing_on:
        request_limits = {
            "daily": _env_limit("MAIS_MCP_DAILY_REQUESTS", 1000, int),
            "weekly": _env_limit("MAIS_MCP_WEEKLY_REQUESTS", 5000, int),
            "monthly": _env_limit("MAIS_MCP_MONTHLY_REQUESTS", 15000, int),
        }
        for window in ("daily", "weekly", "monthly"):
            start, reset = windows[window]
            row = rollups.get(window)
            if row is not None:
                used = int(row["calls"] or 0)
            else:
                used = _request_count(owner, start)
            limit = request_limits[window]
            if used + 1 > limit:
                raise quota_exceeded(
                    f"{window.capitalize()} request quota exceeded ({used}/{limit}).",
                    retry_after=_retry_after(now, reset),
                    window=window,
                    limit=limit,
                    used=used,
                )

        quota_cfg = _SOURCE_UNIT_QUOTAS.get(source_code)
        if quota_cfg:
            start, reset = windows["daily"]
            used_units = _units_used(owner, source_code, start)
            units_limit = _env_limit(quota_cfg["env"], quota_cfg["default"], int)
            requested = max(int(units or 0), 0)
            if used_units + requested > units_limit:
                raise quota_exceeded(
                    f"Daily {quota_cfg['label']} unit quota exceeded ({used_units}/{units_limit}).",
                    retry_after=_retry_after(now, reset),
                    window="daily",
                    limit=units_limit,
                    used=used_units,
                )

    if cost_limit > 0:
        start, reset = windows["daily"]
        row = rollups.get("daily")
        if row is not None:
            used_cost = float(row["cost_rub"] or 0.0)
        else:
            used_cost = _cost_used(owner, start)
        if used_cost + float(cost_rub or 0.0) > cost_limit:
            raise quota_exceeded(
                f"Daily cost budget exceeded ({used_cost:g}/{cost_limit:g}).",
                retry_after=_retry_after(now, reset),
                window="daily",
                limit=cost_limit,
                used=used_cost,
                reset_at=_utc_iso(reset),
            )


def _billing_enabled() -> bool:
    """Второй гейт: тарифные лимиты включаются только явным флагом."""
    raw = os.environ.get("MAIS_MCP_BILLING_ENABLED", "false")
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def _check_billing_limits(
    owner: str, action_id: str, mode: str, context: dict | None = None
) -> dict:
    """Проверить лимит тарифа; при превышении — ``quota_exceeded``.

    Вызывается до провайдера. При включённом биллинге legacy request-caps и
    дневной Wordstat-лимит units пропускаются: тарифные лимиты — авторитетны,
    а `check_quota` оставляет только денежный cost-cap. Отказ по возможностям
    тарифа (`plan_required`) отделён от исчерпания units.

    `context` — out-параметр `check_limits`: заполненные подписка, окна и
    rollup-агрегаты переиспользуются записью usage, чтобы не читать их снова.
    """
    limit = billing_service.check_limits(owner, action_id, mode, context=context)
    if limit["allowed"]:
        return limit
    if limit.get("reason") == "plan_required":
        feature = str(limit.get("feature") or "feature")
        raise plan_required(
            f"Plan {limit['plan']} does not include {feature} for {action_id}.",
            limit["plan"],
            action_id,
            feature,
        )
    raise quota_exceeded(
        f"{str(limit['window']).capitalize()} unit limit exceeded "
        f"({limit['used']}/{limit['limit']}) on plan {limit['plan']}.",
        window=limit["window"],
        limit=limit["limit"],
        used=limit["used"],
        reset_at=limit["reset_at"],
        plan=limit["plan"],
        upgrade_url=UPGRADE_URL,
    )


def _reserve_billing_limits(
    owner: str,
    action_id: str,
    mode: str,
    *,
    source: str | None = None,
    cost_rub: float = 0.0,
    context: dict | None = None,
) -> dict:
    """Атомарно зарезервировать units тарифа до вызова провайдера.

    Ошибка квоты/тарифа — предсказуемый ToolError (как check_limits).
    При успехе rollup уже увеличен; запись usage_event финализируется после
    вызова, а при ошибке выполняется компенсация.
    """
    reservation = billing_service.reserve_usage(
        owner,
        source=source,
        units=None,
        action_id=action_id,
        mode=mode,
        cost_rub=cost_rub,
        context=context,
    )
    if reservation.get("allowed"):
        return reservation
    if reservation.get("reason") == "plan_required":
        feature = str(reservation.get("feature") or "feature")
        raise plan_required(
            f"Plan {reservation['plan']} does not include {feature} for {action_id}.",
            reservation["plan"],
            action_id,
            feature,
        )
    raise quota_exceeded(
        f"{str(reservation['window']).capitalize()} unit limit exceeded "
        f"({reservation['used']}/{reservation['limit']}) on plan {reservation['plan']}.",
        window=reservation["window"],
        limit=reservation["limit"],
        used=reservation["used"],
        reset_at=reservation["reset_at"],
        plan=reservation["plan"],
        upgrade_url=UPGRADE_URL,
    )


def _truthy_flag(value) -> bool:
    """Булев флаг из JSON или строки запроса."""
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def reject_extra_usage(params: dict, owner: str) -> None:
    """Отклонить ``extra_usage=true``, пока Extra Usage выключен.

    Проверяются и верхний уровень аргументов, и ``input``: клиент не должен
    получить другой биллинг, просто положив флаг в другое место. В этой волне
    Extra Usage недоступен всегда, даже при поднятом env-флаге.
    """
    if not isinstance(params, dict):
        return
    requested = _truthy_flag(params.get("extra_usage"))
    payload = params.get("input")
    if not requested and isinstance(payload, dict):
        requested = _truthy_flag(payload.get("extra_usage"))
    if not requested or billing_service.extra_usage_allowed(owner):
        return
    details = {"reason": "extra_usage_disabled"}
    action_id = params.get("action_id")
    if action_id:
        details["action_id"] = action_id
    raise invalid_input(
        "Extra usage is disabled.",
        "Remove extra_usage=true; Extra Usage is off until billing review.",
        details,
    )


def record_usage(
    owner: str,
    action_id: str,
    source: str,
    units: int,
    cost_rub: float,
    outcome: str,
    request_id: str | None = None,
    *,
    context: dict | None = None,
    increment_rollup: bool = True,
) -> None:
    """Записать usage-событие без токенов и входных данных.

    Единственный источник записи — `billing.service.record_usage`: он пишет
    событие и rollup-агрегат в одной транзакции. Позиционная сигнатура фасада
    сохранена; flag-off по-прежнему передаёт units=1 от вызывающего кода.
    `context` — результат `check_limits`, чтобы не читать подписку и rollup
    повторно.
    """
    billing_service.record_usage(
        owner,
        action_id,
        mode="",
        outcome=outcome,
        units=units,
        cost_rub=cost_rub,
        request_id=request_id,
        source=source,
        context=context,
        increment_rollup=increment_rollup,
    )


def _report_telemetry_errors(futures, kinds) -> None:
    """Учесть и залогировать ошибки телеметрии, не теряя остальные записи.

    `Writer.submit_many` при сбое пачки откатывает её и повторяет элементы по
    одному: успешные записи коммитятся, ошибочные остаются в своих Future.
    Здесь ошибки не пробрасываются, а попадают в процессный счётчик по виду
    записи (`kinds`, в порядке `futures`) и логируются типом (значения и тексты
    ошибок могут содержать пользовательские данные): телеметрия вторична и не
    должна превращать успешный вызов провайдера в отказ. Молча не глушим —
    каждая ошибка видна в счётчике и в логе.
    """
    for future, kind in zip(futures, kinds):
        exc = future.exception()
        if exc is not None:
            telemetry_health.record(kind, exc)
            log.error("telemetry write failed: %s", type(exc).__name__)


def execute_action(params: dict, ctx: dict) -> dict:
    action_id = params["action_id"]
    mode = params["mode"]
    owner = ctx["owner"]
    action = loader.load_actions().get(action_id)
    source = action.get("source") if action else None
    expected_cost = expected_cost_for(action_id)
    connection_id = params.get("connection_id")
    scope = (ctx.get("token_scope") or "").strip().lower()
    if scope == "read_only":
        kind = str((action or {}).get("kind") or "").lower()
        is_write_mode = mode in {"prepare", "execute"}
        is_write_kind = kind in {"change", "write", "execute"}
        if is_write_mode or (is_write_kind and mode not in {"read", "status", "reconcile"}):
            raise forbidden_token_scope(action_id, mode, scope)
    requires_connection = _requires_connection(action) if action else False
    # Граница аккаунта (D005): для аккаунтного источника connection_id обязателен
    # в любом режиме. null когда-то обходил проверку владельца: провайдер
    # вызывался с токеном по умолчанию. Отказ — до любой работы с провайдером.
    if requires_connection and connection_id is None:
        raise connection_required(action_id, source)
    if action and not requires_connection and connection_id is not None:
        raise invalid_input(
            "This action requires connection_id=null",
            "Wordstat regional actions are accountless.",
            {"connection_id": connection_id},
        )
    connection = None
    if connection_id is not None:
        connection = STORE.resolve(connection_id, owner, source)
    if action is None:
        raise unknown_action(action_id)
    if not STORE.has_knowledge(owner, action_id):
        raise knowledge_required(action_id)
    if mode not in action.get("modes", ["read"]):
        raise mode_not_allowed(action_id, mode)

    billing_on = _billing_enabled()
    correlation_id = params.get("correlation_id")
    outcome = "ok"
    usage_checked = False
    # Контекст check_limits (подписка, окна, rollup-строки) для записи usage:
    # заполняется только успешной проверкой, иначе запись читает всё сама.
    usage_context: dict | None = None
    # Резерв квоты (атомарный debit rollup до вызова провайдера).
    usage_reservation: dict | None = None
    usage_reserved = False
    # Флаг off сохраняет прежнюю запись units=1; при включённом биллинге
    # пишется фактическая стоимость действия из каталога.
    usage_units = units_for(action_id, mode) if billing_on else 1
    usage_cost = 0.0
    try:
        if mode == "read":
            arguments = params.get("input", {})
            violations = validate_schema(action.get("input_schema", {}), arguments, "input")
            if violations:
                raise invalid_input("Action input does not match knowledge card", details={"violations": violations})
            if billing_on:
                context: dict = {}
                reservation = _reserve_billing_limits(
                    owner, action_id, mode, source=source or action_id,
                    cost_rub=expected_cost, context=context,
                )
                usage_context = context
                usage_reservation = reservation.get("reservation")
                usage_reserved = bool(reservation.get("reserved"))
            check_quota(owner, source or action_id, cost_rub=expected_cost)
            usage_checked = True
            usage_cost = expected_cost
            data = call_provider(action, arguments, connection)
            usage_cost = _result_cost(data, expected_cost)
            result_evidence = data.pop("evidence")
            return {
                "action_id": action_id, "mode": mode, "result": data, "intent_id": None,
                "correlation_id": correlation_id, "evidence": result_evidence,
            }

        if mode == "prepare":
            arguments = params.get("input", {})
            violations = validate_schema(action.get("input_schema", {}), arguments, "input")
            if violations:
                raise invalid_input("Action input does not match knowledge card", details={"violations": violations})
            if billing_on:
                context: dict = {}
                reservation = _reserve_billing_limits(
                    owner, action_id, mode, source=source or action_id,
                    cost_rub=expected_cost, context=context,
                )
                usage_context = context
                usage_reservation = reservation.get("reservation")
                usage_reserved = bool(reservation.get("reserved"))
            check_quota(owner, source or action_id, cost_rub=expected_cost)
            usage_checked = True
            usage_cost = expected_cost
            intent, created = INTENTS.prepare(
                owner, action_id, connection_id, arguments, params["idempotency_key"]
            )
            if billing_on and not created:
                # Повтор prepare с тем же idempotency_key не списывает units.
                if usage_reserved and usage_reservation:
                    billing_service.compensate_usage(usage_reservation)
                    usage_reserved = False
                usage_units = 0
                usage_cost = 0.0
                outcome = "idempotent_reuse"
            return {
                "action_id": action_id, "mode": mode,
                "result": {
                    "intent_id": intent["intent_id"], "status": intent["status"],
                    "plan": intent["plan"], "summary_hash": intent["summary_hash"],
                    "expires_at": intent.get("expires_at"),
                    "idempotent_reuse": not created,
                },
                "intent_id": intent["intent_id"], "correlation_id": correlation_id,
                "evidence": evidence.report_state("intents::prepare"),
            }

        if mode == "execute":
            intent_id = params["intent_id"]
            if not write_enabled():
                raise write_disabled()
            # План привязан к подключению, которое пользователь видел и
            # подтвердил: выполнить его на другом подключении нельзя.
            try:
                intent = INTENTS.get(intent_id, owner)
            except KeyError as exc:
                raise intent_not_found(intent_id) from exc
            if connection_id != (intent.get("plan") or {}).get("connection_id"):
                raise invalid_confirmation("connection_id does not match the prepared plan")
            # Проверяем/резервируем квоту до confirm: иначе intent останется в
            # статусе confirmed, и повтор после сброса лимита будет отклонён.
            if billing_on:
                context: dict = {}
                reservation = _reserve_billing_limits(
                    owner, action_id, mode, source=source or action_id,
                    cost_rub=expected_cost, context=context,
                )
                usage_context = context
                usage_reservation = reservation.get("reservation")
                usage_reserved = bool(reservation.get("reserved"))
            check_quota(owner, source or action_id, cost_rub=expected_cost)
            try:
                INTENTS.confirm(intent_id, owner, params["confirmation"])
            except KeyError as exc:
                raise intent_not_found(intent_id) from exc
            except ValueError as exc:
                raise invalid_confirmation(str(exc)) from exc
            intent = INTENTS.get(intent_id, owner)
            usage_checked = True
            usage_cost = expected_cost
            data = call_provider(action, intent["plan"]["input"], connection)
            usage_cost = _result_cost(data, expected_cost)
            result_evidence = data.pop("evidence")
            INTENTS.mark_executed(intent_id, owner, data)
            return {
                "action_id": action_id, "mode": mode,
                "result": {"status": "executed", "intent_id": intent_id, "artifact": data},
                "intent_id": intent_id, "correlation_id": correlation_id,
                "evidence": result_evidence,
            }

        intent_id = params["intent_id"]
        try:
            intent = INTENTS.get(intent_id, owner)
        except KeyError as exc:
            raise intent_not_found(intent_id) from exc
        # status/reconcile бесплатны, но при включённом биллинге всё равно
        # попадают в activity как события с units=0.
        if billing_on:
            usage_checked = True
        if mode == "status":
            return {
                "action_id": action_id, "mode": mode,
                "result": {
                    "intent_id": intent_id, "status": intent["status"],
                    "artifact": intent["artifact"], "summary_hash": intent["summary_hash"],
                    "message": ("Артефакт доступен" if intent["artifact"] else "Операция ещё не завершена: артефакт недоступен"),
                },
                "intent_id": intent_id, "correlation_id": correlation_id,
                "evidence": evidence.report_state("intents::status"),
            }
        return {
            "action_id": action_id, "mode": mode,
            "result": {
                "intent_id": intent_id, "observed_status": intent["status"],
                "artifact": intent["artifact"], "read_only": True,
                "limitations": [
                    "Наблюдение состояния не подтверждает применение изменения у провайдера",
                    "Повторная запись запрещена при неизвестном исходе",
                ],
            },
            "intent_id": intent_id, "correlation_id": correlation_id,
            "evidence": evidence.report_state("intents::reconcile"),
        }
    except ToolError as exc:
        outcome = exc.code
        raise
    except Exception:
        # Непредсказуемая ошибка не должна маскироваться под успех в usage.
        outcome = "error"
        raise
    finally:
        # Резерв был атомарно списан до вызова провайдера. При неуспехе
        # компенсируем rollup и пишем событие с units=0, чтобы не списывать
        # failed call и сохранить инвариант rollup == Σ usage_events.
        event_units = usage_units
        event_cost = usage_cost
        increment_rollup = not usage_reserved
        if usage_reserved and usage_reservation and outcome not in ("ok", "idempotent_reuse"):
            try:
                billing_service.compensate_usage(usage_reservation)
            except Exception:
                log.exception("usage compensation failed owner=%s action=%s", owner, action_id)
            event_units = 0
            event_cost = 0.0
            increment_rollup = False
        elif usage_reserved and usage_reservation:
            # Успех: rollup уже зарезервирован, пишем только событие.
            # Стоимость берём из резерва, чтобы rollup.cost_rub == Σ events.cost_rub.
            increment_rollup = False
            event_cost = float(usage_reservation.get("cost_rub") or 0.0)
        if telemetry_writer.telemetry_async():
            # usage и аудит уходят одним queue-item: writer фиксирует их
            # одной транзакцией, поэтому у вызова один барьер/коммит.
            writes = []
            kinds = []
            if usage_checked:
                writes.append(
                    billing_service.build_usage_write(
                        owner, action_id, source or action_id, event_units,
                        event_cost, outcome, correlation_id,
                        context=usage_context,
                        increment_rollup=increment_rollup,
                    )
                )
                kinds.append("usage")
            elif billing_on and outcome == "plan_required":
                # Отказ по тарифу виден в activity, но не тратит units.
                writes.append(
                    billing_service.build_usage_write(
                        owner, action_id, source or action_id, 0, 0.0,
                        outcome, correlation_id,
                        context=usage_context,
                        increment_rollup=False,
                    )
                )
                kinds.append("usage")
            writes.append(
                audit.build_event_write(
                    "execute_action", owner=owner, tool="execute_action",
                    action_id=action_id, mode=mode, connection_id=connection_id,
                    outcome=outcome, input_data=params.get("input"),
                )
            )
            kinds.append("audit")
            _report_telemetry_errors(
                telemetry_writer.get_writer().submit_many(writes, wait=True),
                kinds,
            )
        else:
            # Синхронный режим: прежние две независимые записи.
            if usage_checked:
                record_usage(
                    owner, action_id, source or action_id, event_units, event_cost,
                    outcome, correlation_id, context=usage_context,
                    increment_rollup=increment_rollup,
                )
            elif billing_on and outcome == "plan_required":
                record_usage(
                    owner, action_id, source or action_id, 0, 0.0,
                    outcome, correlation_id, context=usage_context,
                    increment_rollup=False,
                )
            audit.log_event(
                "execute_action", owner=owner, tool="execute_action",
                action_id=action_id, mode=mode, connection_id=connection_id,
                outcome=outcome, input_data=params.get("input"),
            )


def _is_impersonating(ctx: dict) -> bool:
    """Detect impersonation context (web session or propagated MCP context).

    Compatibility with T-6.3: admin act-as debug tools must not work while the
    admin is impersonating another user.
    """
    if not isinstance(ctx, dict):
        return False
    if ctx.get("impersonating") or ctx.get("is_impersonating"):
        return True
    if ctx.get("impersonator"):
        return True
    real_owner = ctx.get("real_owner")
    owner = ctx.get("owner")
    if real_owner and owner and str(real_owner) != str(owner):
        return True
    return False


def _require_admin_debug(ctx: dict) -> str:
    from mais_mcp.tools import admin_debug_enabled

    actor = (ctx or {}).get("owner")
    if not admin_debug_enabled() or not auth_admins.is_admin(actor):
        # Defense-in-depth: protocol should have hidden the tool already.
        raise tool_not_found("admin")
    if _is_impersonating(ctx):
        raise ToolError(
            "forbidden",
            "Admin debug act-as is blocked during impersonation",
            "Stop impersonation before using admin debug tools.",
            {"reason": "impersonation", "retryable": False},
        )
    return str(actor)


def _resolve_target_owner(target_owner) -> dict:
    if not isinstance(target_owner, str) or not target_owner.strip():
        raise invalid_input("target_owner is required")
    owner = target_owner.strip()
    row = db.query_one(
        """
        SELECT owner, login, name, role, status, created_at, updated_at,
               CASE WHEN password_hash IS NOT NULL AND password_hash != '' THEN 1 ELSE 0 END AS has_password
        FROM users WHERE owner=? OR login=? LIMIT 1
        """,
        (owner, owner),
    )
    if row is None:
        raise invalid_input("Unknown target_owner", "Укажите существующий owner/login пользователя.")
    return dict(row)


def _safe_account_row(row: dict) -> dict:
    owner = row["owner"]
    connections_count = db.query_one("SELECT COUNT(*) AS n FROM connections WHERE owner=?", (owner,))["n"]
    projects_count = db.query_one("SELECT COUNT(*) AS n FROM projects WHERE owner=?", (owner,))["n"]
    tokens_count = db.query_one(
        "SELECT COUNT(*) AS n FROM agent_tokens WHERE owner=? AND revoked_at IS NULL",
        (owner,),
    )["n"]
    has_password = row.get("has_password")
    if has_password is None:
        has_password = bool(row.get("password_hash"))
    return {
        "owner": owner,
        "login": row.get("login") or owner,
        "name": row.get("name") or "",
        "role": row.get("role") or "user",
        "status": row.get("status") or "active",
        "created_at": row.get("created_at") or "",
        "updated_at": row.get("updated_at") or "",
        "has_password": bool(has_password),
        "connections_count": int(connections_count or 0),
        "projects_count": int(projects_count or 0),
        "agent_tokens_count": int(tokens_count or 0),
    }


def admin_list_accounts(params: dict, ctx: dict) -> dict:
    actor = _require_admin_debug(ctx)
    query = (params.get("query") or "").strip().lower()
    limit = params.get("limit", 100)
    offset = decode_cursor(params.get("cursor"))
    rows = [
        dict(r)
        for r in db.query(
            """
            SELECT owner, login, name, role, status, created_at, updated_at,
                   CASE WHEN password_hash IS NOT NULL AND password_hash != '' THEN 1 ELSE 0 END AS has_password
            FROM users
            ORDER BY created_at
            """
        )
    ]
    items = []
    for row in rows:
        hay = " ".join([str(row.get("owner", "")), str(row.get("login", "")), str(row.get("name", ""))]).lower()
        if query and query not in hay:
            continue
        items.append(_safe_account_row(row))
    page = items[offset: offset + limit]
    next_offset = offset + limit
    audit.log_event("admin_list_accounts", owner=actor, tool="admin_list_accounts", outcome="ok",
                    input_data={"query": query, "limit": limit, "offset": offset})
    return {
        "accounts": page,
        "next_cursor": encode_cursor(next_offset) if next_offset < len(items) else None,
        "evidence": evidence.make(
            source="sqlite://mais-mcp/users",
            locator="admin_list_accounts",
            authority="local-db",
            confidence="high",
            limitations=["Секреты и password_hash не возвращаются."],
        ),
    }


def admin_get_account(params: dict, ctx: dict) -> dict:
    actor = _require_admin_debug(ctx)
    target = _resolve_target_owner(params.get("target_owner"))
    account = _safe_account_row(target)
    audit.log_event("admin_get_account", owner=actor, tool="admin_get_account", outcome="ok",
                    input_data={"target_owner": account["owner"]})
    return {
        "account": account,
        "evidence": evidence.make(
            source="sqlite://mais-mcp/users",
            locator=f"admin_get_account:{account['owner']}",
            authority="local-db",
            confidence="high",
            limitations=["Секреты и password_hash не возвращаются."],
        ),
    }


def admin_list_integrations(params: dict, ctx: dict) -> dict:
    actor = _require_admin_debug(ctx)
    target = _resolve_target_owner(params.get("target_owner"))
    target_owner = target["owner"]
    result = _list_integrations_for_owner(target_owner, params)
    result["target_owner"] = target_owner
    audit.log_event("admin_list_integrations", owner=actor, tool="admin_list_integrations", outcome="ok",
                    input_data={"target_owner": target_owner})
    return result


HANDLERS = {
    "list_integrations": list_integrations,
    "search_actions": search_actions,
    "get_action_knowledge": get_action_knowledge,
    "execute_action": execute_action,
    "admin_list_accounts": admin_list_accounts,
    "admin_get_account": admin_get_account,
    "admin_list_integrations": admin_list_integrations,
}


def __getattr__(name: str):
    if name == "INTEGRATIONS":
        return _integrations()
    if name == "ACCOUNTLESS_SOURCES":
        return _accountless_sources()
    if name == "READ_DISPATCH_SOURCES":
        from providers.registry import READ_DISPATCH_SOURCES

        return READ_DISPATCH_SOURCES
    raise AttributeError(name)
