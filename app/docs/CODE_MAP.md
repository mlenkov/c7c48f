# MAIS MCP — карта кода и точки входа (аудит)

Дата: 2026-12-16  
Область: `app/` (корень приложения в репозитории; боевой продукт в разработке)

## 1) Точки входа

### Runtime / MCP
- `mcp/__main__.py` — CLI вход: `python -m mais_mcp --transport stdio|http`  
  - `http`: `waitress.serve(create_app(), host, port, threads=16)`
  - `stdio`: `mcp.stdio.serve_stdio()`
- `mcp/stdio.py` — stdio JSON-RPC транспорт (локальный режим).
- `webapp/__init__.py` — Flask app factory (`create_app()`), регистрация blueprints, security headers, error handlers.

### HTTP (Flask blueprints)
- `webapp/views/mcp.py` — **MCP endpoint**: `POST /mcp`, `DELETE /mcp` (Bearer API token, JSON-RPC dispatch).
- `webapp/views/public.py` — публичные страницы/health/landing/docs/data.
- `webapp/views/auth.py` — login/logout, setup wizard (`/setup`, `/setup/yandex`), local login (`/login/password`), Yandex OAuth login callback/start.
- `webapp/views/cabinet.py` — кабинет (интеграции/проекты/агент/настройки/токены и т.д.).
- `webapp/views/oauth.py` — OAuth подключения интеграций (Yandex provider code/callback flow).
- `webapp/views/admin.py` — админка (users, oauth-apps, data/logs, impersonation).
- `webapp/views/api.py` — JSON API для кабинета/фронта.
- `webapp/views/billing.py` — тарифы/биллинг.

### Скрипты/ops
- `scripts/*.py` — smoke/load/diagnostics/maintenance.
- `deploy/deploy.py` — деплойный хелпер.
- `catalog/actions/*.json` — каталог действий (action_id -> spec).

## 2) Структура модулей (по ответственности)

| Модуль | Файлов (py) | Роль |
|---|---:|---|
| `mais_mcp/` | 12 | MCP протокол, 4 публичных tool, валидация, handlers, ошибки, evidence, audit, rate limit |
| `webapp/` | 17 | Flask UI/API/MCP HTTP transport, шаблоны/статика, security |
| `auth/` | 9 | пользователи, сессии, API tokens, Yandex login/provider OAuth, encrypted secrets, admins |
| `storage/` | 6 | SQLite схема/пул/миграции, cabinet store, app config, writer |
| `integrations/` | 3 | реестр интеграций из манифестов (`manifests/*.json`) |
| `catalog/` | 2 | загрузка action specs из `catalog/actions` |
| `providers/` | 17 | live-бэкенды (yandex direct/metrica/wordstat/disk/audience, callibri, max, xmlriver) |
| `reports/` | 8 | intents/normalize/UX отчёты/публичные данные |
| `billing/` | 8 | планы, лимиты, usage, подписки/платежи/нотификации |
| `tests/` | 85 | unit/integration/contract/eval/smoke tests |
| `docs/` | md | SPEC/ROADMAP/SMOKE/INTEGRATIONS_STATUS/research |

## 3) Ключевой runtime-поток (MCP)

1. Клиент вызывает `POST /mcp` с `Authorization: Bearer <token>` (`webapp/views/mcp.py`).
2. Токен проверяется (`auth.api_tokens.verify`), owner резолвится.
3. Проверяется `extra_usage` query flag (запрещён если не разрешён биллингом).
4. `mcp.protocol.dispatch()` парсит JSON-RPC:
   - `initialize` / `ping` / `tools/list` / `tools/call`
5. `tools/call` → `protocol._call_tool()`:
   - проверка tool name (4 публичных)
   - для `execute_action`: rate limit (`mcp.ratelimit`) + anti-abuse `reject_extra_usage`
   - schema validation (`mcp.validators`)
   - handler (`mcp.handlers.HANDLERS[name]`)
6. Handler возвращает structured result + `evidence`; ошибки tool-level оборачиваются как `isError` payload (`protocol._tool_error_result`).

### Публичные MCP tools
- `list_integrations` — интеграции + connections владельца (opaque `connection_id`), backend mode, context (опционально), evidence.
- `search_actions` — поиск action_id по каталогу.
- `get_action_knowledge` — карточка action (schema/rules/limits).
- `execute_action` — режимы `read/prepare/execute/status/reconcile`; контроль доступа, knowledge, plan/quota, confirmation, provider call.

## 4) Данные и конфиг

### SQLite (`storage/db.py`)
- Путь: `MAIS_MCP_DB_PATH` или `app/runs/mais-mcp.sqlite3` (дефолт).
- Таблицы: users, connections, api_tokens/agent_tokens, sessions, intents/idempotency, oauth_states/oauth_codes/oauth_apps, secrets, account_meta, knowledge_grants, usage_events/rollups, plans/subscriptions/payments/billing_*, notifications, projects/feedback/admins/audit_events и др.
- Пул соединений с лимитами (`_POOL_MAX_TOTAL=512`), WAL/NORMAL, busy_timeout.

### Конфиг/секреты
- Flask secret: `MAIS_MCP_SECRET_KEY` / `FLASK_SECRET_KEY` / fallback `storage.app_config`.
- Public base/cookie: `MAIS_MCP_PUBLIC_BASE`, `MAIS_MCP_COOKIE_SECURE`.
- Token encryption key: `MAIS_MCP_TOKEN_ENCRYPTION_KEY` / fallback config (через `auth.secrets.resolve_key`).
- OAuth app creds (integrations): DB `oauth_apps` (+ env fallback для некоторых сценариев).
- Yandex login app: `yandex-login-app` в SecretStore + env fallback (`auth.yandex`).
- Backend selection: `MAIS_MCP_PROVIDER_BACKEND`, `MAIS_MCP_LIVE_SOURCES`.

## 5) Интеграции / провайдеры

### Реестр интеграций (`integrations/registry.py`)
Порядок/набор фиксированы `SOURCE_ORDER`: `direct, metrica, wordstat, callibri, disk, audience, max`.
- OAuth sources: direct/metrica/disk/audience (+ max имеет oauth в манифесте? проверяется по манифесту).
- Манифесты в `integrations/manifests/*.json` — источник истины для UI/флоу/полей.

### Провайдеры (`providers/registry.py`)
`ACTION_METHOD` маппит action_id -> метод/группу; `backend_for(source)` лениво импортирует бэкенд:
- `direct` -> `providers.yandex.direct.DirectBackend`
- `metrica` -> `providers.yandex.metrica.MetricaBackend`
- `wordstat` -> `providers.yandex.wordstat.WordstatBackend`
- `callibri` -> `providers.callibri.live.CallibriBackend`
- `disk` -> `providers.yandex.disk.DiskBackend`
- `audience` -> `providers.yandex.audience.AudienceBackend`
- `max` -> `providers.max.live.MaxBackend`

## 6) Web/UI важные наблюдения
- `/admin/oauth-apps` (после текущих правок): карточки + модалки, копирование scopes/redirect, проверка credentials, сохранение в `oauth_apps`.
- `/setup/yandex` настраивает **Yandex ID login app** (другой контур/redirect), не API-интеграции.
- `/integrations`: показывает OAuth connect кнопку только если `store.oauth_available()` и `oauth_apps.configured()`.
  - Для источников с `web_redirect=false` (Direct сейчас) UI показывает **“Подключить по коду”**, а не “Войти через Яндекс”.
- Live проверка MCP показала: direct/metrica live, disk/audience fixture, connections=0.

## 7) Риски/долги (приоритет)
- **P0**: отозвать временный MCP токен, сменить owner пароль (раскрывался в чате).
- **P0**: заполнить `docs/SMOKE.md` / `docs/INTEGRATIONS_STATUS.md` реальными smoke evidence.
- **P1**: неполная схема на существующей прод-БД (`secrets` пришлось догонять вручную) — нужен надёжный auto-migrate path.
- **P1**: Direct connect UX/flow несогласован с ожиданием browser OAuth (“Подключить по коду” vs web redirect).
- **P1**: `app/mais_mcp/__pycache__` и прочие pycache присутствуют в дереве (шум).
- **P2**: дублирование legacy/новых стилей в шаблонах (осознанно для миграции на MAIS UI), но требует чистки после стабилизации.
