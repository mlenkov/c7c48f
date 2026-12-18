# Preview mais-mcp (аналог публичного фасада Atlas)

Поднят на хабе `ocs-vps`, опубликован в интернет через Tailscale Funnel с HTTPS — это живой аналог `https://atlas-mcp.ru/mcp`. Отдельный домен — позже (D040).

## Адреса

- MCP: `https://ocs-vps.tailde2bf2.ts.net/mcp`
- Healthcheck: `https://ocs-vps.tailde2bf2.ts.net/healthz`
- Админка: `https://ocs-vps.tailde2bf2.ts.net/admin`
- Тарифы: `https://ocs-vps.tailde2bf2.ts.net/pricing`
- Биллинг владельца: `https://ocs-vps.tailde2bf2.ts.net/billing`
- Биллинг админа: `https://ocs-vps.tailde2bf2.ts.net/admin/billing`
- Документация: `https://ocs-vps.tailde2bf2.ts.net/docs`

## Токен

Токен создан локально и лежит в `.secrets/preview-token.txt` (gitignored, права 600).
Ни в чат, ни в конфиги проекта он не пишется — прочитайте его локально:

```bash
cat /srv/mais/mcp/secrets/preview-token.txt
```

Заголовок: `Authorization: Bearer <токен из файла>`.

## Подключение агентов

Codex (`~/.codex/config.toml`):

```toml
[mcp_servers."mais-mcp"]
url = "https://ocs-vps.tailde2bf2.ts.net/mcp"
http_headers = { Authorization = "Bearer <TOKEN>" }
```

Claude Code:

```bash
claude mcp add --transport http --scope user mais-mcp \
  https://ocs-vps.tailde2bf2.ts.net/mcp --header "Authorization: Bearer <TOKEN>"
```

OpenCode (stdio, локально на хабе):

```bash
cd /srv/mais/mcp/app
opencode mcp add mais-mcp -- python3 -m mais_mcp
```

Inspector:

```bash
npx @modelcontextprotocol/inspector --cli \
  --server-url https://ocs-vps.tailde2bf2.ts.net/mcp \
  --header "Authorization: Bearer $(cat .secrets/preview-token.txt)" \
  --method tools/list --strict
```

## Точка входа

`/` — публичный лендинг как у Atlas (CTA «Подключить агента», документация, вход); `/getting-started` — создание MCP API-токена, готовый промпт и статус подключения агента; `/dashboard` — дашборд после входа.

## Хранилище

Пользователи, подключения, API-токены, сессии, intents и аудит — в SQLite `runs/mais-mcp.sqlite3` (WAL). Секреты провайдеров — в зашифрованных `.secrets/*.enc`. Legacy JSON мигрируются автоматически при первом старте.

## Вход и регистрация

`/login` — центрированная OAuth-карточка в стиле opencode.ai/console/login; резервный вход по токену — `/login/token`.

Разные пользователи входят через Яндекс; первая авторизация создаёт аккаунт. Каждый видит только свои подключения и токены. `demo-owner` — администратор, ему доступен раздел `/users`.

`/login` — вход через Яндекс OAuth (кнопка «Войти через Яндекс») или по MCP API-токену. OAuth-приложение: `mais-mcp-login`, callback `https://ocs-vps.tailde2bf2.ts.net/auth/yandex/callback`.

## Темы и AI-режим

Переключатель темы — внизу левого рейла (System → Light → Dark, хранится в localStorage). Кнопка с иконкой `[>]` переключает AI-режим внутри страницы: контент заменяется Markdown-версией по `.md`-адресу, меню и тема сохраняются, повторный клик возвращает HTML (`/index.md`, `/docs.md`, `/catalog/<action>.md`) с `text/markdown` и canonical-заголовком — как у opencode.ai. Индекс для ИИ: `/llms.txt`.

## Подключение Callibri

В `/admin` → «Подключить Callibri»: email + токен → проверка `GET /get_sites` → выбор `site_id` из реально доступных проектов → подключение. Без успешной проверки connection не создаётся.

## Живые данные и отчёты

`/reports` — недельный отчёт по источникам (после входа, владелец видит свои
подключения). Каждый блок несёт `kind`: `live`, `fixture`, `blocked` или `error`;
фикстура никогда не выдаётся за данные провайдера. `/status` — публичная страница
режима каждого источника и блокеров.

На 2026-12-05 в этом worktree все четыре источника в live-режиме — `blocked`:
`scripts/live_smoke.py` вернул 4 × `blocked` (нет ключа шифрования и
`YANDEX_FOLDER_ID`). Внешние блокеры: заявка Direct API, 0 счётчиков Метрики,
Wordstat Cloud без оплаты, токен/site_id Callibri. Выборочный live задаётся
`MAIS_MCP_LIVE_SOURCES` (например, `metrica`), но без credential источник
остаётся `blocked`. Доказательства — `docs/live-readiness.md`.

## Биллинг и тарифы

`/pricing` — публичные тарифы и лимиты (4 плана: Free + Старт/Про/Агентство).
`/billing` — кабинет владельца: план и его окна лимитов (у Free только дневное,
у платных — день/неделя/месяц), использование, платежи и чеки
(`/billing/invoices/<payment_id>`); гость получает `302` на `/login`.
`/admin/billing` — подписки, MRR и платежи только для админа (`403` остальным).

Биллинг **выключен по умолчанию** (`MAIS_MCP_BILLING_ENABLED=false`): страницы
и учёт `usage_events` работают, тарифные лимиты и уведомления включаются только
флагом. Extra Usage выключен; `extra_usage=true` отклоняется.

Платёжный провайдер — Альфа-Банк Интернет-эквайринг. Live-контур **blocked**:
в worktree нет merchant-доступа банка, а 54-ФЗ, чеки и возвраты не подтверждены.
Платежи не запускать до решения владельца.

На 2026-12-07 production (этот preview) ещё отдаёт сборку без billing-страниц:
`GET /pricing`, `/billing`, `/admin/billing` → `404`, `/healthz` → `200`.
Выкатка billing-кода — отдельный шаг; production в рамках задачи не менялся.

## Страницы продукта (оболочка Atlas)

`/` — обзор и первые шаги, `/integrations` — источники и подключения, `/projects` — контекст/KPI/ограничения, `/agent` — подключения агентов и конфиги, `/catalog` и `/catalog/<action_id>` — каталог и карточка действия, `/reports` — недельный отчёт по источникам, `/balance` — лимиты, `/status` — статус источников, `/docs` — документация.

Вход в оболочку — через `/admin/login` с тем же токеном (HttpOnly-сессия).

## Что можно проверить

- ровно 4 инструмента, живые схемы Atlas;
- `list_integrations` → `direct`, `metrica`, `wordstat`, `callibri`;
- 59 действий в каталоге (39 read + 1 simulated write Direct, 3 Метрика, 13 Wordstat, 3 Callibri);
- полная цепочка `list_integrations/search_actions → get_action_knowledge → execute_action`;
- evidence, `content_trust: untrusted`, негативные тесты;
- админка: добавление подключений, зашифрованное сохранение токенов, контекст.

## Ограничения preview

- Публичный HTTPS через Tailscale Funnel; отдельный домен — позже.
- Live-код готов для Direct, Metrica, Wordstat и Callibri; живых ответов на
  2026-12-05 нет — smoke вернул 4 × `blocked`. Fixture-данные помечены
  `authority: local-fixture`.
- Direct ждёт одобрения заявки API, Metrica — счётчика с доступом, Wordstat —
  платёжного аккаунта Cloud или ключей XmlRiver, Callibri — токена и `site_id`.
- Проверено 2026-12-05: `/healthz` → `200`, `POST /mcp` без Bearer → `401`.

Перезапуск: `cd /srv/mais/mcp/app && ./deploy/preview.sh`.
Остановка: `kill $(pgrep -f 'mcp --transport http --host 100.75.118.96')`.

## Эксплуатация

Production unit подготовлен в репозитории (`deploy/mais-mcp.service`, Waitress на
`127.0.0.1:18773`), но на 2026-12-05 в `/etc/systemd/system` он ещё не установлен:
там включён legacy `mais-mcp-public.service`, который падает с `Address already in use`,
а порт обслуживает Waitress, запущенный вручную. Пока контур живёт на ручном процессе.
Порядок безопасного перехода на unit, обновление, backup, rollback, инциденты и ротация
токенов — в `docs/runbook.md`. Ежедневный backup:
`scripts/backup_db.sh /var/backups/mais-mcp`.
