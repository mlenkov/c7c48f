# SCOPE — mais-mcp

Статус по факту. Обновляется только когда этап реально закрыт проверкой.
Источник истины по публичному контракту — `docs/contract.md`.

## Включено в MVP

| Источник | Код | Учётность | `connection_id` | Действия | Статус на 2026-12-05 |
| --- | --- | --- | --- | --- | --- |
| Яндекс Директ | `direct` | аккаунтный | обязателен | 39 read + 1 simulated write; live-транспорт v5 и core-чтения | `live-код готов / blocked` — заявка API не одобрена (error 58), в worktree нет ключа шифрования |
| Яндекс Метрика | `metrica` | аккаунтный | обязателен | счётчики/цели/отчёты | `live-код готов / blocked`, фикстуры = `demo`; демо-счётчик 44147844 требует OAuth-ключ |
| Яндекс Wordstat | `wordstat` | безаккаунтный | `null` | 13 действий: regions tree/resolve/distribution, dynamics, glossary, capabilities, session context, 4× semantics, 2× XmlRiver | `live-код готов / blocked` — Cloud без платёжного аккаунта (403); XmlRiver — отдельный backend |
| Callibri | `callibri` | аккаунтный | обязателен | `callibri.sites.list`, `callibri.calls.list`, `callibri.leads.list` | `live-код готов / blocked` — в worktree нет `user_token`/`site_id` |

Все четыре источника в live-режиме на 2026-12-05 имеют состояние `blocked`
(нет credential в worktree и/или внешний блокер). Это зафиксированный факт, а не
оценка готовности кода: live-адаптеры и маршрутизация через реестр реализованы,
но живой ответ провайдера в этом окружении не получен. Fixture-ответы помечены
`authority: local-fixture`; demo-данные не выдаются за данные провайдера.

## OAuth-приложения (2026-12-07)

Статус: **реестр и код готовы, живое согласие не выполнялось**. Приложения
источников хранятся в таблице `oauth_apps` (секрет — только Fernet-шифртекст,
ключ локальный), редактируются в `/admin/oauth-apps`, читаются в порядке
«строка реестра → env → legacy». Один callback на все приложения:
`{MAIS_MCP_PUBLIC_BASE}/oauth/yandex-provider/callback`. Токены принадлежат
конкретному владельцу и connection; `oauth_client_id` нужен для refresh после
смены приложения. Решения — D063.

| Приложение | Тип | OAuth в интеграциях | Статус на 2026-12-07 |
| --- | --- | --- | --- |
| `yandex-direct` | Web | да (`direct`) | `код готов / live blocked` — нужна отдельная заявка на доступ Web-ClientID к Direct API; до одобрения возможен error 58 |
| `yandex-metrika` | Web | да (`metrica`) | `код готов / live blocked` — в worktree нет ключа шифрования и credential; согласие не выполнялось |
| `yandex-disk` | Web | да (`disk`, P5) | `код готов / live blocked` — приложение в реестре, источник в фасаде и каталоге; токена в окружении нет |
| `yandex-audience` | Web | да (`audience`, P5) | `код готов / live blocked` — приложение в реестре, источник в фасаде и каталоге; токена в окружении нет |
| `yandex-direct-api` | API | нет | owner-приложение для токенов Direct API; для пользовательского OAuth не используется |

MAX (`max`) — не OAuth-приложение: подключение ручное, токен бота + `chat_id`
по умолчанию (D066).

- `login:info` включён в пользовательские приложения, чтобы сверить Яндекс-логин
  согласия с владельцем сессии. Чужой аккаунт → `403`, неизвестный логин → `502`;
  connection не создаётся и не перезаписывается.
- `enabled=0` в реестре блокирует источник жёстко, без env/legacy fallback.
- Админ видит `/admin/users/<owner>` (интеграции, тариф, usage) без токенов и без
  входа от имени пользователя.
- Live OAuth не проверен: в этом worktree нет `MAIS_MCP_TOKEN_ENCRYPTION_KEY` и
  credential, поэтому `blocked` — честный статус. Секреты приложений в
  документацию и git не попадают.
- Проверки 2026-12-07: `tests.test_oauth_apps`, `tests.test_oauth_provider`,
  `tests.test_oauth_isolation`, `tests.test_admin_oauth_apps`,
  `tests.test_login_oauth`, `tests.test_admin_users` — зелёные; полный прогон —
  `Ran 870 tests ... OK`.

## Биллинг и тарифы (2026-12-07)

Статус: **код реализован, по умолчанию выключен** (`MAIS_MCP_BILLING_ENABLED=false`).
Страницы `/pricing`, `/billing` и `/admin/billing` доступны, но enforcement
тарифных лимитов и уведомления включаются только явным флагом. Провайдер
платежей — **blocked**: в worktree нет merchant-доступа Альфа-Банка, а чеки,
возвраты и 54-ФЗ не подтверждены банком.

| План | Цена | День | Неделя | Месяц (30 дней) |
| --- | --- | --- | --- | --- |
| Free | 0 ₽ | 20 units | — | — |
| Старт | 690 ₽ | 100 | 400 | 1 200 |
| Про | 1 290 ₽ | 300 | 1 200 | 4 000 |
| Агентство | 2 990 ₽ | 1 000 | 4 000 | 15 000 |

- Интеграции безлимитны на всех тарифах (`unlimited_integrations`): лимит
  считается по действиям, а не по числу подключений.
- Discovery (`list_integrations`, `search_actions`, `get_action_knowledge`)
  units не тратит. Read — 1 unit, тяжёлые чтения (отчёты, Wordstat semantics,
  Callibri) — 2–5, `prepare`/`execute` — 5, `status`/`reconcile` — 0.
- Окна: день и неделя в MSK (неделя с понедельника 00:00), месяц — 30 дней от
  начала оплаченного периода. У Free только дневное окно.
- Метрика — `usage_events` (units, action, source, outcome); токены, входные
  данные и тела ответов туда не пишутся. `audit_events` остаются отдельными и
  не дублируются.
- Превышение лимита — `quota_exceeded` с `window`, `limit`, `used`, `reset_at`
  (и `plan`/`upgrade_url` для тарифного гейта). Отказ по возможностям тарифа —
  `plan_required`.
- Extra Usage (`MAIS_MCP_EXTRA_USAGE_ENABLED`) в этой волне выключен всегда:
  `extra_usage=true` отклоняется как `invalid_input`, докупки units нет.
- Платежи: Альфа-Банк Интернет-эквайринг, `POST /billing/callback/alfabank`,
  идемпотентная активация, повторная сверка статуса через API. Live-провайдер
  не проверен — статус `blocked`, не `operational`.
- Миграция: существующие пользователи получают Free лениво при первом
  обращении (`current_subscription`). Backfill из `audit_events` в деньги или
  units не делается; история `/billing` начинается с даты включения биллинга.

Проверки 2026-12-07: `Ran 739 tests ... OK`; `scripts/build_css.py --check` →
`static/theme.css собран из слоёв`; `scripts/lint_css.sh` → exit 0. Локально:
`/pricing` → 200 (4 тарифа), `/billing` → 302 гость / 200 владелец,
`/admin/billing` → 403 не-админ / 200 админ. Публичный preview на
2026-12-07 отдаёт старую сборку: `GET /pricing`, `/billing`, `/admin/billing`
→ `404`, `/healthz` → `200`. Production не менялся; выкатка — отдельный шаг.

## Отложено

| Источник / группа | Причина | Условие включения |
| --- | --- | --- |
| `webmaster` | не входит в MVP | отдельный ADR после P4 |
| `yandex_audiences` | то же | отдельный ADR после P4 |
| `appmetrica` | то же | отдельный ADR после P4 |
| `yandex_market` | то же | отдельный ADR после P4 |
| Остальные источники (amoCRM / Битрикс24 / Ozon / WB / Google / Telegram и др.) | запрещено добавлять до признания MVP полностью рабочим по §8 | отдельный этап P5, каждый со своим ADR и прогоном |

## Live-статус на 2026-12-05

Проверка: `.venv/bin/python scripts/live_smoke.py --source direct --source metrica --source wordstat --source callibri --json`
(код возврата `0`, секреты в вывод не попадают).

| Источник | Live-адаптер | Smoke 2026-12-05 | Credential в worktree | Внешний блокер | Fallback |
| --- | --- | --- | --- | --- | --- |
| `direct` | `providers/yandex/direct.py` (API v5, JSON body) | `blocked` | нет (`.secrets` без ключа шифрования) | заявка Direct API не одобрена, error 58; sandbox не резолвится | fixture, `local-fixture` |
| `metrica` | `providers/yandex/metrica.py` | `blocked` | нет | 0 счётчиков в аккаунте `analytics.mais`; демо-счётчик 44147844 доступен только с OAuth | fixture / demo-счётчик |
| `wordstat` | `providers/yandex/wordstat.py` + XmlRiver | `blocked` | нет (`YANDEX_FOLDER_ID` не задан) | Cloud без платёжного аккаунта: `getRegionsTree` → 403 PermissionDenied | fixture; XmlRiver — отдельный backend |
| `callibri` | `providers/callibri/live.py` | `blocked` | нет (`user_token`, `site_id`) | нужен токен и `site_id` проекта | fixture, `content_trust: untrusted` |

Причина локального `blocked`: в этом worktree нет `.secrets/encryption.key` /
`MAIS_MCP_TOKEN_ENCRYPTION_KEY` и `YANDEX_FOLDER_ID`. Это ограничение окружения,
а не доказательство отсутствия доступов в production; внешние блокеры из таблицы
действуют независимо от него. Подробный журнал — `docs/live-readiness.md`.

## Границы режима

| Режим | В MVP | Комментарий |
| --- | --- | --- |
| `read` | да | чтение, `input` + `idempotency_key` |
| `prepare` | контракт + валидатор | план без записи, P3 |
| `execute` | контракт + валидатор | до отдельного решения возвращает `write_disabled` |
| `status` | контракт + валидатор | опрос долгой операции, P3 |
| `reconcile` | контракт + валидатор | уточнение неизвестного исхода только чтением, P3 |

## Источники, которые НЕ добавляются даже как заглушки

`webmaster`, `appmetrica`, `yandex_market` и все не-Яндекс.
В каталоге и коде их быть не должно — ни manifest, ни knowledge card, ни placeholder.
`yandex_audiences` был в этом списке до P5; владелец открыл источник как `audience`
(D065), поэтому исключение снято именно для него.

## Факты live-волны на 2026-12-05

- Полный набор тестов: `Ran 385 tests ... OK` (`.venv/bin/python -m unittest discover -s tests`).
- `scripts/build_css.py --check` → `static/theme.css собран из слоёв`; `scripts/lint_css.sh` → exit 0.
- Live-smoke: 4 × `blocked`, причины выше; успешных live-ответов нет.
- Публичный контур: `GET /healthz` → `200`, `POST /mcp` без Bearer → `401`
  (`https://ocs-vps.tailde2bf2.ts.net`).
- Каталог: 59 действий (40 Direct, 3 Метрика, 13 Wordstat, 3 Callibri).
- `/reports` и `/status` показывают live/blocked по каждому источнику, не подменяя
  фикстуру успехом.

## Факты, зафиксированные на 2026-11-30

- Atlas заявляет «31 источник» в тексте `/docs/sources`, но публичный API
  `GET /api/public/sources` вернул **33** кода. Расхождение зафиксировано в
  `docs/research/atlas-contract.md`; на наш скоуп не влияет.
- atlas-mcp.ru публикует только фиксированные чтения и один read-job;
  изменения кампаний через MCP недоступны. Это совпадает с нашим `write_disabled`.
- Wordstat в Atlas: дерево регионов и resolve доступны без подключения;
  semantics-действия условны и требуют включённого runtime.

## P5: Диск, Аудитории и MAX (2026-12-07)

| Источник | Приложение / доступ | Статус | Действия |
|---|---|---|---|
| `disk` | `yandex-disk` (OAuth) | код готов, live `blocked` (нет токена в окружении) | list, metadata, read_text, download_url, upload_url, mkdir, upload_text |
| `audience` | `yandex-audience` (OAuth) | код готов, live `blocked` (нет токена в окружении) | segments.list, accounts.list (только чтение) |
| `max` | ручной токен бота + `chat_id` | код готов, live `blocked` (нет токена; сертификат Минцифры не проверялся) | me.get, chats.get, chats.members, messages.list; messages.send/edit/delete через `prepare`/`execute` |

`list_integrations` теперь отдаёт 7 источников: `direct`, `metrica`, `wordstat`,
`callibri`, `disk`, `audience`, `max`. Каталог: 75 действий. Fixture-данных для
Диска, Аудиторий и MAX нет: в fixture-режиме возвращается типизированная ошибка,
а не выдуманный ответ.
Полный набор на 2026-12-07: `Ran 1083 tests ... OK`.

## Устойчивость SQLite (2026-12-08)

Статус: **волны 1–2 и C3 закрыты; решение — остаться на SQLite**. Решения —
D067 (волна 1), D068 (волна 2), D069 (C3); отчёт с числами —
`reports/c3-capacity-2026-12-08.md`.

| Задача | Что сделано |
| --- | --- |
| A0 | Реестр миграций `schema_migrations`; baseline v2 без повторного DDL; миграция в `BEGIN IMMEDIATE`, ошибка откатывает версию (D067) |
| A1 | Миграция 3: частичные индексы подписок и `audit_events`, sargable-окна MSK (D068) |
| A2 | Retention: TTL по восьми группам, `dry_run`, удаление секретов после коммита, ежедневный systemd-таймер `deploy/mais-mcp-retention.*` |
| A3 | Консолидация API-токенов, удаление мёртвой таблицы сессий |
| A4 | Списки без тел `context_md` |
| B1–B4 | Throttle `last_used_at`, `Writer.submit_many`, `IntervalJob`, атомарный `IntentStore.prepare` (D067) |
| B5–B6 | `/admin/users` без N+1, TTL-кэш публичного обзора (D068) |
| C1 | Один барьер телеметрии для usage и audit (D068) |
| C2 | Переиспользование limit-контекста, rollup legacy-квот |
| C3 | Замер ёмкости и решение по Postgres / `wait=False` (D069) |

Числа C3 (300 потоков, `--think-ms 1000`, 8 секунд, fixture-провайдер,
`scripts/load_test.py`): **278 RPS**, read p50/p95/p99 = **20 / 389 / 442 мс**,
prepare p95 = **365 мс**, `busy-retry = 0`, ошибок 0. Синхронная телеметрия
(`MAIS_MCP_TELEMETRY_ASYNC=0`): 277 RPS, read p95 419 мс, prepare p95 307 мс —
разница в пределах разброса. Baseline до волн: 273 RPS, read p95 559 мс,
prepare p95 419 мс.

Решение D069: Postgres не вводится, `wait=False` не включается. Ни один триггер
из `docs/PRIORITIES.md` не сработал (`busy = 0`, очередь телеметрии пуста, один
процесс справляется), хвост p95 не связан с блокировками SQLite или барьером
телеметрии. SLO p95 < 300 мс для read не достигнут (389 мс); это ограничение
планировщика/пула потоков, а не storage. Пересматривать — при появлении хотя бы
одного триггера и повторном замере тем же стендом.

**A5 (FOREIGN KEY) — отложено, см. ADR калибровки.** Включение внешних ключей
требует проверки существующих данных и калибровки; в волнах A1–C3 не выполнялось.

## Live-статус на 2026-12-09: Wordstat включён

`wordstat` переведён в live через Yandex Search API v2 (D073): к облаку привязан
платёжный аккаунт, сервисный аккаунт `mais-mcp-wordstat` имеет роль
`search-api.webSearch.user`, `YANDEX_FOLDER_ID=b1gosopt307kt9moc6ib` задан в
`.env` (и дублируется в зашифрованном `.secrets/yandex-cloud-key.enc`).
Проверено live: `GetRegionsTree`, `GetRegionsDistribution` («тротуарная плитка» —
34 651 показ по региону 1), `GetDynamics` (277 770 за январь 2025),
`GetTop` через `wordstat.top_requests.get` («тротуарная плитка», Москва —
18 332 показа, топ `плитка тротуарная`, ассоциации `брусчатка`/`тротуар`); MCP
`list_integrations` отдаёт `backend: live`, evidence `live://yandex-api`.
`wordstat.semantics.*` в live отвечает `provider_unsupported`: официальный API не
предоставляет асинхронную очередь семантики. Цена и квоты — D073.
