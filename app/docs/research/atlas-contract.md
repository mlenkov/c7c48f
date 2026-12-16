# Reverse-инженерия контракта atlas-mcp.ru

**Дата снятия:** 2026-11-30. **Метод:** чтение публичной документации + прямые
запросы к публичным endpoint'ам. Все наблюдения зафиксированы в `evidence.json`
(идентификаторы `EV-*` ниже).

## 1. OBSERVED — что реально опубликовано

### 1.1 Транспорт и авторизация (EV-01, EV-02)

- `POST https://atlas-mcp.ru/mcp`, JSON-RPC 2.0; заголовок `Authorization: Bearer <API_TOKEN>`.
- Без токена: HTTP 401, `{"error":{"code":"unauthenticated","message":"Invalid or expired access token"}}`,
  `WWW-Authenticate: Bearer resource_metadata="http://atlas-mcp.ru/.well-known/oauth-protected-resource"`.
  Дополнительно в ответе: `x-correlation-id`, `x-request-id`, `x-trace-id` (формат UUID).
- `GET /api/public/sources` открыт без авторизации, возвращает `{"sources":[{"code":...,"label":...}]}`.

### 1.2 Публичный фасад (EV-01)

Ровно четыре инструмента; веб-справка прямо говорит, что не добавляет новых:
`list_integrations`, `search_actions`, `get_action_knowledge`, `execute_action`.

### 1.3 Порядок вызовов (EV-01)

`list_integrations` **или** `search_actions` → `get_action_knowledge(action_id)`
→ `execute_action`. Пропуск знания запрещён: именно карточка знания содержит
входные поля, ограничения, примеры и правила подтверждения.

### 1.4 `connection_id` (EV-01)

Публичная граница аккаунта; выдаётся только `list_integrations` в поле `connections`.
Для аккаунтного источника обязателен; для безаккаунтного (Wordstat) передаётся `null`.
Старый числовой идентификатор и значения из чужих примеров не действуют.
Сервер проверяет владельца до обращения к провайдеру.

### 1.5 Режимы `execute_action` (EV-01)

| Режим | Поля | Назначение |
| --- | --- | --- |
| `read` | `input`, `idempotency_key` | чтение без изменений |
| `prepare` | `input`, `idempotency_key` | план без записи |
| `execute` | `intent_id`, `confirmation` | выполнить подготовленный план один раз |
| `status` | `intent_id` | состояние подготовки/выполнения/датасета |
| `reconcile` | `intent_id` | уточнить неизвестный исход только чтением |

Лишние поля отвергаются: карточка чтения не принимает `confirmation`, выполнение
не принимает `input`. Неизвестный режим/инструмент — предсказуемая ошибка.

### 1.6 Подтверждение изменений (EV-01, EV-03)

Согласие пользователя в чате до любого `prepare` → `prepare` → сверка плана →
`execute` с тем же `intent_id` и
`confirmation={"mode":"agent_chat_confirmed","confirmed":true,"summary_hash":"<хеш плана>"}`
→ `status`. Подтверждение действует только на точный план: другой `intent_id` или
хеш отклоняются. Full Access и исходная просьба не заменяют отдельного согласия.
Исключение `telegram_bot` в наш MVP не входит (см. расхождения).

### 1.7 Долгие операции (EV-01, EV-03)

Возвращается идентификатор наблюдения вместо готовых данных; агент опрашивает
`status` до терминального состояния и только затем забирает артефакт по ссылке.
Пустой успешный результат запрещён.

### 1.8 Контекст (EV-04)

Цели/KPI, кампании/продукты/регионы/сегменты, правила качества заявок/сделок,
ограничения «что нельзя менять без согласования», часовой пояс, периоды,
атрибуция, исключения. Токены, пароли, OAuth-токены, API-ключи, сессионные данные
браузера и webhook-ссылки с секретами в контекст не пишутся.

### 1.9 Источники и действия (EV-05, EV-06)

Публичный API источников вернул **33** кода, включая `direct`, `metrica`, `wordstat`.
Опубликованные списки действий (пол ARE fields карточек — см. «не удалось определить»):

- `direct.*`: `clients.get`, `campaigns.list`, `adgroups.list`, `ads.list`,
  `keywords.list`, `budgets.get`, `reports.capabilities`, `reports.submit`,
  `reports.get`, `glossary.get` и др. Только фиксированные чтения + read-job;
  изменений кампаний и credential-полей нет.
- `metrica.*`: `counters.list`, `goals.list`, `reports.get`, `reports.bytime`,
  `reports.comparison`, `reports.drilldown`, `reports.pivot`, `glossary.get` и др.
  Все операции чтения; `method.call`/`raw.get` — по закрытому read-allowlist.
- `wordstat.*`: `regions.tree.get`, `regions.resolve` доступны всегда;
  `semantics.submit/get/rows.get/download_url` — условны (нужен включённый runtime
  и PostgreSQL). `connection_id = null`.

Примеры input из документации:
`{"action_id":"direct.campaigns.list","connection_id":"<...>","mode":"read","input":{}}`,
для direct — `{"limit":50}`, для metrica — `{"counter_id":123,"date_from":"...","date_to":"..."}`,
для wordstat — `{"connection_id":null,"input":{}}`.

### 1.10 Безопасность (EV-03, EV-07)

«Показывайте точный план перед любым изменением»; «не повторяйте запись после
таймаута или неизвестного исхода: сначала status, затем reconcile»; «не подтверждайте
план, который пользователь не видел». Токен MCP не публикуется в чате/README/issue;
SELECT own аккаунты; запрашивать ответ без секретов и персональных данных.

## 2. INFERRED — обоснованные выводы (не факты)

- **IN-01.** Фасад спроектирован как «тонкий шлюз намерений»: действия живут в
  каталоге, а не в MCP-инструментах. Иначе 31 источник дал бы сотни инструментов.
  Обоснование: прямое утверждение справки + списки действий в `/docs/sources`.
- **IN-02.** `summary_hash` должен считать детерминированный канонический вид плана;
  иначе «привязка к точному плану» невозможна. **Алгоритм неизвестен** — см. ниже.
- **IN-03.** `connection_id` должен быть непрозрачным случайным токеном, а не
  sequential ID: иначе «подмена числовым ID» тривиальна. Формат не опубликован.

## 3. Расхождения и несоответствия

| ID | Что | Статус |
| --- | --- | --- |
| D-01 | `/docs/sources` говорит «31 источник», `/api/public/sources` возвращает 33 кода | OBSERVED, расхождение зафиксировано; на MVP не влияет |
| D-02 | В промпте §0 ссылка на «§9» как DoD, но DoD — §8, а §9 — «первое действие» | Ошибка нумерации промпта; контракт не меняем |
| D-03 | Atlas разрешает telegram_bot expedited flow без вопроса «Разрешаете?» | Источник вне скоупа — в MVP исключение НЕ реализуем |
| D-04 | Cloud-клиенты (ChatGPT) подключаются к Atlas без токена через OAuth в браузере | Наш контракт требует Bearer; OAuth-ветку в MVP не делаем |
| D-05 | У Direct Atlas нет changing-действий вообще; у нас `prepare/execute` описаны, но закрыты `write_disabled` | Не противоречие: режимы есть в валидаторе, запись выключена |
| D-06 | `/catalog/<action_id>` отдаёт карточку только авторизованным (`{"detail":"Invalid or expired session"}`) | Точные поля карточек недоступны — заполнение в P2 по официальным API и тестовым данным |
| D-07 | Wordstat `semantics.*` в Atlas условны; regional actions всегда | В MVP планируем только regional; semantics не добавляем |

## 4. Не удалось определить (обязательный раздел гейта P0)

| Неизвестное | Почему | Где понадобится |
| --- | --- | --- |
| Точные JSON Schema `tools/list` для 4 инструментов (required/optional, additionalProperties) | `/mcp` требует токен, у нас его нет | P1 — валидаторы |
| Формат `structuredContent` / `outputSchema` каждого инструмента | то же | P1 |
| Значения аннотаций `readOnlyHint` / `destructiveHint` у каждого инструмента | то же | P1/P4 |
| Полный каталог кодов ошибок | в документации названы только `unauthenticated`, `invalid_input`, `forbidden`, `provider_error`, `reauth_required`; остальные не перечислены | P1/P3 |
| Алгоритм `summary_hash` и канонизация плана | не опубликован | P3 |
| Семантика `idempotency_key` (TTL, область действия, формат) | не опубликована | P1/P3 |
| Терминальные состояния `status` и формат ссылки на артефакт | не опубликованы | P3 |
| Точные входные поля каждого `direct.*` / `metrica.*` действия | `/catalog/...` за логином; в `/docs/sources` местами даны только примеры | P2 |
| Числовые лимиты/квоты Wordstat и Direct Reports | в справке сказано «тарифная дневная квота» без чисел | P2 |
| Механизм выдачи собственного API-токена и формат `connection_id` | внутреннее устройство Atlas не публикуется | P1/P4 |
| Точный набор полей `evidence` в ответе Atlas | в публичной справке не описан; наше требование — из промпта §6 | P2 |

Всё перечисленное — `UNKNOWN` в `evidence.json` и `open_questions` в `metrics.yaml`.
Выдуманные значения в P0/P1 не допускаются; для P1 берём консервативные локальные
решения и фиксируем их в `docs/DECISIONS.md`.

## 5. Гейт P0

- [x] контракт скопирован в `docs/contract.md` с источником и датой
- [x] Снятый контракт + расхождения — этот файл
- [x] Раздел «не удалось определить» заполнен
- [x] `evidence.json` со всеми источниками создан
- [x] Проверка целостности файлов (команда + вывод): 12/12 файлов, JSON и YAML парсятся, 14/14 пунктов контракта дословно

## 6. Живая схема, снятая через Inspector (2026-11-30, EV-17…EV-19)

С реальным MCP-токеном удалось снять точные `tools/list --strict` и карточки:

| Инструмент | Входные поля | Отличия от нашей первой реализации |
| --- | --- | --- |
| `list_integrations` | `limit`, `cursor`, `include_context`, `connection_offset` | выход `integrations[]` (не `sources`), `connection_id` — UUID v4 |
| `search_actions` | `query`, `integration_id`, `tags`, `limit`, `cursor` | выход `actions[]` с `version/kind/risk/access_mode`, `next_cursor` |
| `get_action_knowledge` | `action_id` (3..128) | карточка с 20+ полями, включая `input_schema`, `usage_rules`, `confirmation_rules` |
| `execute_action` | `action_id`, `mode`, `connection_id` (UUID v4), `correlation_id`, `input`, `idempotency_key`/`intent_id` (UUID), `confirmation` (const + 64 hex) | добавлен `correlation_id`; `destructiveHint=true`, `idempotentHint=true` |

Важное из описания `execute_action`: «For reports use mode=read and an input object,
not mode=execute»; `summary_hash` — **не хеш входных данных**, а хеш компактного
плана по контракту `atlas-json-sha256/v1`; перед `prepare` нужно отдельное явное
согласие в обычном чате.

`list_integrations` с токеном вернул только `atlas` и `wordstat`; `direct.*` и
`metrica.*` в `search_actions` не видны без подключённых сервисов — их точные
входные схемы остаются UNKNOWN (UQ-04). Карточка `wordstat.regions.tree.get`
снята: `input_schema = {refresh?: boolean}`, ошибки `invalid_input`/`provider_error`.

Наш фасад приведён к этой живой схеме: UUID-идентификаторы, `correlation_id`,
аннотации, поля пагинации и формат карточки знания.

## 7. Реальные доступы и внешние блокеры (2026-11-30, EV-20…EV-22)

- Зарегистрировано OAuth-приложение Яндекса `mais-mcp-local` с правами
  `direct:api` и `metrika:read`; tokен выдан на 1 год и хранится зашифрованно.
- **Direct API v5:** ответ `errorCode 58 «Незавершенная регистрация»` — для
  приложения нужна заявка на доступ в интерфейсе Директа и подтверждение Яндексом.
  Это внешний блокер; обход запрещён.
- **Метрика:** `GET /management/v1/counters` → HTTP 200, `{"rows":0,"counters":[]}`.
  API работает, но в аккаунте нет счётчиков — сценарии «цена лида» нечем проверять.
  Корректный хост `api-metrika.yandex.net`, заголовок `Authorization: OAuth <token>`.
- **Wordstat:** официальный API — Yandex Search API в Cloud; нужны folder ID и
  API-ключ, которых пока нет.
- Atlas не смог подключить Директ («Direct provider is unavailable») и Метрику
  («Подключение metrica не завершено») — это сторона Atlas, не наш код.

Вывод: продукт **code-complete** (живые адаптеры + переключатель backend +
защищённое хранение секретов), но для работы с реальными данными нужны три внешних
условия. Пока они не выполнены, честно используем `fixture` backend.

## 8. Попытка закрыть блокеры (2026-11-30, EV-23/24)

- Direct: через интерфейс Директа создан аккаунт `analytics-mais`, включён
  Директ Про, создан черновик кампании, принято соглашение API, подана заявка
  «полный доступ» на ClientID `0b6f…` со спецификацией. Статус заявки — «новая»;
  API отвечает error 58 до одобрения Яндексом (до 7 дней).
- Wordstat: в Yandex Cloud созданы облако, каталог `b1gosopt307kt9moc6ib`,
  сервисный аккаунт `mais-mcp-wordstat` (роли `search-api.viewer`,
  `search-api.executor`, `search-api.webSearch.user` на облаке и каталоге),
  API-ключ со scope `yc.search-api.execute`. Ключ и folder ID зашифрованы в
  `.secrets/`. `getRegionsTree` всё ещё возвращает 403: Cloud требует
  привязанного платёжного аккаунта; привязка карты — действие пользователя.
