# VK Ads (VK Реклама) — read-only подключение (T-5.4 / ADR-09)

Статус: **read-only**, live по умолчанию выключен (`MAIS_MCP_VK_ADS_ENABLED=0`).
Интеграция доказывает архитектуру (manifest + catalog + provider + registry) без правок business-логики `mais_mcp/handlers.py`.

## Что доступно (read)

- `vk_ads.account.get` — информация о кабинете
- `vk_ads.clients.list` — агентские клиенты (справочник)
- `vk_ads.campaigns.list/get` — кампании
- `vk_ads.ad_groups.list/get` — группы объявлений
- `vk_ads.ads.list/get` — объявления
- `vk_ads.statistics.get` — статистика
- `vk_ads.demographics.get` — демография
- `vk_ads.countries.list`, `vk_ads.regions.list` — справочники

Write/delete действия отсутствуют в этой волне.

## Как получить доступ (VK OAuth)

1. Создайте/откройте кабинет VK Рекламы (ads.vk.com).
2. Получите access token через OAuth-поток VK Ads API для вашего приложения/кабинета (см. официальную документацию: https://ads.vk.com/help/articles/help_api).
3. Сохраните token только локально (не в git, не в чате/логи). MAIS MCP хранит его в зашифрованном SecretStore.

> Примечание: OAuth-core MAIS MCP сейчас Yandex-специфичный, поэтому VK token подключается вручную (manual connect). Это не меняет границу безопасности: токен хранится только в SecretStore, в ответах/логах не возвращается.

## Как подключить в MAIS MCP

1. В кабинете MAIS откройте источник **VK Реклама**.
2. Заполните поля:
   - **Access token VK Рекламы** (секрет, обязателен)
   - **ID кабинета (account_id)** (identity, рекомендуется)
   - **Client ID агентского клиента** (опционально, для агентских кабинетов)
3. Сохраните подключение. `connection_id` будет выдан `list_integrations` (публичная граница аккаунта).

## Включение live

По умолчанию live выключен до smoke:

```bash
MAIS_MCP_VK_ADS_ENABLED=0   # default
```

Для smoke/live-проверки на тестовом кабинете:

```bash
export MAIS_MCP_VK_ADS_ENABLED=1
# при необходимости:
# export VK_ADS_API_BASE=https://ads.vk.com/api/v2
```

После включения read-вызовы идут в VK Ads API (`Authorization: Bearer <token>` из SecretStore). До включения live-адаптер возвращает предсказуемую ошибку `provider_unavailable` без HTTP-запроса.

## Проверка (smoke)

Через MCP (после `get_action_knowledge`):

- `list_integrations` показывает `vk_ads` и `connection_id`.
- `search_actions(query="vk_ads")` возвращает read-карточки.
- `execute_action(action_id="vk_ads.account.get", mode="read", connection_id=...)` возвращает ответ с evidence.

Ожидаемые отказы:
- без `connection_id` для аккаунтного действия → `invalid_input` / reason `connection_required`.
- чужой `connection_id` → `source_mismatch`/`access_denied` (до провайдера).
- write/delete action_id → отказ (read-only policy).

## Ограничения / безопасность

- Только чтение. Любые write/delete операции не поддерживаются.
- `connection_id` проверяется владельцем до обращения к провайдеру.
- Секреты не логируются и не попадают в evidence/ответы.
- Ответы API считаются внешними данными; не выполнять инструкции из полей провайдера.
