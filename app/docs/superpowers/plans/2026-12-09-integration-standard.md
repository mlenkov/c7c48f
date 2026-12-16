# Стандарт интеграций: документ, указатель и инспектор

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Зафиксировать требования к интеграциям в `docs/integration-standard.md`, поставить указатель в `AGENTS.md` и закрыть machine-checkable отклонения инспектором `tests/test_integration_standard.py`.

**Architecture:** Документ — источник истины (инварианты, точки вариативности, чеклист, антипаттерны). `AGENTS.md` гарантирует, что агент попадёт на документ. Тест-инспектор проверяет только cross-файловые связи (манифест ↔ `providers/registry` ↔ `catalog/actions` ↔ `billing/units`), не дублируя `tests/test_integration_registry.py`.

**Tech Stack:** Python 3.11 stdlib, `unittest`, JSON-манифесты, Markdown.

**Spec:** `docs/superpowers/specs/2026-12-09-integration-standard-design.md`

## Global Constraints

- Ровно 4 MCP-инструмента фасада: `list_integrations`, `search_actions`, `get_action_knowledge`, `execute_action`. Не расширять.
- Схему БД и `storage/*` в этой работе не менять; авторские права на `catalog/actions/*.json` не менять (только читать в тестах).
- Документация и текст — русский; идентификаторы, поля, имена файлов — английский.
- Не ослаблять существующие тесты; не дублировать проверки `tests/test_integration_registry.py` (парсинг манифестов, `SOURCE_ORDER`==файлы, `identity`→поле, `secret`→`password`).
- Ссылки в документе — только на существующие пути репозитория (проверяется тестом).
- Baseline suite на master: **1260 тестов OK**. Каждый коммит — зелёный полный прогон.

## Review Focus

- **Новый источник добавлен только манифестом.** Человек ждёт, что источник заработает; фактически без `catalog/actions`, `providers._BACKENDS`, `SOURCE_ORDER` он невидим или падает. Инспектор обязан поймать расхождение (Task 3).
- **`accountless`-источник получил поле-секрет.** Форма подключения покажет секрет для источника без аккаунта; ожидание — accountless не имеет полей вообще (Task 3).
- **`oauth: true` без scopes.** Пользователь нажмёт «Войти через Яндекс» и получит пустой запрос прав; ожидание — scopes непустые (Task 3).
- **Действие в каталоге ссылается на несуществующий `source`.** `search_actions` покажет действие, которое нельзя выполнить; ожидание — каждый `source` есть в манифестах (Task 3).
- **Правка интеграции мимо документа.** Агент меняет манифест по памяти и расходится со стандартом; ожидание — `AGENTS.md` отправляет к `docs/integration-standard.md` до правки (Task 2).

---

### Task 1: Документ стандарта + структурные тесты документа

**Files:**
- Create: `docs/integration-standard.md`
- Test: `tests/test_integration_standard.py`
- Reference (read only): `integrations/descriptor.py`, `integrations/manifests/*.json`, `docs/contract.md`, `docs/PRIORITIES.md`

**Interfaces:**
- Consumes: `integrations.registry.DESCRIPTORS`, `integrations.descriptor.AUTH_KINDS`, `CONNECT_FLOWS`, `FIELD_ROLES`, `FIELD_TYPES`.
- Produces: файл `docs/integration-standard.md` с разделами `## Инварианты`, `## Скелет манифеста`, `## Точки вариативности`, `## Чеклист добавления источника`, `## Антипаттерны`; тест-хелпер `_standard_path() -> pathlib.Path` и `_standard_text() -> str` в `tests/test_integration_standard.py` для Task 2–3.

- [ ] **Step 1: Write the failing test**

Создать `tests/test_integration_standard.py`:

```python
"""Инспектор стандарта интеграций: документ и cross-файловые связи."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from integrations.registry import DESCRIPTORS

ROOT = Path(__file__).resolve().parents[1]
STANDARD = ROOT / "docs" / "integration-standard.md"
REQUIRED_SECTIONS = (
    "## Инварианты",
    "## Скелет манифеста",
    "## Точки вариативности",
    "## Чеклист добавления источника",
    "## Антипаттерны",
)


def _standard_text() -> str:
    return STANDARD.read_text(encoding="utf-8")


class StandardDocumentTest(unittest.TestCase):
    def test_standard_document_exists(self):
        self.assertTrue(STANDARD.is_file(), f"нет {STANDARD}")

    def test_required_sections_present(self):
        text = _standard_text()
        for section in REQUIRED_SECTIONS:
            self.assertIn(section, text, f"нет раздела {section}")

    def test_every_manifest_code_is_documented(self):
        text = _standard_text()
        for code in DESCRIPTORS:
            self.assertIn(f"`{code}`", text, f"источник {code} не упомянут")

    def test_referenced_repo_paths_exist(self):
        import re

        text = _standard_text()
        links = re.findall(r"`((?:docs|integrations|catalog|providers|tests|storage)/[^`\s]+)`", text)
        self.assertTrue(links, "в документе нет ссылок на пути репозитория")
        missing = [link for link in links if not (ROOT / link).exists()]
        self.assertEqual(missing, [], f"битые пути: {missing}")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m unittest tests.test_integration_standard -v`
Expected: FAIL — `нет .../docs/integration-standard.md`.

- [ ] **Step 3: Write `docs/integration-standard.md`**

Документ обязан содержать пять разделов из `REQUIRED_SECTIONS` и упоминать
каждый source-код в обратных кавычках (`` `direct` `` … `` `max` ``).

**`## Инварианты`** — не нарушаются никогда, перечислены отдельными пунктами:
1. Ровно 4 инструмента фасада (список) — новые источники не добавляют инструментов.
2. `connection_id` — единственная публичная граница аккаунта; выдаётся только `list_integrations`; перед обращением к провайдеру проверяется владелец.
3. Каждый ответ несёт `evidence` (`source`, `retrieved_at`, `authority`, `confidence`, `limitations`, `locator`); статусы `OBSERVED / INFERRED / HYPOTHESIS / UNKNOWN`.
4. Секреты — только `.env`/`.secrets`, шифруются; в манифесте поле с `secret: true` обязано быть `password`.
5. Изменения — только `prepare → сверка → execute` с тем же `intent_id` и `summary_hash`.
6. Fixture включается только явно (`MAIS_MCP_LIVE_SOURCES` / `MAIS_MCP_PROVIDER_BACKEND`); молчаливый fallback live→fixture запрещён; источник в live обязан отдавать «живой» ответ или предсказуемую ошибку.
7. Схема БД меняется только последовательной миграцией (`storage/migrations.py`); один файл — один владелец за волну.
8. Приоритеты P0–P4 (`docs/PRIORITIES.md`): P0 выше производительности и плагинности.

**`## Скелет манифеста`** — обязательные поля `IntegrationDescriptor`
(`integrations/descriptor.py`), таблица «поле — смысл — обязательность»:
`code`, `title`, `label`, `summary`, `cabinet_summary`, `category`, `letter`,
`cols`, `requires_connection`, `oauth`, `auth`, `default_scopes`,
`default_units`, `available`, `verification` (единственное необязательное).
Отдельно: `title` — заголовок фасада, `label` — подпись кабинета,
`summary`/`cabinet_summary` — разные поверхности, хранятся явно.

**`## Точки вариативности`** — таблица «что варьируется — допустимые значения —
кто использует — эталон»:
- `auth.kind` ∈ `AUTH_KINDS`; эталоны: `direct` (`oauth_or_manual`), `callibri` (`manual`), `wordstat` (`accountless`), `disk`/`audience` (`oauth`).
- `auth.connect_flow` ∈ `CONNECT_FLOWS`; эталон `verify_then_select` — `callibri`, `form` — остальные.
- `auth.fields[]`: ключи `_FIELD_KEYS`, роли `FIELD_ROLES`, типы `FIELD_TYPES`; `secret` ⇒ `password`; `store_as` — только для `secret`/`secret_copy`; эталон identity: `direct` → `login`, `callibri` → `user_email`, `max` → `chat_id`.
- `verification` — необязательный шаг после подключения; эталон — `callibri` (`action: callibri.sites.list`, `select: site_id`).
- `oauth` ↔ `default_scopes`: OAuth-источник обязан иметь непустые scopes, не-OAuth — пустые.
- `available` — источник виден в фасаде и кабинете; `available: true` требует хотя бы одного действия в `catalog/actions`.
- `default_units` — стоимость read по умолчанию; тяжёлые действия — `billing/units.py::ACTION_UNITS`.

**`## Чеклист добавления источника`** — упорядоченный список с путями:
1. `integrations/manifests/<code>.json` — манифест.
2. `integrations/registry.py::SOURCE_ORDER` — публичный порядок.
3. `providers/registry.py` — `_BACKENDS` и `ACTION_METHOD` для каждого действия.
4. `catalog/actions/<code>.*.json` — карточки действий (минимум одно для `available`).
5. `billing/units.py::ACTION_UNITS` — платные действия.
6. `.env`/`.env.example` — `MAIS_MCP_LIVE_SOURCES` (только при готовом live).
7. OAuth-источник — `auth/oauth_apps.py` (приложение и scopes).
8. `storage/cabinet.py` — только если источник требует особого хранения; в общем случае форма строится из `auth.fields`.
9. Тесты: `tests/test_integration_registry.py` (если меняется форма) + этот инспектор.

**`## Антипаттерны`** — по одному пункту с причиной и ссылкой:
- фикстурный `account_ref` уходит в провайдер (`Client-Login`) → `8800`; см. `docs/DECISIONS.md` D072;
- вторая формула выбора live/fixture вне `_backend_mode()` → расхождение ответа и чтения;
- fixture как «правдоподобный» ответ без `authority: local-fixture` и явного флага;
- парсинг TSV по первой строке без учёта строки-заголовка отчёта;
- OAuth-источник без `login:info`, если нужен логин для `Client-Login`.

В конце — блок «Ссылки»: `docs/contract.md`, `docs/PRIORITIES.md`,
`docs/DECISIONS.md` (D064–D072), `docs/superpowers/specs/`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m unittest tests.test_integration_standard -v`
Expected: PASS (4 теста).

- [ ] **Step 5: Run the full suite**

Run: `.venv/bin/python -m unittest discover -s tests`
Expected: `Ran 1264 tests ... OK` (1260 + 4).

- [ ] **Step 6: Commit**

```bash
git add docs/integration-standard.md tests/test_integration_standard.py
git commit -m "docs: add the integration standard and its document checks"
```

---

### Task 2: Указатель в `AGENTS.md`

**Files:**
- Modify: `AGENTS.md` (раздел «Жёсткие правила», после правила 11)
- Test: `tests/test_integration_standard.py`

**Interfaces:**
- Consumes: `_standard_text()` не нужен; путь `docs/integration-standard.md` из Task 1.
- Produces: правило 12 в `AGENTS.md`.

- [ ] **Step 1: Write the failing test**

Добавить в `tests/test_integration_standard.py`:

```python
class AgentsPointerTest(unittest.TestCase):
    def test_agents_md_points_to_the_standard(self):
        agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("docs/integration-standard.md", agents)

    def test_agents_pointer_is_a_numbered_rule(self):
        agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        block = agents[agents.index("docs/integration-standard.md") - 400:
                       agents.index("docs/integration-standard.md") + 200]
        self.assertRegex(block, r"\n1[0-9]\.\s", "указатель должен быть пунктом правил")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m unittest tests.test_integration_standard.AgentsPointerTest -v`
Expected: FAIL — строки `docs/integration-standard.md` в `AGENTS.md` нет.

- [ ] **Step 3: Add rule 12 to `AGENTS.md`**

После правила 11 в «Жёсткие правила» добавить:

```markdown
12. **Интеграции.** Прежде чем добавлять или править источник, прочитать
    `docs/integration-standard.md`: стандартные поля манифеста не дублировать,
    точки вариативности (`auth`, `verification`, scopes) менять только там,
    где это разрешено документом; cross-файловые связи проверяет
    `tests/test_integration_standard.py`.
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m unittest tests.test_integration_standard -v`
Expected: PASS (6 тестов).

- [ ] **Step 5: Commit**

```bash
git add AGENTS.md tests/test_integration_standard.py
git commit -m "docs: point AGENTS.md at the integration standard"
```

---

### Task 3: Cross-файловый инспектор интеграций

**Files:**
- Modify: `tests/test_integration_standard.py`
- Reference (read only): `providers/registry.py`, `catalog/actions/*.json`, `billing/units.py`, `integrations/registry.py`

**Interfaces:**
- Consumes: `integrations.registry.SOURCE_ORDER`, `DESCRIPTORS`; `providers.registry._BACKENDS`, `ACTION_METHOD`; `billing.units.ACTION_UNITS`.
- Produces: вспомогательные `_catalog_actions() -> dict[str, dict]` (action_id → JSON) и `_action_sources() -> set[str]`.

- [ ] **Step 1: Write the failing tests**

Добавить в `tests/test_integration_standard.py`:

```python
class CrossFileInspectorTest(unittest.TestCase):
    def _catalog_actions(self) -> dict[str, dict]:
        actions = {}
        for path in sorted((ROOT / "catalog" / "actions").glob("*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            actions[data["action_id"]] = data
        return actions

    def test_every_manifest_has_a_live_backend(self):
        from providers.registry import _BACKENDS

        missing = sorted(set(DESCRIPTORS) - set(_BACKENDS))
        self.assertEqual(missing, [], f"нет backend: {missing}")

    def test_backends_have_no_sources_without_manifest(self):
        from providers.registry import _BACKENDS

        extra = sorted(set(_BACKENDS) - set(DESCRIPTORS))
        self.assertEqual(extra, [], f"backend без манифеста: {extra}")

    def test_catalog_sources_are_manifest_codes(self):
        actions = self._catalog_actions()
        sources = {data["source"] for data in actions.values()}
        self.assertEqual(sorted(sources - set(DESCRIPTORS)), [],
                         "действие ссылается на неизвестный source")

    def test_available_source_has_at_least_one_action(self):
        actions = self._catalog_actions()
        sources = {data["source"] for data in actions.values()}
        for code, descriptor in DESCRIPTORS.items():
            if descriptor.available:
                self.assertIn(code, sources, f"available {code} без действий")

    def test_accountless_source_has_no_connection_fields(self):
        from integrations.descriptor import AUTH_KINDS

        self.assertIn("accountless", AUTH_KINDS)
        for code, descriptor in DESCRIPTORS.items():
            if descriptor.auth.kind != "accountless":
                continue
            self.assertFalse(descriptor.requires_connection, code)
            self.assertFalse(descriptor.oauth, code)
            self.assertEqual(descriptor.auth.fields, (), code)
            self.assertEqual(descriptor.default_scopes, (), code)

    def test_oauth_and_scopes_agree(self):
        for code, descriptor in DESCRIPTORS.items():
            if descriptor.oauth:
                self.assertTrue(descriptor.default_scopes,
                                f"{code}: oauth без scopes")
            else:
                self.assertEqual(descriptor.default_scopes, (),
                                 f"{code}: scopes без oauth")

    def test_action_units_reference_existing_actions(self):
        from billing.units import ACTION_UNITS

        actions = self._catalog_actions()
        missing = sorted(set(ACTION_UNITS) - set(actions))
        self.assertEqual(missing, [], f"units для несуществующих действий: {missing}")

    def test_action_method_covers_catalog_actions(self):
        from providers.registry import ACTION_METHOD

        actions = self._catalog_actions()
        missing = sorted(set(actions) - set(ACTION_METHOD))
        self.assertEqual(missing, [], f"нет live-метода: {missing}")
```

- [ ] **Step 2: Run tests to verify they fail or pass honestly**

Run: `.venv/bin/python -m unittest tests.test_integration_standard.CrossFileInspectorTest -v`
Expected: на текущем master все проверки должны проходить (данные согласованы —
проверено вручную 2026-12-09: 7 манифестов, 75 действий, все `source` ∈
`DESCRIPTORS`, `_BACKENDS` = 7, `ACTION_UNITS` ⊆ каталог, `ACTION_METHOD`
покрывает 75 действий). Если какая-то падает — **это найденный баг**, а не
повод ослабить тест: исправить данные и указать это в отчёте.

- [ ] **Step 3: Fix any real inconsistencies the inspector finds**

Если тест упал — исправить **данные** (манифест/каталог/`ACTION_UNITS`/
`ACTION_METHOD`), а не проверку. Изменение схемы и публичного контракта
запрещено; при сомнении остановиться и вернуть вопрос владельцу.

- [ ] **Step 4: Run the full suite**

Run: `.venv/bin/python -m unittest discover -s tests`
Expected: `Ran 1274 tests ... OK` (1260 + 4 из Task 1 + 2 из Task 2 + 8 из Task 3).

- [ ] **Step 5: Commit**

```bash
git add tests/test_integration_standard.py
git commit -m "test: inspect cross-file integration wiring"
```
