# MAIS MCP — спецификация продукта (source of truth)

Версия: 0.1  
Дата: 2026-12-14  
Статус: ACTIVE (все изменения продукта сверяются с этим документом)

## 1. Миссия

MAIS MCP — контролируемый (self-hosted) MCP-сервис для маркетинговых данных и действий в русскоязычном стеке (Яндекс/Callibri/MAX и далее), который:
- подключается к AI-клиентам (ChatGPT/Claude/Codex/Cursor/OpenCode/VS Code) через MCP;
- даёт бизнесу быстрые отчёты и диагностику по рекламным/аналитическим данным;
- безопасно выполняет действия только по явной политике подтверждений.

## 2. Принципы (не нарушать)

1. **Компактный публичный MCP фасад**: 4 инструмента — `list_integrations`, `search_actions`, `get_action_knowledge`, `execute_action`.
2. **Discovery-first**: агент сначала ищет действие и читает knowledge, потом выполняет.
3. **Безопасность по умолчанию**: read-only по умолчанию; write/execute только после явного подтверждения и policy-check.
4. **Никаких секретов в ответах/логах/UI** (кроме bootstrap env на сервере).
5. **Единый контракт ошибок/статусов** (reauth_required, validation, quota, provider_down и т.д.).
6. **Каталог действий — источник правды** (`app/catalog/actions/*`).
7. **Self-hosted контроль** (данные/секреты/аудит в нашей инфраструктуре).

## 3. Текущее ядро (зафиксировано)

### 3.1 MCP контракт
- Протокол: JSON-RPC 2.0 over HTTP (и stdio для локальной отладки).
- Инструменты (публичные): только 4.
- Режимы: `read`, `prepare`, `execute`, `status`, `reconcile` (согласно контракту/политике).
- Обязательный порядок: `list_integrations` → `search_actions` → `get_action_knowledge` → `execute_action`.

### 3.2 Источники (текущий scope кода)
- `direct`, `metrica`, `wordstat`, `callibri`, `disk`, `audience`, `max` (77 actions в каталоге на 2026-12-14).

### 3.3 Платформа
- Backend: Python 3.11, Flask 3, Waitress.
- DB: SQLite (`/srv/data/mcp` в prod), миграции/retention/jobs.
- Secrets: DB-backed encrypted secrets (Fernet) + bootstrap env.
- Кабинет: пользователи, сессии, admin, impersonation, интеграции, токены, billing UI (feature-flag).

## 4. Определение “Сервис рабочий” (MVP Production-Ready)

Сервис считается рабочим только если выполнены все пункты:

### 4.1 Функциональность
- Пользователь может войти в кабинет, подключить интеграцию, создать MCP токен.
- MCP-клиент может подключиться и выполнить минимум 3 базовых read-сценария на реальных данных (или явно помеченном demo/fixture режиме).
- Для каждого источника в MVP есть smoke-проверка: connect/status/read.

### 4.2 Надёжность/эксплуатация
- Healthcheck, systemd автоперезапуск, бэкап БД, restore-проверка.
- Логи без секретов, базовый мониторинг 5xx/latency/provider errors.
- Runbook инцидентов актуален.

### 4.3 Безопасность
- Секреты только в env/БД (зашифровано), не в git.
- Admin impersonation только для админа и с audit-событиями.
- Rate limit и лимиты токенов активны.

### 4.4 UX онбординга
- Есть инструкция “подключить за 5 минут” для OpenCode/Codex/Claude/ChatGPT/Cursor.
- Есть проверочный prompt и понятные ошибки (особенно reauth).

## 5. MVP (продажи пилотом) — границы

### 5.1 Входит в MVP
- Стабильный read-контур по: Direct, Metrica, Wordstat (+ уже подключённые Callibri/Disk/Audience/Max в статусе по факту готовности).
- Подключение MCP к внешним AI-клиентам (инструкции + проверка).
- 10 готовых сценариев (playbooks) для маркетолога/агентства.
- Кабинет: интеграции, токены, статусы, базовая диагностика.
- Admin-поддержка (impersonation, аудит).

### 5.2 Не входит в MVP
- Массовый write без подтверждений.
- Автосписания/полный billing-prod до юр./54-ФЗ go/no-go.
- “Всё-в-одном” (сайты, SMM-автопостинг, генерация креативов, CRM-платформа).
- 30+ интеграций сразу.

## 6. Модель интеграций (целевой стандарт)

Каждый новый источник добавляется одинаково:
1. **Каталог действий** (schema, mode, limits, examples, evidence).
2. **Provider adapter** (auth, request/response mapping, errors).
3. **Connection/UI flow** (connect/reconnect/status).
4. **Secrets/auth** (DB encrypted, scopes, reauth).
5. **Tests** (unit + contract + e2e + smoke).
6. **Docs/playbooks** (как использовать, типовые сценарии).
7. **Observability** (audit/usage/ошибки).

### 6.1 Статусы готовности источника
- `planned` — только в roadmap.
- `stubbed` — каталог/контракт есть, без live.
- `live-beta` — live read работает на ограниченных аккаунтах.
- `ga-read` — стабильный read для пользователей.
- `ga-write` — безопасные write-сценарии с подтверждением.

## 7. Дорожная карта интеграций (приоритет)

Источник ориентира по набору: Lidfly (docs/connectors list).

### Волна A (ядро, первая)
- Direct (углубление), Metrica (углубление), Wordstat (углубление), Webmaster (новый), Audience (углубление).

### Волна B (RU каналы/кабинеты)
- VK Ads, ВКонтакте, Telegram, MAX (довести), Avito, Avito Ads.

### Волна C (Яндекс экосистема / e-com)
- AppMetrica, Яндекс Товары, Яндекс Еда (+ углубление Callibri/Disk).

### Волна D (CRM/коллтрекинг/междунар. по спросу)
- Bitrix24, amoCRM/RetailCRM, Calltouch/UIS/Mango/Novofon/Roistat, Google Ads/GA4.

## 8. Клиентские подключения (onboarding, обязательно)

Поддерживаем инструкции и проверку подключения для:
- ChatGPT
- Claude / Claude Code
- Codex
- Cursor
- OpenCode
- VS Code (MCP-compatible extensions)

Требование: одна страница/док с копируемыми конфигами, MCP URL, шагами auth, проверочным prompt и troubleshooting.

## 9. Безопасность и комплаенс

- Секреты: только env/DB (encrypted), без файлов `.secrets` в runtime.
- Логи/audit: без токенов/PII-секретов; только allowlisted поля.
- Права: owner/admin/support (support через impersonation).
- Write policy: preview/confirm обязательны; destructive действия отдельно.
- Биллинг/оплата: включение только после отдельного go/no-go (54-ФЗ, чеки, оферта, возвраты).

## 10. Метрики успеха

- Time-to-first-value < 10 минут.
- Connection success rate > 95%.
- MCP read success rate > 98% (на валидных запросах).
- Activation: >= 3 успешных сценария за 7 дней.
- Pilot-to-paid conversion (цель задаётся отдельно).

## 11. Текущий фокус (следующие реализации по SPEC)

1. P0: live-ready контур текущих 7 источников + smoke evidence.
2. P0: onboarding docs/UX для AI-клиентов (единая инструкция).
3. P1: 10 сценариев (playbooks) + шаблоны отчётов.
4. P1: нормализация ошибок/статусов в UI и MCP.
5. Затем Волна A (Webmaster + углубление Direct/Metrica/Wordstat/Audience).

## 12. Правило изменений

- Любая новая фича/интеграция должна ссылаться на раздел этого SPEC.
- Если реализация меняет границы/принципы — сначала обновить SPEC, потом код.
- Статусные документы: `docs/SPEC.md` (что делаем), `docs/ROADMAP.md` (когда/очередность), `docs/DECISIONS.md` (почему).
