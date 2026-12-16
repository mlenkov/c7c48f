# Реестр OAuth-приложений Яндекса (MAIS MCP)

## Цель
Единая система имён и параметров для OAuth-приложений Яндекса, чтобы не плодить дубли и быстро понимать, какое приложение за что отвечает.

## Соглашение по именованию

Формат:
`mais-mcp-{env}-{purpose}-{service}`

Где:
- `env`: `prod` / `dev` / `local`
- `purpose`: `login` (авторизация пользователей) или `api` (доступ к API сервисов)
- `service`: `direct`, `metrica`, `wordstat`, `audience`, `disk`, `all` (только если осознанно)

Примеры:
- `mais-mcp-prod-login-yandex` — вход в MAIS MCP через Яндекс ID
- `mais-mcp-prod-api-direct` — доступ к API Яндекс Директа
- `mais-mcp-prod-api-metrica` — доступ к API Метрики
- `mais-mcp-dev-api-direct` — dev-версия для локалки/стенда

Правила:
- Одно приложение = одна понятная зона ответственности.
- Не смешивать “логин пользователей” и “API сервисов” в одном приложении.
- Для прода и dev использовать разные приложения/redirect URI.
- В описании всегда указывать продукт, среду и callback/назначение.

## Решение по названию (Display name)

Выбран **Вариант A**:
- Авторизация: **`MAIS`**
- Подключения сервисов: **`MAIS Direct`**, **`MAIS Metrica`**, **`MAIS Disk`**, **`MAIS Audience`**, **`MAIS Wordstat`** (если будет OAuth)

Принцип: пользователю показываем понятное бренд+сервис имя; технический ID держим во внутреннем реестре.

## Канонический реестр (целевой)

> Client secret **не хранить** в репозитории/доках. Хранить только в SecretStore (`/admin/oauth-apps`, `/setup/yandex`) или в секретном менеджере.

| Display name (видит пользователь) | Yandex Client ID | Product | Env | Purpose | Platform | Service | Scopes | Redirect URI | Где используется в MAIS MCP | Статус | Owner/аккаунт | Notes |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `MAIS` | `ca017dad83724f02922cc0d50439401d` | MAIS MCP | prod | login | Web | yandex-id | `login:info login:email login:avatar` | `https://mcp.mais.su/auth/yandex/callback` | `/setup/yandex` → `yandex-login-app` (SecretStore) | ACTIVE | analytics.mais | Тип приложения: **Для авторизации пользователей**. Suggest Hostname: `mcp.mais.su` (только если включим Яндекс ID Suggest/виджет) |
| `MAIS Direct` | `0c6f69853c994f679fc77dc2e625cc86` (временно; заменить на `7c3651609fae4b4dafc16ec71f1ec55e`) | MAIS MCP | prod | api | Web | direct | `direct:api login:info` | `https://mcp.mais.su/oauth/yandex-provider/callback` | `/admin/oauth-apps` source=`direct` | ACTIVE (temp) | analytics.mais | Тип: **Доступ к API сервисов Яндекса**. Нужен `login:info` для web-callback привязки владельца. |
| `MAIS Metrica` | `62c8bf8e5a5648ed80261e8941eaa317` | MAIS MCP | prod | api | Web | metrica | `metrika:read login:info` | `https://mcp.mais.su/oauth/yandex-provider/callback` | `/admin/oauth-apps` source=`metrica` | ACTIVE | analytics.mais | Минимум read; `login:info` для привязки владельца. |
| `MAIS Wordstat` | `` | MAIS MCP | prod | api | Web | wordstat | `wordstat:api` | `https://mcp.mais.su/auth/yandex/callback` | `/admin/oauth-apps` (если Wordstat через OAuth; иначе API key в подключении) | TODO | analytics.mais | Уточнить фактический flow Wordstat в проекте |
| `MAIS Audience` | `a2d53c6392224c4fb6272a1c16bcd5c1` | MAIS MCP | prod | api | Web | audience | `audience:read login:info` | `https://mcp.mais.su/oauth/yandex-provider/callback` | `/admin/oauth-apps` source=`audience` | ACTIVE | analytics.mais | Для MVP read; `login:info` для привязки владельца. |
| `MAIS Disk` | `d7709b69172d411f9ca0582e5f873adb` | MAIS MCP | prod | api | Web | disk | `yadisk:disk login:info` | `https://mcp.mais.su/oauth/yandex-provider/callback` | `/admin/oauth-apps` source=`disk` | ACTIVE | analytics.mais | `yadisk:disk` для Диска; `login:info` нужен для привязки согласия к владельцу сессии. |
| `MAIS` (dev) | `` | MAIS MCP | dev | login | Web | yandex-id | `login:info login:email login:avatar` | `http://127.0.0.1:<port>/auth/yandex/callback` | локальная разработка | OPTIONAL | analytics.mais | Отдельный redirect |
| `MAIS <Service>` (dev) | `` | MAIS MCP | dev | api | Web | direct/metrica/... | по сервису | локальный callback | локальная разработка | OPTIONAL | analytics.mais | По необходимости |

## Маппинг текущих приложений (как есть в Яндексе)

| Текущее имя в Яндексе | Платформа | Дата | Статус (по скрину) | Предполагаемая роль | Рекомендация |
|---|---|---|---|---|---|
| `mais-mcp-login` | Web | 01.12.2026 | Подключен | Login для MAIS MCP | Переименовать в `mais-mcp-prod-login-yandex` (или оставить имя, но зафиксировать в реестре как canonical alias) |
| `teplit-report` | — | 07.12.2026 | Подключен | Чужой/другой проект | Не использовать для MAIS MCP; вести отдельно |
| `yandex-audience` | Web | 07.12.2026 | Подключен | Audience API | Использовать как `mais-mcp-prod-api-audience` (проверить scopes/redirect) |
| `yandex-direct` | Web | 07.12.2026 | Подключен | Direct API | Кандидат на `mais-mcp-prod-api-direct` (сверить с `yandex-direct-api`) |
| `yandex-direct-api` | — | 30.11.2026 | Подключен | Direct API (дубль?) | Проверить дубликат; оставить один canonical, второй вывести из использования |
| `yandex-disk` | Web | 07.12.2026 | Подключен | Disk API | Использовать как `mais-mcp-prod-api-disk` (проверить scopes) |
| `yandex-metrika` | Web | 07.12.2026 | Подключен | Metrica API | Использовать как `mais-mcp-prod-api-metrica` (проверить scopes) |

## Что нужно проверить для каждого существующего приложения

| Поле | Зачем |
|---|---|
| Тип приложения | `login` и `api` нельзя путать |
| Client ID | Внести в MAIS MCP |
| Client secret | Внести в MAIS MCP (секрет хранить только в secret store) |
| Redirect URI | Должен совпадать с `MAIS_MCP_PUBLIC_BASE + /auth/yandex/callback` |
| Scopes | Должны покрывать нужные инструменты MAIS MCP |
| Платформа/доступ | Web, корректные права |
| Владелец | Аккаунт команды (не личный случайный) |
| Статус | Подключен/рабочий |

## Минимальный набор для запуска MAIS MCP (prod)

1. `mais-mcp-prod-login-yandex` (login:info login:email) — **обязательно**
2. `mais-mcp-prod-api-direct` (direct:api)
3. `mais-mcp-prod-api-metrica` (metrika:read)
4. `mais-mcp-prod-api-audience` (audience:read)
5. `mais-mcp-prod-api-disk` (cloud_api:disk.read cloud_api:disk.info)

Остальные — по мере включения интеграций.
