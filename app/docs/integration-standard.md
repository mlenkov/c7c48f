# Стандарт интеграций mais-mcp

Источник истины для добавления и правки источника. Читать до работы с
`integrations/plugins/` (plugin folders), `providers/registry.py` и (для legacy) `catalog/actions/`/`integrations/manifests/`.
Стандартные поля не дублируются по источникам; меняется только то, что
документ разрешает менять.

## Инварианты

Не нарушаются никогда, ни одним источником.

1. **Ровно 4 инструмента фасада:** `list_integrations`, `search_actions`,
   `get_action_knowledge`, `execute_action`. Новый источник не добавляет
   инструментов и не меняет их схем.
2. **`connection_id` — единственная публичная граница аккаунта.** Выдаётся
   только `list_integrations`; перед любым обращением к провайдеру
   проверяется владелец. Числовые ID и значения из чужих примеров не
   принимаются.
3. **Evidence в каждом ответе:** `source`, `retrieved_at`, `authority`,
   `confidence`, `limitations`, `locator`; статусы `OBSERVED`, `INFERRED`,
   `HYPOTHESIS`, `UNKNOWN`. Выдумывать значения запрещено — неизвестное идёт
   в `open_questions`.
4. **Секреты только локально:** `.env`, `.secrets/`. В git — `.env.example`.
   Поле манифеста с `secret: true` обязано быть `type: password`.
5. **Изменения только `prepare` → сверка плана → `execute`** с тем же
   `intent_id` и `summary_hash`; Full Access не заменяет согласия.
6. **Fixture — только по явному флагу.** Режим источника задаёт
   `MAIS_MCP_PROVIDER_BACKEND` и `MAIS_MCP_LIVE_SOURCES`; молчаливый fallback
   live → fixture запрещён. Live-источник отдаёт живой ответ или
   предсказуемую ошибку (`provider_forbidden`, `provider_unavailable`,
   `provider_error`), но не тестовые данные.
7. **Схема БД меняется только последовательной миграцией** в
   `storage/migrations.py`; один файл — один владелец за волну.
8. **Приоритеты P0–P4** (`docs/PRIORITIES.md`): корректность, безопасность и
   evidence выше производительности и плагинности.

## Скелет манифеста

Один источник — один self-contained plugin folder
`integrations/plugins/` (`<code>/`), разбираемый `IntegrationDescriptor`
(`integrations/descriptor.py`) из `manifest.json`. Лишний или
пропущенный ключ — ошибка загрузки, а не тихое изменение поведения.

Структура plugin folder (канон):
- `manifest.json` — манифест (канонический источник метаданных).
- `plugin.py` — `IntegrationPlugin` с `PluginInfo(code, version, api_version="1")`,
  `config_schema()`, `backend()`, `units()`.
- `backend.py` — канонический backend-код (живой адаптер).
- `actions/*.json` — карточки действий (source = code).
- `units.json` — non-default units для действий интеграции.
- `__init__.py` — экспорт `PLUGIN`/класса.

Legacy-совместимость: `integrations/manifests/` может содержать
дублирующий manifest (compat); `catalog/actions/` — только для
не-мигрированных источников. Модули в `providers/` — compat shim, реэкспортирующий
canonical backend из plugin folder.

| Поле | Смысл | Обязательность |
|---|---|---|
| `code` | Идентификатор источника, совпадает с именем файла | да |
| `title` | Заголовок в фасаде MCP | да |
| `label` | Подпись в кабинете | да |
| `summary` | Описание источника в фасаде | да |
| `cabinet_summary` | Текст карточки в кабинете | да |
| `category` | Категория кабинета | да |
| `letter` | Буква-аватар карточки | да |
| `cols` | Ширина карточки в сетке | да |
| `requires_connection` | Нужно ли подключение | да |
| `oauth` | Есть ли OAuth-поток | да |
| `auth` | Поля подключения и способ доступа | да |
| `default_scopes` | Права OAuth по умолчанию | да (может быть `[]`) |
| `default_units` | Стоимость read-действия по умолчанию | да |
| `available` | Источник виден в фасаде и кабинете | да |
| `verification` | Необязательный шаг после подключения | нет |

`title` и `label`, `summary` и `cabinet_summary` — разные поверхности,
хранятся явно и не выводятся друг из друга.

Действующие источники как эталоны поверхностей: `direct` — кампании и отчёты,
`metrica` — счётчики, цели и отчёты, `wordstat` — семантика без аккаунта,
`callibri` — звонки и лиды, `disk` — файлы и документы, `audience` — сегменты,
`max` — сообщения и чаты, `vk_ads` — read-only кампании/статистика/справочники.
Действующий временный дубль: `direct2` (тот же Direct backend/actions, отдельный OAuth-app).
Запланированные (stub, `available: false`, без действий): `appmetrica`, `mediametrica`,
`webmaster`, `tovary`, `eda`, `market`, `spravochnik`.

## Точки вариативности

Меняются по источнику; каждая точка имеет эталон среди существующих
источников.

| Что варьируется | Допустимые значения | Кто использует | Эталон |
|---|---|---|---|
| `auth.kind` | `oauth`, `manual`, `oauth_or_manual`, `accountless` | форма кабинета, хранение | `direct` — `oauth_or_manual`; `callibri` и `max` — `manual`; `wordstat` — `accountless`; `disk` и `audience` — `oauth` |
| `auth.connect_flow` | `form`, `verify_then_select` | кабинет | `callibri` — `verify_then_select`; остальные — `form` |
| `auth.fields[]` | ключи `key`, `label`, `type`, `required`, `role`, `secret`, `secret_copy`, `store_as`, `max_length`, `inputmode` | генерация формы и сохранение | `direct` — identity `login`; `callibri` — identity `user_email`; `max` — identity `chat_id` |
| `auth.fields[].role` | `identity`, `metadata`, `secret` | `account_ref`, шифрование | секрет — всегда `secret` |
| `auth.fields[].type` | `text`, `password`, `email` | HTML-форма | секрет — всегда `password` |
| `verification` | объект `action`, `select` | шаг после подключения | `callibri` — `callibri.sites.list`, `site_id` |
| `oauth` + `default_scopes` | OAuth-источник — непустые scopes; не-OAuth — `[]` | authorize URL | `direct` — `direct:api` |
| `available` | `true` требует хотя бы одного действия в `catalog/actions/` | фасад, кабинет | источник без действий остаётся `false` |
| `default_units` | целое ≥ 0 | квоты | 1 для обычного чтения; тяжёлые/non-default действия — в `units.json` plugin folder |

OAuth web-flow (code-flow) — отдельная вариативность подключения, не поле
манифеста: источник добавляется в `auth/oauth_apps.py::_WEB_REDIRECT_SOURCES`
и использует redirect `/oauth/yandex/web/callback` (override —
`MAIS_MCP_OAUTH_WEB_REDIRECT`). Direct по умолчанию идёт через code-flow
(D070); остальные OAuth-источники — token-flow.

Правила, которые проверяет `IntegrationDescriptor`, а не ревьюер:
`secret` ⇒ `password` и роль `secret`; `role: secret` без `secret: true`
запрещена; `store_as` — только у `secret` и `secret_copy`; `identity`
обязан указывать на объявленное поле.

Потребление (manifest = source of truth, код не дублирует значения):
- `verification` (`action`, `select`) читается backend-ом шага проверки
  (`webapp/views/api.py`), а не хардкодится строками; источник с
  `verify_then_select` обязан объявить `verification`.
- metadata-поле манифеста (не `identity`, не secret) попадает в
  `account_meta` только если его ключ входит в
  `storage/cabinet.py::ACCOUNT_META_FIELD_KEYS` и является реальной колонкой
  `account_meta`; иначе это ошибка стандарта, а не молчаливое игнорирование.

## Чеклист добавления источника

1. `integrations/plugins/` (`<code>/`) — self-contained plugin folder (по коду источника): `manifest.json`
   (по скелету выше), `plugin.py` (`IntegrationPlugin`), `backend.py`
   (canonical), `actions/*.json`, `units.json`, `__init__.py`.
2. `integrations/registry.py` — добавить `code` в `SOURCE_ORDER` (публичный
   порядок — часть контракта фасада).
3. `providers/registry.py` — `_BACKENDS` запись для source (compat;
   backend_for/import path). `ACTION_METHOD` генерируется из каталога.
4. Соответствующий модуль в `providers/` — compat shim, реэкспортирующий canonical backend из
   `integrations.plugins.<code>.backend` (не ломать существующие импорты).
5. `.env.example` — `MAIS_MCP_LIVE_SOURCES`, только когда live реально готов;
   до этого источник остаётся fixture.
6. OAuth-источник — `auth/oauth_apps.py`: приложение, scopes, а при
   необходимости `login:info` для логина в `Client-Login`.
7. `storage/cabinet.py` — только если источник требует особого хранения;
   обычная форма строится из `auth.fields`.
8. Тесты: `tests/test_integration_registry.py` при изменении формы и
   `tests/test_integration_standard.py` (cross-файловые связи) всегда.

Для не-мигрированных legacy-источников допустим старый путь
(`integrations/manifests/` + `catalog/actions/` + `billing/units.py`), но
новые интеграции добавляются только как plugin folder.

## Антипаттерны

- **Фикстурный `account_ref` уходит в провайдер.** У Direct `account_ref`
  становится заголовком `Client-Login`; плейсхолдер из тестовых данных даёт
  ошибку 8800 «Объект не найден». См. `docs/DECISIONS.md`, D072.
- **Вторая формула выбора live/fixture.** Режим источника считается только в
  `mais_mcp/handlers.py::_backend_mode`; собственная копия условия в новом коде
  расходится с фактическим чтением и с полем `backend` в `list_integrations`.
- **Вторая таблица live-диспетча.** Live-вызов идёт через
  `providers.registry.backend_for(source)` + `Provider.read(...)`; отдельный
  allowlist/ветка в `mais_mcp/handlers.py` расходится с `_BACKENDS` и ломает
  новые backended-источники. Инвариант: каждый source из `_BACKENDS` (кроме
  `wordstat` со специальной xmlriver-веткой) должен проходить общий live-dispatch.
- **Fixture как «правдоподобный» ответ.** Тестовые кампании и метрики
  выглядят как настоящие; без `authority: local-fixture` и явного флага
  потребитель отчёта примет их за данные кабинета.
- **Парсинг TSV по первой строке.** Direct Reports v5 начинает ответ со строки
  с названием отчёта; шапка — первая строка с табуляцией.
- **OAuth-источник без `login:info`, если нужен логин.** Без права логина
  нечем заполнить `Client-Login`, и агентский аккаунт читается неверно.

## Ссылки

- `docs/contract.md` — публичный контракт MCP.
- `docs/PRIORITIES.md` — приоритеты и гейты P0–P4.
- `docs/DECISIONS.md` — ADR D064–D072.
- `docs/runbook.md` — эксплуатация и инциденты.
- `openspec/changes/integration-standard/design.md` — дизайн
  этого стандарта.
