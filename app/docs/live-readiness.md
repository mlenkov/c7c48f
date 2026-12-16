# Live-готовность источников

Матрица доступа на 2026-12-05. Состояния: `live` (есть credential и успех за 24 часа),
`degraded` (ошибка после успеха), `blocked` (нет credential или внешний блокер),
`demo` (fixture, не данные провайдера). `blocked` — нормальный результат, если доступ
ещё не выдан: он фиксирует факт, а не маскирует его под успех.

## Матрица

| Источник | Credential | Endpoint | Внешний блокер | Действие владельца | Команда проверки | Статус | Дата |
|---|---|---|---|---|---|---|---|
| `direct` | OAuth-токен в зашифрованном `.secrets/*.enc` | `https://api.direct.yandex.com/json/v5/campaigns` | Заявка API не одобрена (error 58 «Незавершённая регистрация»); sandbox `api-sandbox.direct.yandex.com` не резолвится | Ждать одобрения заявки; sandbox считать доступным только после успешного DNS/HTTP-прогона; до этого — mock-тесты | `.venv/bin/python scripts/live_smoke.py --source direct --json`; `getent hosts api-sandbox.direct.yandex.com` | `blocked` | 2026-12-05 |
| `metrica` | OAuth-токен в зашифрованном `.secrets/*.enc` | `https://api-metrika.yandex.net/management/v1/counters` | В аккаунте `analytics.mais` 0 счётчиков Метрики | Создать счётчик или получить доступ к счётчику клиента | `.venv/bin/python scripts/live_smoke.py --source metrica --json` | `blocked` | 2026-12-05 |
| `wordstat` | API-ключ Yandex Cloud + `YANDEX_FOLDER_ID` | `https://searchapi.api.cloud.yandex.net/v2/wordstat/getRegionsTree` | Cloud без платёжного аккаунта: `getRegionsTree` → 403 PermissionDenied | Привязать карту к Cloud для `wordstat.regions.tree.get`. XmlRiver — отдельный путь (`wordstat.xmlriver.dynamics.get` / `top_requests.get`, `MAIS_MCP_WORDSTAT_BACKEND=xmlriver`); он **не** делает `regions.tree.get` live | `.venv/bin/python scripts/live_smoke.py --source wordstat --json` (Cloud `regions.tree.get`); XmlRiver — через `execute_action` (`connection_id: null`, источник без аккаунта) | `blocked` | 2026-12-05 |
| `callibri` | `user_email` + `user_token` + `site_id` | `https://api.callibri.ru/get_sites` | Токен и `site_id` не сконфигурированы; нужна проверка через `/get_sites` | Проверить доступ через `/get_sites` и записать `site_id` в connection | `.venv/bin/python scripts/live_smoke.py --source callibri --json` | `blocked` | 2026-12-05 |
| `disk` | OAuth-токен `yandex-disk` в зашифрованном `.secrets/*.enc` | `https://cloud-api.yandex.net/v1/disk/resources` | OAuth-приложение создано, токен в этом окружении не выдан | Админ вводит client secret в `/admin/oauth-apps`, пользователь подключает Диск | `execute_action disk.files.list` после `list_integrations` | `blocked` | 2026-12-07 |
| `audience` | OAuth-токен `yandex-audience` в зашифрованном `.secrets/*.enc` | `https://api-audience.yandex.ru/v1/management/segments` | OAuth-приложение создано, токен в этом окружении не выдан | Админ вводит client secret в `/admin/oauth-apps`, пользователь подключает Аудитории | `execute_action audience.segments.list` после `list_integrations` | `blocked` | 2026-12-07 |
| `max` | Бот-токен MAX в зашифрованном `.secrets/*.enc` + `chat_id` подключения | `https://platform-api2.max.ru/me` | Токен MAX не сконфигурирован; домен использует сертификат Минцифры, который может отсутствовать в доверенных на Linux — сетевой тест не делался | Создать бота MAX, сохранить токен и `chat_id` в подключении; проверить TLS на целевом хосте | `execute_action max.me.get` после `list_integrations` | `blocked` | 2026-12-07 |

`MAIS_MCP_WORDSTAT_BACKEND=xmlriver` маршрутизирует только действия
`wordstat.xmlriver.*`; `wordstat.regions.tree.get` всегда идёт в Yandex Cloud
Search API и при заблокированном Cloud остаётся `blocked`.

## Факт прогона 2026-12-05

Команда финального гейта:

```bash
.venv/bin/python scripts/live_smoke.py \
  --source direct --source metrica --source wordstat --source callibri --json
```

Результат в 11:54:36Z: все четыре источника — `blocked`, код возврата `0`;
токены и заголовки `Authorization` в выводе отсутствуют. Более ранний прогон
в 08:42:29Z дал тот же результат.

- `direct`, `metrica`, `callibri`: `Token encryption key is not configured` — в этом
  worktree нет `.secrets/encryption.key` и `MAIS_MCP_TOKEN_ENCRYPTION_KEY`.
- `wordstat`: `YANDEX_FOLDER_ID and encrypted Yandex Cloud API key are required`.

Это ограничение локального worktree, а не доказательство отсутствия доступов в
production-окружении. Внешние блокеры из таблицы (заявка Direct, 0 счётчиков Метрики,
Cloud без оплаты, Callibri `site_id`) остаются в силе независимо от локального прогона.

## Evidence

| Факт | `status` | `source` | `retrieved_at` | `authority` | `confidence` | `locator` | `limitations` |
|---|---|---|---|---|---|---|---|
| Smoke вернул 4 × `blocked` без секретов | `OBSERVED` | `live://{direct,metrica,wordstat,callibri}` | 2026-12-05T11:54:36Z | `observed-error` | `low` | `scripts/live_smoke.py` | Прогон в worktree без ключа шифрования и `YANDEX_FOLDER_ID` |
| `api-sandbox.direct.yandex.com` не резолвится; `api.direct.yandex.com`, `api-metrika.yandex.net`, `searchapi.api.cloud.yandex.net`, `api.callibri.ru` резолвятся | `OBSERVED` | DNS через `getent hosts` | 2026-12-05 | `observed-response` | `high` | `getent hosts <host>` | DNS-ответ не доказывает доступность HTTP/авторизации |
| Direct: заявка API не одобрена (error 58) | `OBSERVED` | `docs/research/atlas-contract.md` §7 + `evidence.json` | 2026-11-30 | `observed-response` | `high` | §7 «Реальные доступы и внешние блокеры»; `evidence.json` EV-21, EV-23 | Источник снят 2026-11-30; статус заявки на 2026-12-04 повторно не подтверждён |
| Metrica: 0 счётчиков в аккаунте | `OBSERVED` | `docs/research/atlas-contract.md` §7 + `evidence.json` | 2026-11-30 | `observed-response` | `high` | §7 «Реальные доступы и внешние блокеры»; `evidence.json` EV-20 | HTTP 200, `{"rows":0,"counters":[]}`; повторно не проверено |
| Wordstat: Cloud без платёжного аккаунта | `OBSERVED` | `docs/research/atlas-contract.md` §8 + `evidence.json` | 2026-11-30 | `observed-response` | `high` | §8 «Попытка закрыть блокеры»; `evidence.json` EV-24 | `getRegionsTree` → 403 PermissionDenied; нужен платёжный аккаунт Cloud |
| Callibri: нужны `user_email`, `user_token`, `site_id` | `OBSERVED` | `providers/callibri/live.py` | 2026-12-04 | `observed-code` | `high` | `providers/callibri/live.py` | Код читает поля, но живые значения не подтверждены |
| Sandbox Direct недоступен, пока DNS/HTTP не пройдут | `INFERRED` | DNS-прогон в live-волне | 2026-12-05 | `observed-response` | `medium` | `getent hosts api-sandbox.direct.yandex.com` | Отсутствие DNS-записи не исключает появление sandbox позже |
| MAX: база `platform-api2.max.ru`, `Authorization: <token>` без префикса, `GET /chats` не поддерживается с июня 2026 | `OBSERVED` | https://dev.max.ru/docs-api | 2026-12-07 | `official-doc` | `high` | `docs/research/max-api.md` | Документация прочитана, сетевой ответ не получен |
| MAX: сертификат Минцифры может отсутствовать в доверенных на Linux | `INFERRED` | факт из задачи и документации | 2026-12-07 | `observed-code` | `medium` | `docs/research/max-api.md` | TLS не проверялся; live-статус остаётся `blocked` |

## Как обновлять

1. Прогнать smoke по нужному источнику: `--source <code> --json`.
2. Взять `state` из вывода и передать факты в `reports.live_readiness.status(...)`
   (`credential` — ярлык доступа, не значение секрета).
3. Обновить строку таблицы и дату; при смене блокера — обновить `evidence`.
4. Не помечать источник `live` без успешного ответа провайдера за последние 24 часа.

## Ограничения

- Smoke проверяет только самый дешёвый read и не доказывает полноту данных.
- Callibri в smoke без connection-контекста всегда упирается в `user_email`/`site_id`;
  полноценная проверка — через `list_integrations` и `execute_action` с `connection_id`.
- `--timeout` ограничивает ожидание снаружи; HTTP-таймаут адаптера — 30 с (`DEFAULT_TIMEOUT`).
- Значения токенов в этот документ и в вывод smoke не попадают.

## Обновление 2026-12-09: Wordstat live

Прошлый `blocked` для `wordstat` снят: привязан платёжный аккаунт (грант
4 000 ₽ / 60 дней), роли сервисного аккаунта уже были. `folder_id` читается из
зашифрованного хранилища, `403` маппится в `provider_forbidden`.
Live-проверки: `getRegionsTree` — OK; `GetRegionsDistribution` («тротуарная
плитка») — 34 651 по региону 1; `GetDynamics` — 277 770 за 2025-01;
`wordstat.top_requests.get` (GetTop) — 18 332 показа по «тротуарная плитка»
(Москва), ассоциации `брусчатка` 28 515 и `тротуар` 27 133;
`wordstat.semantics.*` — `provider_unsupported` (асинхронной очереди в API нет).
Статус: `OBSERVED`, `live://yandex-api`, 2026-12-09. Решение — D073.
