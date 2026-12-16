# Контракт (как зафиксировано в промпте проекта)

**Источник:** `https://atlas-mcp.ru/docs/mcp` (основная страница),
`https://atlas-mcp.ru/docs/context`, `https://atlas-mcp.ru/docs/safety`,
`https://atlas-mcp.ru/docs/getting-started`, `https://atlas-mcp.ru/docs/sources`.
**Дата снятия:** 2026-11-30.
**Статус:** ниже — дословная копия пунктов §1 исходного промпта; расхождения с живым
сайтом и неразрешённые детали вынесены в `docs/research/atlas-contract.md`.

Не выдумывай контракт. Он публичный и зафиксирован в `https://atlas-mcp.ru/docs/mcp`:

- **Транспорт** HTTP, адрес вида `https://<host>/mcp`, авторизация `Bearer <API_TOKEN>`.
- **Публичный фасад ровно из 4 инструментов** (не делай 200 инструментов!):
  - `list_integrations` — каталог источников; из поля `connections` берётся `connection_id`;
  - `search_actions` — поиск действия по задаче, возвращает `action_id`;
  - `get_action_knowledge` — карточка знания по `action_id`: входная схема, ограничения, примеры, правила подтверждения;
  - `execute_action` — выполнение разрешённого действия.
- **Строгий порядок вызовов**: `list_integrations` **или** `search_actions` → `get_action_knowledge` → `execute_action`. Пропускать получение знания нельзя.
- **Режимы `mode`** у `execute_action`: `read` (input + idempotency_key), `prepare` (план без записи), `execute` (intent_id + confirmation), `status` (опрос долгой операции), `reconcile` (уточнить неизвестный исход только чтением). Лишние поля отвергаются; неизвестный режим/инструмент — предсказуемая ошибка, а не тихий обход.
- **Пример чтения**: `{"action_id":"direct.campaigns.list","connection_id":"<...>","mode":"read","input":{}}`.
- **Подтверждение изменения**: после явного согласия пользователя в чате → `prepare` → сверить план → `execute` с тем же `intent_id` и `confirmation = {"mode":"agent_chat_confirmed","confirmed":true,"summary_hash":"<хеш плана из prepare>"}` → проверить через `status`. Хеш и `intent_id` привязаны к точному плану; чужие отклоняются. Full Access сам по себе не заменяет согласия.
- **Долгие операции** возвращают `intent_id` instead of данных; агент опрашивает `status` до терминального состояния и только потом берёт артефакт. Пустой «успех» запрещён.
- **`connection_id` — публичная граница аккаунта**: выдаётся только `list_integrations`, сервер проверяет владельца перед любым обращением к провайдеру; подменять числовым ID нельзя. Для безаккаунтного Wordstat `connection_id = null`.
- **Контекст** (`https://atlas-mcp.ru/docs/context`): цели/KPI, регионы, продукты, правила качества заявок, ограничения (что нельзя менять без согласования), часовой пояс, атрибуция. Токены/пароли **никогда** не пишутся в контекст и не уходят в MCP/логи — хранятся зашифрованно.
- **Модель доступа**: по умолчанию read-only; полный доступ — отдельно на каждый аккаунт; данные провайдера на сервере не хранятся, передаются только по запросу.

Эти пункты — наш контракт.

## Дополнительно снято с живого сайта 2026-11-30 (не подменяет копию выше)

- Неавторизованный `POST /mcp` → HTTP 401, тело
  `{"error":{"code":"unauthenticated","message":"Invalid or expired access token"}}`,
  заголовок `WWW-Authenticate: Bearer resource_metadata="http://atlas-mcp.ru/.well-known/oauth-protected-resource"`.
- `GET /api/public/sources` — публичный список кодов источников (33 кода); для нашего
  MVP релевантны `direct`, `metrica`, `wordstat`.
- В `/docs/safety`: «Показывайте пользователю точный план перед любым изменением»,
  «Не повторяйте запись после таймаута или неизвестного исхода: сначала status, затем reconcile»,
  «Не подтверждайте план, который пользователь не видел».
- В `/docs/mcp`: карточка `get_action_knowledge` содержит входные поля, ограничения,
  примеры и правила подтверждения; лишние поля режим отвергает (например, чтение не
  принимает `confirmation`, выполнение не принимает `input`).

## Ошибки лимитов и тарифов (снято с реализации 2026-12-07)

Фасад остаётся из четырёх инструментов; ошибки приходят внутри `tools/call`
как `error.code` с `error.details`, а не отдельными MCP-инструментами.

- **`plan_required`** — тариф не включает возможность. `details`:
  `plan`, `action_id`, `feature` (`write` / `reports` / `wordstat_paid`),
  `retryable: false`. Проверяется до расхода units.
- **`quota_exceeded`** — исчерпано окно тарифа или локальный rate limit.
  `details`: `window` (`daily` / `weekly` / `monthly` / `second`), `limit`,
  `used`, `reset_at` (ISO UTC) либо `retry_after` (секунды), `plan`,
  `upgrade_url`. `window: "second"` — локальный лимит 10 запросов в секунду на
  owner; он действует независимо от `MAIS_MCP_BILLING_ENABLED`.
- **`token_limit`** — попытка создать больше 20 API-токенов на owner (кабинет
  и API создания токенов): `details.reason = "token_limit"`, `limit = 20`,
  `used`. Ограничение не зависит от `MAIS_MCP_BILLING_ENABLED`.
