# Архитектура интеграций (plugin-менеджер) — дизайн

Дата: 2026-12-19  
Статус: draft (на согласовании)  
Область: `mais-mcp` (только домен Яндекса/текущие источники в коде; архитектура — под рост до 1000 интеграций)

## Контекст

Сейчас интеграция — не единый объект, а набор данных и реестров, размазанных по коду:

- паспорт/метаданные: `integrations/manifests/<code>.json` + `integrations/descriptor.py` (строгая валидация) + `integrations/registry.py` (discovery, `SOURCE_ORDER`);
- живой бэкенд/маршрутизация: `providers/registry.py` (`_BACKENDS`, `ACTION_METHOD`) + диспетчер в `mais_mcp/handlers.py`;
- биллинг: `billing/units.py` (`ACTION_UNITS`);
- OAuth-конфиг и тип флоу: `auth/oauth_apps.py` (`_WEB_REDIRECT_SOURCES`, env `MAIS_MCP_OAUTH_WEB_REDIRECT`) + таблица `oauth_apps`;
- карточки действий: `catalog/actions/*.json`;
- cross-проверки: `tests/test_integration_standard.py` (только в CI, не при загрузке).

Это работает на 7 источниках, но источник истины фрагментирован (баги/дрейф ловятся инспектором постфактум; тип подключения не виден в интеграции/админке). Цель — стандартизированный, масштабируемый контракт и менеджер, при котором интеграция изолирована и переносима.

## Терминология

| Слой | Термин | Примеры |
|---|---|---|
| Домен, продукт, UI, MCP-контракт, docs | **интеграция** | `list_integrations`, «Интеграции», `integration_id`, `integration-standard.md` |
| Технический механизм организации в коде | **плагин** | `PluginInfo`, `PluginManager`, `IntegrationPlugin`, discovery/init/freeze |

**Интеграция** — сущность (данные + поведение источника). **Плагин** — способ поставки интеграции в систему (пакет, реализующий контракт, который загружает менеджер). Класс именуется `IntegrationPlugin`.

## Цели / не-цели

### Цели
- Единый контракт интеграции (явный базовый класс + `PluginInfo`) и менеджер с фазами discover/validate/resolve/configure/init/register/freeze.
- Один источник истины после загрузки: ядро читает реестр `app.extensions["integrations"]`, а не шесть словарей.
- Изоляция и портируемость: папку интеграции можно скопировать на другой сайт с этим сервисом — она заработает (кроме данных/настроек конкретной установки и пользователей).
- Масштаб до 1000 first-party интеграций (разные сервисы, обмен данными) без O(N) на вызов и без обязательного импорта всех модулей при старте.
- Настройки интеграции хранимы и редактируемы администратором через UI, с аудитом и валидацией по схеме.

### Не-цели (сейчас)
- Внешние/сторонние авторы плагинов (теоретически возможно позже; discovery абстрагирован).
- Runtime hot-reload плагинов.
- Расширение публичного MCP-фасада (остаётся ровно 4 инструмента).
- Подключение клиентского «своего MCP-сервера» как готовая фича (архитектура не мешает — см. Provider-протокол).

## Инварианты (унаследованы, не ослабляются)

1. Ровно 4 инструмента фасада: `list_integrations`, `search_actions`, `get_action_knowledge`, `execute_action`.
2. `connection_id` — единственная публичная граница аккаунта; проверка владельца до обращения к провайдеру.
3. Секреты только локально/в SecretStore; не в `PluginInfo`, не в реестре, не в логах/MCP-ответах.
4. Fail-closed: сломанный плагин/манифест = ошибка загрузки с именем, не тихий пропуск.
5. Детерминизм: публичный порядок — контракт; порядок загрузки — производная зависимостей.
6. Реестр замораживается после инициализации (без мутаций на лету).
7. Изменения write — `prepare → confirm → execute` с `intent_id`+`summary_hash`; Full Access не заменяет согласия.
8. Evidence в каждом ответе.

## Подходы (рассмотренные)

### A. Свой тонкий менеджер (выбран)
Контракт + менеджер в ядре (`pydantic` для метаданных, `toposort` для зависимостей). Диспетчер O(1) по реестру. Покрывает discovery/валидацию/зависимости/конфиг/lifecycle/freeze — то, что нужно на 1000 интеграций.

**Плюсы:** data-first валидация (манифест без импорта кода), fail-closed по нашей семантике, lazy-импорт, нет лишней зависимости, ядро source-агностично.  
**Минусы:** lifecycle-хуки (N подписчиков на одну точку) придётся строить самим, если появятся.

### B. Полная переписка под Pluggy (отклонён сейчас)
Hook-spec + `PluginManager` pluggy. Даёт верификацию сигнатур и бухгалтерию регистрации. **Не даёт** discovery, зависимостей/топологии, конфиг-менеджмента, data-first валидации манифеста, O(1) lookup (fan-out до non-None) — это всё равно наш код. Для 1000 first-party in-repo интеграций добавляет индиректность без рычагов масштаба. **Вернуться к Pluggy обоснованно**, когда появятся реальные cross-cutting lifecycle-хуки (before/after провайдера, evidence, телеметрия).

### C. Оставить как есть + точечные реестры (отклонён)
Не решает фрагментацию, не даёт портируемость и операторские настройки, масштабирует ручной труд линейно.

## Контракт интеграции

### Папка интеграции (самодостаточная, переносимая)

```
integrations/plugins/<code>/
  __init__.py          # IntegrationPlugin + PluginInfo
  manifest.json        # паспорт/дефолты (data-first)
  config.py            # config_schema() (pydantic) — админ-настройки
  actions/             # карточки действий (JSON), source==code
  backend.py           # реализация Provider.read
  fixtures/            # fixture-данные (опционально)
  units.json           # стоимости тяжёлых действий (опционально)
  icon.svg             # иконка (опционально; fallback — буква)
  tests/               # тесты интеграции
  README.md            # (опционально) примечания
```

**Переносимое (в папке):** код, схемы, дефолты, карточки, фикстуры, тесты, иконка.  
**Непереносимое (на сайте):** `integration_settings`, SecretStore/секреты, `connections`/пользователи, аудит, env. Портирование = скопировать папку → рестарт → (при необходимости) настроить в админке.

### PluginInfo (pydantic, frozen)

```python
class PluginInfo(BaseModel, frozen=True):
    code: str                  # == manifest.code == имя папки
    version: str               # semver интеграции
    api_version: str           # версия контракта ядра (совместимость)
    dependencies: tuple[str, ...] = ()  # коды других интеграций
    requires: tuple[str, ...] = ()      # обязательные ключи конфига/env
    provides: tuple[str, ...] = ()      # capabilities, напр.:
                                        # "oauth", "web_redirect", "code_flow",
                                        # "verify_then_select", "accountless",
                                        # "write", "backend"
    manifest: str              # относительный путь к manifest.json
```

Без секретов. `api_version` несовместим с ядром → fail-closed при загрузке.

### IntegrationPlugin (ABC)

```python
class IntegrationPlugin(ABC):
    info: PluginInfo

    def config_schema(self) -> type[BaseModel]:
        """Схема админ-настроек (дефолты = слой 1)."""

    def backend(self) -> Provider | None:
        """Живой бэкенд или None (accountless/fixture-only)."""

    def units(self) -> dict[str, int]:
        """Переопределения стоимости действий (тяжёлые)."""

    def oauth(self) -> OAuthSpec | None:
        """OAuth-специфика источника (scopes/flow capability) или None."""

    def initialize(self, config: BaseModel) -> None:
        """Однократная инициализация с валидным конфигом."""
```

### Provider-протокол (шов расширяемости)

```python
class Provider(Protocol):
    def read(self, action_id: str, args: dict, *, context: ConnectionContext) -> dict: ...
```

Ядро вызывает только протокол. Это позволяет интеграции быть:
- локальным HTTP-клиентом сервиса (текущий случай);
- (будущее, не в приоритете) адаптером к уже готовому внешнему MCP-серверу — без изменения ядра.

### Манифест (источник истины по данным)

`manifest.json` остаётся data-first (валидируется без импорта кода). Ядро сверяет манифест ↔ `PluginInfo` (code, version, provides/флаги). Текущий `IntegrationDescriptor` становится валидатором манифеста внутри контракта (эволюция, не дубликат).

Поля, добавляемые к текущему скелету: `version` (обязательное). Поля `oauth_flow`/capabilities выражаются через `provides` + конфиг (см. Настройки).

## Решения по builder-check (зафиксировано)

### 1) Action cards: где живут и кто источник истины
- **После миграции** карточки живут в `integrations/plugins/<code>/actions/*.json` (одна карточка = один файл, `filename == action_id`, `source == code`) и **удаляются из глобального `catalog/actions/`** (P3). Глобальный `catalog/actions/` — только временный источник в P1b (совместимость).
- **Authoritative runtime-источник** — агрегированный индекс по `actions/` всех установленных интеграций, собираемый менеджером/loader'ом. Глобальная уникальность `action_id` и соответствие `source==code` — fail-closed при validate.
- `search_actions` / `get_action_knowledge` читают только агрегированный индекс. Маршрутизация live-действия (`supports_live_action`/method resolution) выводится из индекса + плагина, а не из ручного глобального словаря.
- Миграция: P1b — агрегатор умеет читать оба места (предпочтение папке плагина), поведение byte-compatible; P2 — пилот переносит свои cards; P3 — все перенесены, глобальный каталог удалён, правило AGENTS обновляется.

### 2) Форма frozen-реестра и инициализация
- `IntegrationRegistry` (frozen) предоставляет: `ordered_codes()` (публичный порядок), `get(code)`, `available()`, `accountless_codes()`, `oauth_sources()`, `requires_connection(code)`, `backend_for(code)`, `supports_live_action(action_id)`, `units_for(action_id, mode)`, доступ к агрегированному каталогу действий.
- Singleton: `integrations.runtime.get_registry()` — ленивый, один на процесс, build через `PluginManager.load()`. Flask `create_app()` инициализирует/кладёт в `app.extensions["integrations"]`; MCP-процесс инициализирует на старте/первом обращении. Идемпотентно.
- Текущие модульные константы (`handlers.INTEGRATIONS/ACCOUNTLESS_SOURCES/READ_DISPATCH_SOURCES`, `billing.units.*`, `auth.oauth_apps.*`, `providers.registry.ACTION_METHOD`) в P1b заменяются на compat-shims, читающие registry (lazy), чтобы не было второго источника истины и import-order deadlock. Вычислений из файлов на import вне менеджера — нет.

### 3) Публичный порядок vs топосорт
- **Публичный порядок** (`list_integrations`, кабинет) = явный контрактный порядок (сегодня `SOURCE_ORDER`), валидируемый против обнаруженного набора — **остаётся авторитетным**.
- **Топосорт по dependencies** — только порядок init/зависимостей. Детерминизм: tie-break по публичному порядку. При отсутствии зависимостей порядки совпадают. Топосорт никогда не меняет публичный порядок.

### 4) Вынос source-специфики из ядра (механизм)
Тонкий менеджер, без hook-системы: расширяем `IntegrationPlugin`/manifest небольшими явными данными/методами с дефолтами.
- **Cost/units:** `default_units` в манифесте + `units.json`/`plugin.units()` для тяжёлых; `WORDSTAT_EXPECTED_COST_RUB` уходит в данные плагина wordstat (cost-model/units), ядро читает generic.
- **xmlriver/выбор backend:** внутри плагина `wordstat` (capability/config выбирает реализацию); ядро не ветвится по имени источника.
- **Accountless:** из manifest (`requires_connection=false`/kind) — уже generic; закрепляем.
- **Rate/concurrency лимиты (Direct reports):** декларативные limits в manifest/config плагина, generic limiter в ядре по ключу интеграции.
- Правило P1b: каждый найденный `if source == ...` в ядре либо удаляется, либо заменяется чтением capability/данных плагина; фиксируется инспектором.

### 5) `oauth_flow` (web_redirect / code_flow) — настройка
- Дефолт — в `config_schema()`/manifest интеграции (`direct`=code_flow, `metrica/disk/audience`=web_redirect).
- Оператор меняет в `integration_settings` (админка). Env `MAIS_MCP_OAUTH_WEB_REDIRECT` поддерживается как **deprecated override (высший приоритет)** для обратной совместимости; новый per-integration env при необходимости — позже.
- Runtime берёт effective value (манифест < БД < env). Решение должно быть совместимо с capability плагина (`provides` содержит flow) и реальной конфигурацией app; несогласованность — явное предупреждение в админке / понятная ошибка при OAuth, не тихое поведение.
- `YANDEX_<SOURCE>_SCOPES` остаётся отдельным scope-override.

## Менеджер (PluginManager)

Фазы, строго по порядку:

1. **discover** — найти интеграции через `DiscoverySource` (провайдер). По умолчанию `RepoConventionDiscovery` (`integrations/plugins/<code>/`); опционально внешний корень `MAIS_MCP_PLUGINS_DIR` (выключен по умолчанию). Никакого сканирования произвольных путей.
2. **validate** — прочитать/провалидировать `manifest.json` (data-only); сверить с `PluginInfo`; проверить `api_version`, обязательные файлы, отсутствие секретов в метаданных.
3. **resolve** — топологическая сортировка по `dependencies` (детерминированная); цикл/отсутствующая зависимость = fail-closed.
4. **configure** — собрать effective config по приоритету (см. Настройки); валидировать `config_schema()`. Структурная ошибка схемы = fail-closed; отсутствующие операционные credentials = статус `degraded` (не роняет сервис).
5. **init** — `plugin.initialize(config)` в topo-порядке.
6. **register** — собрать единый реестр (`LoadedPlugin`: info, manifest, backend, units, oauth, config, status).
7. **freeze** — реестр read-only; публикуется в `app.extensions["integrations"]` (Flask-адаптер) и в process-singleton для MCP-процесса.

Масштаб 1000: фазы 1–3 data-first (без импорта кода интеграций); импорт модуля — на шаге 5 (lazy-возможность сохраняется на будущее; для 1000 in-repo допустим и eager при старте, но контракт не требует).

## Настройки интеграции (хранение и UI)

### Слои и приоритет

| Слой | Что | Кто правит | Пример |
|---|---|---|---|
| 1. Манифест / дефолт `config_schema()` (git) | дефолты | разработчик (PR) | `default_scopes`, дефолт `oauth_flow=code_flow` |
| 2. `integration_settings` (SQLite) | операторские значения | админ (UI) | `oauth_flow=web_redirect`, `enabled` |
| 3. SecretStore (шифртекст) | секреты | админ (UI, write-only) | `client_secret` (ref `integration:<code>:client_secret`) |
| 4. env `/etc/mais/mcp.env` | деплой/bootstrap | ops | `MAIS_MCP_WRITE_ENABLED`, `MAIS_MCP_LIVE_SOURCES`, `YANDEX_*` |

Приоритет не-секретных: **манифест < БД < env**. Секреты: БД (SecretStore) авторитетна; env — bootstrap, если в БД пусто; `enabled=0` в БД блокирует env-fallback (fail-closed, как сейчас).

Таблица:

```sql
integration_settings(
  plugin_code TEXT NOT NULL,
  key         TEXT NOT NULL,
  value       TEXT NOT NULL,   -- JSON
  updated_at  TEXT NOT NULL,
  updated_by  TEXT NOT NULL,
  PRIMARY KEY (plugin_code, key)
)
```

Per-key (а не JSON-blob) — точечный аудит и патч без перезаписи всего конфига.

### Admin UI

`/admin/plugins` (URL технический) — заголовки доменные: «Установленные интеграции».
- Список: code, название, version, capabilities, статус (`загружена` / `требует настройки` / `ошибка конфигурации`), источник значения (дефолт/БД/env).
- Карточка: форма из `config_schema()` (pydantic → поля; secret = write-only, «оставьте пустым чтобы не менять»). Валидация на сервере до записи. Аудит на каждое изменение. «Сбросить к дефолту».
- Effective-config: итог + слой-победитель; read-only пометка «переопределено env».

`/admin/oauth-apps` сохраняет функциональность на период миграции (P4) и затем делегирует/объединяется с карточкой интеграции.

### Кэш (два процесса)

`mais-mcp-http` и Flask читают одну SQLite. Runtime-настройки (напр. `oauth_flow`) — read-through кэш с TTL ~30 с в ядре (без push-инвалидации, без перезапуска). Init-настройки — один раз при старте.

## Изоляция и проверка (CI)

- Плагин импортирует только ядро-API (`integrations.plugin`, протокол `Provider`, общие утилиты evidence/errors) и собственный пакет. Запрет импортов других плагинов без `dependencies`.
- Запрет абсолютных путей/`/srv/...` в коде плагина.
- Инспектор стандарта эволюционирует: проверяет контракт папки (manifest↔PluginInfo, required files, actions source==code, units, config_schema валидна, изоляция импортов).
- `PluginInfo`/manifest без секретных полей.

## Миграция (инкрементально, 1 brief = 1 PR)

- **P1a — ядро:** `integrations/plugin.py` (PluginInfo pydantic, ABC/Protocol, Manager, freeze, discovery interface) + тесты на фейковых плагинах. Red-on-parent guard.
- **P1b — адаптеры + вычистка ядра:** текущие реестры оборачиваются в `LoadedPlugin`; фасад/кабинет/биллинг/oauth читают единый реестр. Аудит и перенос source-специфики из ядра (напр. `WORDSTAT_EXPECTED_COST_RUB`, ветки xmlriver) за capability/плагин. Поведение байт-в-байт.
- **P2 — пилот (эталон переносимости):** `max` как самодостаточная папка `integrations/plugins/max/` (manual, без OAuth). Инспектор изоляции. Проверка «скопировать папку в чистый temp-каталог → discover+validate проходят».
- **P3 — перенос остальных 6:** direct/metrica/wordstat/callibri/disk/audience в папки; удаление `_BACKENDS/ACTION_METHOD/ACTION_UNITS`-дублей и общего fixture; `xmlriver` — последним (отдельный аудит). Стандарт/инспектор переписаны на контракт плагина.
- **P4 — админка и настройки:** `integration_settings` + миграция из `oauth_apps`; `/admin/plugins` (список+карточка+effective-config); `oauth_flow` настраиваемый (закрывает «тип подключения не в интеграции»); `MAIS_MCP_OAUTH_WEB_REDIRECT` deprecated с обратной совместимостью; `MAIS_MCP_PLUGINS_DIR` в runbook/.env.example.

## Риски

- **Объём P3** (реструктуризация 7 источников + вычистка ядра) — смягчается пилотом P2.
- **Внешний каталог = исполняемый код** — выключен по умолчанию, runbook фиксирует «только доверенные папки».
- **Двухпроцессный кэш** — TTL, не инвалидация; приемлемо для настроек.
- **Wordstat/xmlriver** — наибольшая связанность с ядром; отдельным последним шагом.

## Открытые пункты (к P1/P4)

- Точная граница `api_version` (семантика совместимости) — зафиксировать в P1a.
- Решение по `oauth_apps`: мигрировать в `integration_settings` или оставить как делегируемую поверхность — по размеру риска в P4.
- Именование `search_actions` (контракт фасада использует «actions») оставить как есть; внутри плагина — `actions/`.

## Решение

Принять подход A (свой тонкий менеджер, pydantic, data-first манифест, папка-плагин, O(1) реестр, fail-closed). Pluggy — отложить до реальных lifecycle-хуков. Реализовывать инкрементально P1a→P4.
