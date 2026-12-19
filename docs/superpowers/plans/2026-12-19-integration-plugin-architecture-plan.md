# Integration Plugin Architecture Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ввести единый контракт интеграций (plugin-менеджер) и переносимую папку интеграции, сохранив публичный MCP/кабинет-контракт и поведение byte-compatible на этапе миграции.

**Architecture:** Data-first манифест остаётся источником истины; поверх него тонкий менеджер (`PluginInfo` pydantic + `IntegrationPlugin` + `PluginManager`) строит frozen `IntegrationRegistry` (singleton) с O(1) lookup. Ядро/фасад/кабинет/биллинг читают только реестр. Интеграция поставляется самодостаточной папкой `integrations/plugins/<code>/` (код+манифест+actions+config+units+tests); настройки установки — отдельно (`integration_settings`/SecretStore/env).

**Tech Stack:** Python 3.11, pydantic (в стеке), pytest/unittest (в проекте — `python -m unittest`), SQLite (`storage/db.py`), Flask webapp, существующий `IntegrationDescriptor`/валидатор.

**Spec:** `docs/superpowers/specs/2026-12-19-integration-plugin-architecture-design.md`

## Global Constraints

- Публичный фасад MCP — ровно 4 инструмента (`list_integrations`, `search_actions`, `get_action_knowledge`, `execute_action`); плагин не добавляет инструменты.
- `connection_id` — единственная граница аккаунта; проверка владельца до обращения к провайдеру; токен только через `ConnectionContext`.
- Секреты не попадают в `PluginInfo`/реестр/логи/MCP-ответы; секреты только SecretStore/шифртекст.
- Fail-closed: битый манифест/плагин/несовпадение контракта = ошибка загрузки с именем, не тихий пропуск.
- Реестр frozen после инициализации; без runtime-мутаций.
- Публичный порядок интеграций — контракт (`SOURCE_ORDER`/явный порядок), не меняется топосортом.
- `MAIS_MCP_WRITE_ENABLED` по умолчанию `false` (не менять).
- 1 brief = 1 ветка `feat/...` или `fix/...` = 1 PR; conventional commits; CI green (test/gitleaks/pip-audit); negative test red-on-parent; DECISIONS.md append; evidence pack в PR.
- Терминология: домен/продукт = «интеграция», техмеханизм = «плагин». Имена доменных таблиц/лейблов — `integration_*`.

## Review Focus

- Сломанный/неполный плагин в папке (битый manifest, отсутствует action, code mismatch) — загрузка падает с именем плагина/файла, а не молча пропускает источник (fail-closed).
- Source-специфичный хардкод в ядре после миграции (`if source == ...` для бизнес-поведения) — должен читаться из capability/данных плагина; иначе новая интеграция снова потребует правки ядра.
- Два процесса (Flask + MCP) видят один и тот же effective config; изменение `integration_settings` вступает в силу без перезапуска (TTL-кэш), но init-поля — только на старте (ожидаемо, задокументировано).
- Перенос action cards не ломает глобальную уникальность `action_id` и правило `source == code` (дубликат/чужой source = fail-closed).
- Портируемость: папка интеграции не содержит секретов/абсолютных путей/импортов чужих плагинов; «скопировать папку» не тянет настройки установки.

---

## PR / Wave Map (каждый = отдельная ветка и PR)

- **P1a** `feat/P1a-integration-plugin-core` — ядро контракта + менеджер + frozen registry (без переключения потребителей).
- **P1b** `feat/P1b-integration-registry-adapters` — адаптеры/compat-shims, потребители на registry, аудит source-специфики в ядре.
- **P2** `feat/P2-integration-plugin-pilot-max` — пилот `max` как самодостаточная папка + инспектор изоляции/переносимости.
- **P3** `feat/P3-integration-plugins-migrate-all` — перенос оставшихся 6, удаление старых словарей/глобального каталога, xmlriver последним.
- **P4** `feat/P4-integration-settings-admin-ui` — `integration_settings` + админка + oauth_flow + `MAIS_MCP_PLUGINS_DIR`.

Каждый PR: rebase on `origin/main`, тесты red-on-parent для нового guard, DECISIONS append, evidence pack.

---

### Task 1 (P1a): Контракт — PluginInfo + IntegrationPlugin + валидация manifest

**Files:**
- Create: `app/integrations/plugin.py`
- Create: `app/integrations/runtime.py`
- Test: `app/tests/test_plugin_contract.py`

**Interfaces:**
- Produces: `PluginInfo(BaseModel, frozen=True)` поля `code, version, api_version, dependencies=(), requires=(), provides=(), manifest`; `IntegrationPlugin` ABC (`info`, `config_schema() -> type[BaseModel]`, `backend()`, `units() -> dict[str,int]`, `oauth()`, `initialize(config)`); `Provider` Protocol (`read(self, action_id, args, *, context) -> dict`); `validate_manifest(manifest_dict, *, source_path) -> IntegrationDescriptor` (переиспользует существующий `IntegrationDescriptor.from_dict`); `validate_plugin_info(info, manifest) -> None` (code/version согласованы).
- Consumes: `integrations.descriptor.IntegrationDescriptor`.

- [ ] **Step 1: Write failing tests** (`app/tests/test_plugin_contract.py`)
  - `test_plugin_info_rejects_empty_code_and_bad_version`
  - `test_validate_plugin_info_code_mismatch_fails` (manifest.code != info.code -> ValueError с именем)
  - `test_manifest_validation_is_fail_closed_on_unknown_field` (использует `IntegrationDescriptor.from_dict` на мусоре)
  - `test_plugin_info_has_no_secret_fields` (schema/fields не содержат secret/token/password)

- [ ] **Step 2: Run to verify RED**
  Run: `cd app && PYTHONPATH=. python3 -m unittest tests.test_plugin_contract -v`
  Expected: FAIL (module `integrations.plugin` missing).

- [ ] **Step 3: Implement minimal contract**
  `integrations/plugin.py`: pydantic `PluginInfo` (frozen, extra=forbid), `Provider` Protocol, `IntegrationPlugin` ABC с дефолтами (`units()->{}`, `oauth()->None`, `backend()->None`), `validate_plugin_info(info, manifest)` сверяет `code` (+ version при наличии в manifest). Реэкспорт/использование `IntegrationDescriptor` для manifest-валидации (data-first).

- [ ] **Step 4: Run tests GREEN**
  Run: `cd app && PYTHONPATH=. python3 -m unittest tests.test_plugin_contract -v`
  Expected: PASS.

- [ ] **Step 5: Commit**
  `git add app/integrations/plugin.py app/integrations/runtime.py app/tests/test_plugin_contract.py && git commit -m "feat(integrations): add plugin contract and manifest validation"`

### Task 2 (P1a): PluginManager — discover/validate/resolve/register/freeze

**Files:**
- Modify: `app/integrations/plugin.py` (или `app/integrations/manager.py`)
- Test: `app/tests/test_plugin_manager.py`

**Interfaces:**
- Produces: `DiscoverySource` Protocol (`discover() -> list[PluginLocation]`); `RepoConventionDiscovery(root)` (сканирует `integrations/plugins/*/` с `manifest.json`); `PluginManager.load(discovery) -> IntegrationRegistry`; `IntegrationRegistry` (frozen, `ordered_codes()`, `get(code)`, `available()`, `accountless_codes()`, `manifest(code)`, `status(code)`); topo-sort по `dependencies` с детерминированным tie-break по публичному порядку; fail-closed на цикл/отсутствующую dep/битый manifest/несовпадение code.
- Consumes: Task 1 contract.

- [ ] **Step 1: Write failing tests** (`app/tests/test_plugin_manager.py`) на фейковых папках в tmp:
  - `test_loads_valid_plugins_and_freezes_registry`
  - `test_cycle_or_missing_dependency_fails_closed`
  - `test_manifest_code_mismatch_fails_closed_with_path`
  - `test_public_order_preserved_topo_only_for_init` (public order explicit, deps reorder init only)
  - `test_no_secrets_in_loaded_metadata`

- [ ] **Step 2: Run RED** `cd app && PYTHONPATH=. python3 -m unittest tests.test_plugin_manager -v`

- [ ] **Step 3: Implement manager**
  Manager: discover -> read+validate manifest (data-only) -> build PluginInfo -> topo sort (graphlib.TopologicalSorter + tie-break) -> register `LoadedPlugin(info, manifest, status, ...)` -> freeze (`types.MappingProxyType` / frozen dataclass). Без импорта backend-кода интеграций на этом этапе.

- [ ] **Step 4: Run GREEN**

- [ ] **Step 5: Commit**
  `git commit -m "feat(integrations): add plugin manager with topo-sort and frozen registry"`

### Task 3 (P1a): runtime singleton + compat surface (не переключая потребителей)

**Files:**
- Modify: `app/integrations/runtime.py`
- Test: `app/tests/test_plugin_runtime.py`

**Interfaces:**
- Produces: `get_registry() -> IntegrationRegistry` (ленивый singleton, thread-safe, idempotent); `reset_registry()` (только tests); `init_registry(discovery=None)` для явной инициализации (Flask/MCP старт).

- [ ] **Step 1: Write failing tests** (singleton/idempotent/reset; init from temp discovery).
- [ ] **Step 2: Run RED**
- [ ] **Step 3: Implement runtime**
- [ ] **Step 4: Run GREEN**
- [ ] **Step 5: Commit**
  `git commit -m "feat(integrations): add lazy runtime registry singleton"`

### Task 4 (P1b): адаптеры текущих реестров → единый registry (byte-compatible)

**Files:**
- Modify: `app/integrations/registry.py`, `app/providers/registry.py`, `app/billing/units.py`, `app/auth/oauth_apps.py`, `app/mais_mcp/handlers.py`
- Test: `app/tests/test_integration_standard.py` (обновить guard), `app/tests/test_plugin_registry_compat.py`

**Interfaces:**
- Produces: compat-shims, читающие `get_registry()` (`INTEGRATIONS`, `ACCOUNTLESS_SOURCES`, `READ_DISPATCH_SOURCES`/action support, `SOURCES/_WEB_REDIRECT_SOURCES` поведение, `DEFAULT_UNITS/ACTION_UNITS` lookup, `ACTION_METHOD/supports_live_action/backend_for`).
- Consumes: P1a registry + существующие manifest’ы/коды.

- [ ] **Step 1: Write failing guard tests**
  - registry-backed: `handlers.INTEGRATIONS` совпадает с `registry.ordered_codes()`; units_for возвращает то же для известных действий; `backend_for`/`supports_live_action` эквивалентны.
  - negative (red-on-parent): потребитель не содержит ручного списка источников там, где должен читать реестр (точечный guard).

- [ ] **Step 2: Run RED (на parent) / GREEN target**
- [ ] **Step 3: Implement compat adapters**
  Заменить вычисления на import на lazy чтение registry; сохранить имена/поведение. Не перемещать action cards и не удалять старые файлы.
- [ ] **Step 4: Run full relevant tests GREEN**
  `cd app && PYTHONPATH=. python3 -m unittest tests.test_integration_standard tests.test_integration_registry tests.test_p5_facade tests.test_contract_parity tests.test_plugin_contract tests.test_plugin_manager tests.test_plugin_runtime`
- [ ] **Step 5: Commit**
  `git commit -m "refactor(integrations): route consumers through integration registry"`

### Task 5 (P1b): аудит и вынос source-специфики из ядра

**Files:**
- Modify: `app/mais_mcp/handlers.py`, `app/billing/*` (при необходимости), `app/integrations/*`
- Test: `app/tests/test_integration_standard.py` (inspector guard)

**Interfaces:**
- Produces: `WORDSTAT_EXPECTED_COST_RUB`/wordstat-ветки → данные плагина/capability; xmlriver выбор — capability плагина wordstat; generic limiter hook point по integration key (без `if source == "direct"` в ядре). Инспектор: запрет source-name ветвлений вне `integrations/plugins/` (allowlist на период миграции).

- [ ] **Step 1: Write failing inspector test** (обнаруживает source-specific branch/константу в ядре).
- [ ] **Step 2: Run RED on parent**
- [ ] **Step 3: Refactor to capabilities/data** (минимально, без поведения-изменений)
- [ ] **Step 4: Run GREEN** (handlers/billing/wordstat/direct tests)
- [ ] **Step 5: Commit**
  `git commit -m "refactor(core): move source-specific behavior behind integration capabilities"`

### Task 6 (P2): пилот `max` как самодостаточная папка

**Files:**
- Create: `app/integrations/plugins/max/__init__.py`, `manifest.json`, `config.py`, `backend.py`, `units.json`, `actions/*.json`, `tests/*`
- Modify: loader/aggregator (читать actions из папки плагина), registry discovery
- Test: `app/tests/test_plugin_portability.py`

**Interfaces:**
- Produces: эталонная переносимая папка интеграции `max`; loader агрегирует actions из plugin dir.

- [ ] **Step 1: Write failing portability/structure tests**
  - discover+validate `max` из temp-копии папки (без env/DB secrets) проходит.
  - action cards max найдены из plugin `actions/`, `source==max`.
- [ ] **Step 2: Run RED**
- [ ] **Step 3: Move max into plugin folder** (копия данных из существующих manifest/cards/units/backend wiring; удалить дубли из глобальных мест для max).
- [ ] **Step 4: Run GREEN** (max tests + contract tests)
- [ ] **Step 5: Commit**
  `git commit -m "feat(integrations): migrate max to self-contained plugin folder"`

### Task 7 (P2): инспектор изоляции/портируемости

**Files:**
- Modify: `app/tests/test_integration_standard.py`
- Create/Modify: `app/tests/test_plugin_isolation.py`

**Checks (tests):**
- импорты внутри `integrations/plugins/<code>/` только из core API + собственного пакета + stdlib/разрешённых deps;
- нет абсолютных путей `/srv/`, нет чтения секретов/DB путей напрямую;
- нет импортов других плагинов без `dependencies`;
- папка содержит обязательные файлы; manifest↔PluginInfo согласованы.

- [ ] **Step 1: Write failing isolation tests** (red-on-parent по новому правилу)
- [ ] **Step 2: Run RED**
- [ ] **Step 3: Implement inspector rules / small fixes**
- [ ] **Step 4: Run GREEN**
- [ ] **Step 5: Commit**
  `git commit -m "test(integrations): enforce plugin isolation and portability"`

### Task 8 (P3): перенос оставшихся интеграций + удаление старых словарей

**Files:**
- Create: `app/integrations/plugins/{direct,metrica,wordstat,callibri,disk,audience}/...`
- Delete/Reduce: глобальные `_BACKENDS/ACTION_METHOD/ACTION_UNITS` дубли, `catalog/actions/*` (после переноса), source-specific ветки.
- Modify: `AGENTS.md`, `docs/integration-standard.md`

**Order:** disk/audience (простые) → metrica/direct → callibri (verify flow) → wordstat/xmlriver последним (аудит). Один PR, но внутри — последовательные коммиты/таски по интеграции; каждый коммит зелёный.

- [ ] **Step 1: failing guard** — «нет действий в глобальном каталоге для перенесённых интеграций / нет ручных backend-словарей».
- [ ] **Step 2: migrate disk,audience** + tests green.
- [ ] **Step 3: migrate metrica,direct** + tests green.
- [ ] **Step 4: migrate callibri** + tests green.
- [ ] **Step 5: migrate wordstat+xmlriver** (capability) + tests green.
- [ ] **Step 6: remove legacy globals; update docs/AGENTS/standard**.
- [ ] **Step 7: full suite + CI**.

### Task 9 (P4): настройки интеграций — хранилище + admin UI

**Files:**
- Create: `app/integrations/settings.py` (read/write effective config, layers, TTL cache)
- Modify: `app/storage/migrations.py` (таблица `integration_settings`)
- Modify: `app/webapp/views/admin.py`, templates `admin/plugins*.html` (или расширение существующих), `app/auth/oauth_apps.py` (делегирование)
- Test: `app/tests/test_integration_settings.py`, `app/tests/test_admin_plugins_page.py`

**Interfaces:**
- Produces: `get_setting(code,key) / set_setting(...) / effective_config(code, schema)` с приоритетом manifest < DB < env; TTL cache (~30s) read-through; audit on write; `/admin/plugins` список + карточка + effective-config view; `oauth_flow` настраиваемый; `MAIS_MCP_OAUTH_WEB_REDIRECT` deprecated-compat.

- [ ] **Step 1: failing tests** (effective config priority, secret not stored in integration_settings, oauth_flow switches runtime decision, admin page renders form from schema).
- [ ] **Step 2: migration + settings service**.
- [ ] **Step 3: admin UI (schema-driven)**.
- [ ] **Step 4: wire oauth_flow + deprecate env flag (compat kept)**.
- [ ] **Step 5: tests green + DECISIONS + runbook/.env.example update**.

---

## Notes for Execution

- Выполнять строго по PR-волнам (P1a → P1b → P2 → P3 → P4), не смешивать.
- Перед каждой PR: red-on-parent для нового guard, затем green на head.
- `MAIS_MCP_WRITE_ENABLED` не трогать.
- После P2 проверить портируемость фактически: копия `plugins/max/` в temp root + discover/validate.
- Wordstat/xmlriver — последний в P3; не упрощать за счёт source-веток в ядре.
- Обновить `docs/integration-standard.md` и `AGENTS.md` в том PR, где меняется контракт (P3/P4).
