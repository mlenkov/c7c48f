# Что реально доступно по трём Яндекс-источникам

**Дата снятия:** 2026-11-30. Это описание доступности и полей, а не реализация.
Статусы: `OBSERVED` (прочитано в источнике), `INFERRED` (вывод), `UNKNOWN` (не определено).
Ссылки на наблюдения — `EV-*` из `evidence.json`.

## 1. Яндекс Директ (`direct`) — аккаунтный

### Авторизация [OBSERVED, EV-08, EV-09]

- Официальный API v5 использует OAuth-токен Яндекса и заголовок `Bearer`.
- Atlas хранит OAuth-доступ на сервере; логин и токен **не передаются** в `action input`
  (EV-06). Наш MVP повторяет это: токен читается из защищённого хранилища.

### Доступные чтения [OBSERVED, EV-06]

Публичный каталог Atlas перечисляет фиксированные чтения:
`direct.clients.get`, `direct.campaigns.list`, `direct.adgroups.list`, `direct.ads.list`,
`direct.keywords.list`, `direct.budgets.get`, `direct.changes.check`,
`direct.reports.capabilities`, `direct.reports.submit`, `direct.reports.get`,
`direct.dictionaries.get`, `direct.geo_regions.get` и другие; изменений через MCP нет.
Пример входа из справки: `{"limit":50}`.

### Поля и параметры (из публичных источников, не официальной справки) [OBSERVED, EV-08]

- `campaigns.get`: `SelectionCriteria`, `FieldNames`, пагинация `limit`/`offset`.
  Пример полей: `Id`, `Name`, `State`, `Status`, `Strategy`, `StartDate` (EV-10 — локальный
  skill, сценарии аудита).
- Reports: `ReportType` (например `CAMPAIGN_PERFORMANCE_REPORT`), `DateRangeType`
  (`AUTO`, `LAST_7_DAYS`), `Format` (`TSV`), `IncludeVAT` (`YES`), фильтры
  `Field: CampaignId, Operator: IN, Values`, поля `Date`, `CampaignId`, `Clicks`, `Cost`.
- Асинхронный отчёт: offline-режим возвращает 201/202 и рекомендуемый интервал
  повтора; затем результат. Это совпадает с моделью `intent_id` + `status` из контракта.
- `budgets.get` — баланс/остатки аккаунта (EV-10).

### UNKNOWN по Direct

- Точный базовый URL и версия API (`v5` vs `v501`) — conflicting данные в источниках;
  зафиксировать при P2 по официальной документации.
- Какие именно поля отчёта дают конверсии/цели для расчёта цены лида — неизвестно;
  не выдумываем. В P2 берём только реально присутствующие в тестовом отчёте поля.
- Дневные лимиты API и точный набор `FieldNames` для каждой сущности — неизвестно.

## 2. Яндекс Метрика (`metrica`) — аккаунтный

### Доступные чтения [OBSERVED, EV-06]

`metrica.counters.list`, `counter.get`, `goals.list`, `filters.list`,
`traffic.summary`, `traffic.trend`, `sources.summary`, `landing_pages.list`,
`conversions.list`, `glossary.get`, `reports.get`, `reports.bytime`,
`reports.comparison`, `reports.drilldown`, `reports.pivot`,
`method.call`/`raw.get` — только по закрытому read-allowlist. Изменений нет.
Пример входа из справки: `{"counter_id":123,"date_from":"...","date_to":"..."}`.

### API [OBSERVED, EV-11]

- Management API и Reporting API v1; OAuth Bearer; счётчик (`counter_id`) и цели.
- Сторонние MCP-реализации подтверждают наличие counters/goals/reports и
  period comparisons, но их схемы не являются нашим контрактом.

### UNKNOWN по Метрике

- Точные имена `dimensions`/`metrics`, ограничения диапазона дат, размер страницы,
  число измерений — в публичной справке Atlas не приведены; карточка действия
  доступна только после входа (EV-12).
- Как именно Atlas сопоставляет цель Метрики с «лидом» — не описано; в P2 defining
  через конфиг контекста проекта, с явным `limitations`.

## 3. Яндекс Wordstat (`wordstat`) — безаккаунтный

### Доступные чтения [OBSERVED, EV-06]

`wordstat.regions.tree.get`, `wordstat.regions.resolve` — всегда;
`semantics.submit/get/rows.get/download_url` — только при включённом runtime.
`connection_id = null`, ключи провайдера в запрос не входят.

### Официальный источник данных [OBSERVED, EV-13, EV-14]

- Возможности API Вордстата доступны через Wordstat API сервиса Yandex Search API
  (Yandex Cloud). Требуются folder ID и API-ключ — хранятся только server-side (D008).
- Операция распределения по регионам: `wordstat-getregionsdistribution` — число запросов с
  фразой по регистрам/regions за последние 30 дней.
- Сторонний MCP подтверждает `getRegionsTree` и формат: `by_name` (название → IDs),
  `by_id` (`name`, `path`: ['Россия','Москва и Московская область','Зеленоград']).
  Примеры ID: 216 — Зеленоград, 20674 — Троицк.
- Классический UI/бета доступны через `browse`; для помесячных значений — внутренний
  `getGraph` как fallback. Капча/вход → handoff человеку, обход капчи запрещён (EV-15).

### UNKNOWN по Wordstat

- Точный endpoint, формат ответа и квоты официального Wordstat API — не сняты;
  в справке Atlas сказано «тарифная дневная квота» без чисел.
- Неясно, использует ли Atlas официальный Cloud API или внутренний источник —
  на наш MVP не влияет: контракт требует только regional actions.

## 4. Сопоставление трёх кейсов Atlas с полями

| Кейс | Источники | Поля (пока известные) | Статус |
| --- | --- | --- | --- |
| Недельный отчёт | Direct + Metrica | `Date`, `CampaignId`, `Clicks`, `Cost`; Metrica `date_from`, `date_to`, `counter_id` | INFERRED, проверить в P2 |
| Цену лида | Direct `Cost` + Metrica цели/конверсии | точное поле конверсий UNKNOWN | UNKNOWN → `open_questions` |
| Остатки бюджета | Direct | `budgets.get` | OBSERVED (наличие действия), схема UNKNOWN |

Ни одно число в этих кейсах не должно быть подставлено «для примера».

## 5. Первый поиск (что уже есть)

См. `docs/research/first-search.md`: готовые MCP для Direct/Metrika/Wordstat существуют,
но все они нарушают наш публичный контракт (много инструментов, прямой доступ к токену,
нет фасада из 4/tools и подтверждения). Используем их только как источник полей.

## 5. Яндекс Диск (`disk`) — OAuth

Источник: https://yandex.ru/dev/disk/ (WebDAV/REST, снято 2026-12-07).

- База REST: `https://cloud-api.yandex.net/v1/disk`; заголовок `Authorization: OAuth <token>`.
- OAuth-scopes: `cloud_api:disk.read`, `cloud_api:disk.write`, `cloud_api:disk.info`,
  `cloud_api:disk.app_folder`.
- `GET /resources?path=&limit=&offset=` — список и метаданные; `_embedded.items[]`,
  поля `name,path,type,size,modified,mime_type`.
- `GET /resources/download?path=` и `GET /resources/upload?path=&overwrite=` — короткоживущие
  pre-signed ссылки (capability); скачивание/загрузка идут по `href` без Authorization.
- `PUT /resources?path=` — создать каталог (201; 409 если существует).
- Доступ к Диску по WebDAV требует тарифа Яндекс 360; REST-API работает с OAuth-токеном.
- Документы и Таблицы передаются как файлы (`docx`/`xlsx` и др.), отдельного API к их
  содержимому нет.

## 6. Яндекс Аудитории (`audience`) — OAuth

Источник: https://yandex.ru/dev/audience/ru/ (снято 2026-12-07).

- База: `https://api-audience.yandex.ru`; заголовок `Authorization: OAuth <token>`.
- `GET /v1/management/segments?limit=&offset=&pixel=` → `{"segments": [...]}`;
  общий `total` не возвращается. Поля сегмента зависят от типа
  (`type,id,name,status,create_time,owner`, плюс type-specific).
- `GET /v1/management/accounts` → `{"accounts": [{user_login,perm,created_at}]}`.
- Есть также методы создания/изменения/удаления сегментов, грантов, пикселей и
  представителей; в MAIS MCP включено только чтение.
- Точные имена scope в документации не перечислены: права выбираются в OAuth-приложении;
  в коде используется `audience:read`.
