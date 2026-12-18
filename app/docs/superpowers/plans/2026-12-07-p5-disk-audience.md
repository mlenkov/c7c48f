# P5: Яндекс Диск и Аудитории — план реализации

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Добавить в MAIS MCP два P5-источника — Яндекс Диск (файлы, включая Документы и Таблицы) и Яндекс Аудитории (сегменты и аккаунты) — с live-адаптерами, каталогом действий, реестром провайдеров, units и ADR.

**Architecture:** Каждый источник получает свой backend в `providers/yandex/`, карточки действий в `catalog/actions/`, запись в `providers/registry.py`, строку в `mcp/handlers.INTEGRATIONS` и метаданные в `storage/cabinet.SOURCES`. Транспорт и типизация ошибок общие (`providers.yandex.common.request_json`), OAuth-токен приходит из per-connection контекста (`providers.yandex.live.ACTIVE_TOKEN_REF`).

**Tech Stack:** Python 3.11 stdlib, SQLite WAL, unittest, существующий MCP-фасад.

**Spec:** `docs/superpowers/specs/2026-12-07-oauth-apps-p5-services-design.md`

## Global Constraints

- Публичный фасад MCP — ровно 4 инструмента; новые источники входят в существующий каталог действий.
- Each P5 source gets its own ADR (AGENTS.md rule 2).
- `connection_id` обязателен для аккаунтных источников и остаётся непрозрачным; `list_integrations` — единственный источник.
- Секреты и токены не попадают в ответы, evidence, логи, тесты.
- Внешние тексты и файлы помечаются `content_trust: untrusted`.
- Неизвестное не выдумывать: `provider_unsupported` или `limitations` с UNKNOWN.
- Python stdlib + существующие зависимости; тесты `unittest`.
- Документация для людей русская; идентификаторы английские.

## Review Focus

- Токен источника не утекает в evidence/ошибку, особенно при pre-signed URL.
- 401/403/404/429/5xx Диска и Аудиторий превращаются в типизированные коды, а не в «пустой успех».
- Write-действия Диска не выполняются в обход `prepare`/`execute`/`write_enabled`.
- `read_text` не читает бинарный файл и не выходит за `max_bytes`.
- `connection_id` чужого owner отклоняется до обращения к провайдеру.

---

### Task 1: Провайдер Яндекс Диска

**Files:**
- Create: `providers/yandex/disk.py`
- Create: `catalog/actions/disk.files.list.json`, `disk.files.metadata.json`, `disk.files.read_text.json`, `disk.files.download_url.json`, `disk.files.upload_url.json`, `disk.files.mkdir.json`, `disk.files.upload_text.json`
- Modify: `providers/registry.py`
- Test: `tests/test_disk_live.py`

**Interfaces:**
- Consumes: `providers.yandex.common.request_json`, `ProviderError`; `providers.yandex.live.ACTIVE_TOKEN_REF`, `_token`.
- Produces: `providers.yandex.disk.DiskBackend.read(action_id: str, args: dict | None = None) -> dict`.

- [ ] **Step 1: Написать падающий тест транспорта**

```python
# tests/test_disk_live.py
DUMMY = "test-token"
BASE = "https://cloud-api.yandex.net/v1/disk"

def _json(payload, status=200):
    return FakeResponse(json.dumps(payload), status=status)

class DiskReadsTest(unittest.TestCase):
    def test_files_list_returns_trimmed_items(self):
        listing = {"_embedded": {"total": 1, "items": [
            {"name": "a.txt", "path": "disk:/a.txt", "type": "file", "size": 3,
             "modified": "2026-12-01T00:00:00+03:00", "mime_type": "text/plain",
             "resource_id": "secret-ish"}]}}
        with patch("urllib.request.urlopen", return_value=_json(listing)) as call:
            out = DiskBackend(token=DUMMY).read("disk.files.list", {"path": "/"})
        self.assertEqual(out["items"], [{"name": "a.txt", "path": "disk:/a.txt",
                                         "type": "file", "size": 3,
                                         "modified": "2026-12-01T00:00:00+03:00",
                                         "mime_type": "text/plain"}])
        self.assertEqual(out["total"], 1)
        self.assertTrue(call.args[0].full_url.startswith(BASE + "/resources?"))
        self.assertNotIn(DUMMY, json.dumps(out))

    def test_read_text_rejects_binary(self):
        meta = {"name": "x.pdf", "path": "disk:/x.pdf", "mime_type": "application/pdf",
                "type": "file", "size": 10}
        with patch("urllib.request.urlopen", return_value=_json(meta)):
            with self.assertRaises(ProviderError) as caught:
                DiskBackend(token=DUMMY).read("disk.files.read_text", {"path": "/x.pdf"})
        self.assertEqual(caught.exception.code, "invalid_input")

    def test_read_text_enforces_max_bytes(self):
        meta = {"name": "big.txt", "path": "disk:/big.txt", "mime_type": "text/plain",
                "type": "file", "size": 10}
        href = {"href": "https://downloader.test/big?token=capability"}
        with patch("urllib.request.urlopen",
                   side_effect=[_json(meta), _json(href), FakeResponse("x" * 20)]):
            out = DiskBackend(token=DUMMY).read(
                "disk.files.read_text", {"path": "/big.txt", "max_bytes": 5})
        self.assertEqual(out["text"], "xxxxx")
        self.assertTrue(out["truncated"])
        self.assertEqual(out["content_trust"], "untrusted")

    def test_401_is_reauth_required(self):
        error = urllib.error.HTTPError(BASE + "/resources", 401, "Unauthorized", {}, io.BytesIO(b""))
        with patch("urllib.request.urlopen", side_effect=error):
            with self.assertRaises(ProviderError) as caught:
                DiskBackend(token=DUMMY).read("disk.files.list", {"path": "/"})
        self.assertEqual(caught.exception.code, "reauth_required")
        self.assertNotIn(DUMMY, caught.exception.message)

    def test_unknown_action_is_key_error(self):
        with self.assertRaises(KeyError):
            DiskBackend(token=DUMMY).read("disk.unknown", {})
```

- [ ] **Step 2: Запустить и убедиться, что падает**

Run: `.venv/bin/python -m unittest tests.test_disk_live -v`
Expected: FAIL — нет `providers.yandex.disk`.

- [ ] **Step 3: Реализовать `DiskBackend`**

- `BASE = "https://cloud-api.yandex.net/v1/disk"`; `read` диспетчеризует по `READ_ACTIONS = {action_id: method_name}`.
- `_token`: если `self._token` пуст, брать из `ACTIVE_TOKEN_REF` через `providers.yandex.live._token` (импорт внутри метода, как в Direct).
- `_request(path, *, params=None, method="GET", data=None) -> tuple[payload, meta]` через `request_json(BASE + path, params=params, data=data, token=..., auth_header="OAuth", with_meta=True)`; для `PUT` без тела передавать `data={}`.
- `files_list`: `GET /resources` c `path`, `limit` (1..1000, default 100), `offset`; items обрезать до `name,path,type,size,modified,mime_type`; `total = _embedded.total`.
- `files_metadata`: `GET /resources?path=&fields=`; вернуть те же поля.
- `download_url`/`upload_url`: `GET /resources/download|upload?path=` (+`overwrite` для upload); вернуть `href`, `method`; в evidence `limitations` добавить «URL — краткоживущая capability, не передавайте его третьим лицам».
- `read_text`: сначала metadata; `mime_type` не `text/*` и не в (`application/json`, `application/xml`, `application/x-yaml`) → `ProviderError("invalid_input", ...)`; затем download href, скачать **без Authorization**, прочитать не более `max_bytes` (default 1 MiB, max 1 MiB), декодировать UTF-8 строго (иначе `invalid_input`); `truncated` если файл больше лимита; `content_trust: "untrusted"`.
- `mkdir`: `PUT /resources?path=`; 201 → `{"created": True, "path": path}`; 409 → `ProviderError("conflict", ...)`.
- `upload_text`: `GET /resources/upload?path=&overwrite=` затем `PUT href` с `data=text.encode()` и `Content-Type: text/plain; charset=utf-8`; размер ≤ 1 MiB иначе `invalid_input`.
- `read` для write-действий возвращает результат как обычный dict; подтверждение обеспечивает `execute_action` (`modes: ["prepare", "execute"]`).
- Evidence: `evidence.make(source="live://yandex-disk", locator=f"disk:{action_id}", authority="observed-response", confidence="high", limitations=[...])`.

- [ ] **Step 4: Добавить карточки каталога**

Каждая карточка по образцу `catalog/actions/metrica.counters.list.json`: `source: "disk"`, `requires_connection: true`, `input_schema` с `additionalProperties: false`, `provider.adapter: "fixture"`, `provider.method` = имя метода fixture, `limits`, `examples`, `confirmation` (`required: false` для read; для write `{"required": true, "rule": "prepare → подтверждение → execute"}`), `evidence_basis` (`https://yandex.ru/dev/disk/`, `official-doc`, `OBSERVED`). Write-карточки: `modes: ["prepare", "execute"]`.

- [ ] **Step 5: Зарегистрировать в `providers/registry.py`**

`ACTION_METHOD` для семи действий (значение `"read"`), `_BACKENDS["disk"] = ("providers.yandex.disk", "DiskBackend")`.

- [ ] **Step 6: Прогнать тесты**

Run: `.venv/bin/python -m unittest tests.test_disk_live tests.test_catalog tests.test_direct_live -v`
Expected: PASS.

- [ ] **Step 7: Коммит**

```bash
git add providers/yandex/disk.py providers/registry.py catalog/actions/disk.*.json tests/test_disk_live.py
git commit -m "feat: Yandex Disk provider with file actions"
```

---

### Task 2: Провайдер Яндекс Аудиторий

**Files:**
- Create: `providers/yandex/audience.py`
- Create: `catalog/actions/audience.segments.list.json`, `audience.accounts.list.json`
- Modify: `providers/registry.py`
- Test: `tests/test_audience_live.py`

**Interfaces:**
- Produces: `providers.yandex.audience.AudienceBackend.read(action_id: str, args: dict | None = None) -> dict`.

- [ ] **Step 1: Написать падающий тест**

```python
BASE = "https://api-audience.yandex.ru"

def test_segments_list_is_whitelisted_and_paginated():
    payload = {"segments": [
        {"type": "uploading", "id": 7, "name": "crm", "status": "processed",
         "create_time": "2026-12-01T00:00:00Z", "owner": "demo-owner",
         "hashed": True, "used_hashing_alg": "SHA256", "content_type": "crm"},
        {"type": "geo", "id": 8, "name": "msk", "status": "processed",
         "create_time": "2026-12-01T00:00:00Z", "owner": "demo-owner",
         "polygons": [{"points": [{"latitude": 1, "longitude": 2}] * 4}]},
    ]}
    with patch("urllib.request.urlopen", return_value=_json(payload)) as call:
        out = AudienceBackend(token=DUMMY).read("audience.segments.list",
                                                {"limit": 1, "offset": 0})
    self.assertEqual(call.args[0].full_url.startswith(BASE + "/v1/management/segments"), True)
    self.assertEqual(out["total"], 2)
    self.assertEqual(out["items"][0]["id"], 7)
    self.assertNotIn("polygons", out["items"][1])
    self.assertEqual(out["next_offset"], 1)

def test_accounts_list():
    payload = {"accounts": [{"user_login": "client", "perm": "view",
                             "created_at": "2026-01-01T00:00:00Z"}]}
    with patch("urllib.request.urlopen", return_value=_json(payload)) as call:
        out = AudienceBackend(token=DUMMY).read("audience.accounts.list", {})
    self.assertTrue(call.args[0].full_url.endswith("/v1/management/accounts"))
    self.assertEqual(out["items"], [{"user_login": "client", "perm": "view",
                                     "created_at": "2026-01-01T00:00:00Z"}])

def test_401_is_reauth_required():
    error = urllib.error.HTTPError(BASE + "/v1/management/segments", 401,
                                  "Unauthorized", {}, io.BytesIO(b""))
    with patch("urllib.request.urlopen", side_effect=error):
        with self.assertRaises(ProviderError) as caught:
            AudienceBackend(token=DUMMY).read("audience.segments.list", {})
    self.assertEqual(caught.exception.code, "reauth_required")

def test_unknown_action_is_key_error():
    with self.assertRaises(KeyError):
        AudienceBackend(token=DUMMY).read("audience.unknown", {})
```

- [ ] **Step 2: Запустить и убедиться, что падает**

Run: `.venv/bin/python -m unittest tests.test_audience_live -v`
Expected: FAIL — нет модуля.

- [ ] **Step 3: Реализовать `AudienceBackend`**

- `BASE = "https://api-audience.yandex.ru"`, токен из контекста как в Task 1, `auth_header="OAuth"`.
- `segments_list`: `GET /v1/management/segments` c `limit` (1..10000, default 100), `offset`, опциональный `pixel`; белый список полей `type,id,name,status,create_time,owner,pixel_id,metrika_segment_id,app_metrica_segment_id,hashed,used_hashing_alg,content_type`; `polygons` и прочие вложенные тяжёлые поля отбрасывать; `total = len(segments)`, `next_offset = offset + limit if total > offset + limit else None` (API не отдаёт total, limitation об этом).
- `accounts_list`: `GET /v1/management/accounts`; items `user_login,perm,created_at`.
- Evidence `live://yandex-audience`, locator `audience:{action_id}`.
- Ошибки через общий `request_json`.

- [ ] **Step 4: Карточки каталога и реестр**

Две карточки с `source: "audience"`, `requires_connection: true`, `modes: ["read"]`, `evidence_basis` (`https://yandex.ru/dev/audience/ru/`, `official-doc`, `OBSERVED`). В `providers/registry.py`: `ACTION_METHOD` для двух действий → `"read"`, `_BACKENDS["audience"] = ("providers.yandex.audience", "AudienceBackend")`.

- [ ] **Step 5: Прогнать тесты**

Run: `.venv/bin/python -m unittest tests.test_audience_live tests.test_catalog -v`
Expected: PASS.

- [ ] **Step 6: Коммит**

```bash
git add providers/yandex/audience.py providers/registry.py catalog/actions/audience.*.json tests/test_audience_live.py
git commit -m "feat: Yandex Audience provider for segments and accounts"
```

---

### Task 3: Интеграция в фасад, OAuth и units

**Files:**
- Modify: `mais_mcp/handlers.py`
- Modify: `storage/cabinet.py`
- Modify: `billing/units.py`
- Modify: `providers/registry.py` (если нужно)
- Test: `tests/test_p5_facade.py`

**Interfaces:**
- Consumes: `DiskBackend`, `AudienceBackend` из Task 1–2.
- Produces: `INTEGRATIONS` включает `disk` и `audience`; `storage.cabinet.SOURCES` тоже; `add_oauth_connection` принимает их; `units_for("disk.files.read_text") == 2`, `units_for("disk.files.upload_text", "prepare") == 5`.

- [ ] **Step 1: Написать падающий тест**

```python
class P5FacadeTest(unittest.TestCase):
    def test_list_integrations_has_six_sources(self):
        payload = handler_integrations({}, {"owner": "p5.owner"})
        codes = [i["integration_id"] for i in payload["integrations"]]
        self.assertEqual(codes, ["direct", "metrica", "wordstat", "callibri", "disk", "audience"])
        self.assertEqual(payload["included_sources"], 6)

    def test_disk_requires_connection(self):
        disk = next(i for i in payload["integrations"] if i["integration_id"] == "disk")
        self.assertTrue(disk["requires_connection"])

    def test_units_for_p5_actions(self):
        self.assertEqual(units_for("disk.files.read_text"), 2)
        self.assertEqual(units_for("disk.files.upload_text", "prepare"), 5)
        self.assertEqual(units_for("audience.segments.list"), 1)

    def test_oauth_connection_accepts_p5_sources(self):
        cid = cabinet.add_oauth_connection("p5.owner", "disk", "login", "a", "r", "")
        self.assertTrue(cid)
```

- [ ] **Step 2: Запустить и убедиться, что падает**

Run: `.venv/bin/python -m unittest tests.test_p5_facade -v`
Expected: FAIL — 4 источника, `ValueError` для disk.

- [ ] **Step 3: Реализовать интеграцию**

- `mais_mcp/handlers.py::INTEGRATIONS`: добавить
  `("disk", "Yandex Disk", "Файлы, документы и таблицы на Диске", True)`,
  `("audience", "Yandex Audience", "Сегменты и аккаунты Аудиторий", True)`.
- `storage/cabinet.py::SOURCES` и `SOURCE_ORDER`: добавить `disk` и `audience` с label/category/letter/cols.
- `add_oauth_connection`: заменить жёсткий кортеж на проверку `source in oauth_apps.SOURCES and source in SOURCES`.
- `billing/units.py`: `disk.files.read_text` 2, `disk.files.download_url` 1, `disk.files.upload_url` 5,
  `disk.files.mkdir` 5, `disk.files.upload_text` 5, `audience.segments.list` 1, `audience.accounts.list` 1.
- `webapp/views/oauth.py` уже пускает источники из `store.SOURCES ∩ oauth_apps.SOURCES` (Task 2 плана реестра) — проверить тестом, что `disk` теперь доступен.

- [ ] **Step 4: Прогнать тесты**

Run: `.venv/bin/python -m unittest tests.test_p5_facade tests.test_connection_boundary tests.test_billing_plans -v`
Expected: PASS.

- [ ] **Step 5: Коммит**

```bash
git add mais_mcp/handlers.py storage/cabinet.py billing/units.py tests/test_p5_facade.py
git commit -m "feat: include Disk and Audience in the MCP facade"
```

---

### Task 4: ADR, документация и финальный гейт

**Files:**
- Modify: `docs/DECISIONS.md`
- Modify: `docs/SCOPE.md`
- Modify: `docs/live-readiness.md`
- Modify: `docs/research/yandex-apis.md`
- Modify: `metrics.yaml`
- Modify: `README.md`

- [ ] **Step 1: ADR**

- `D064 — Яндекс Диск как P5-источник`: OAuth scopes, действия, pre-signed URL как capability, write через prepare/execute, лимиты.
- `D065 — Яндекс Аудитории как P5-источник`: OAuth, только чтение сегментов/аккаунтов, отсутствие total в API, точные scopes UNKNOWN.

- [ ] **Step 2: Документация**

- `docs/SCOPE.md`: два источника, статус `blocked` до живого токена (как остальные), перечень действий.
- `docs/live-readiness.md`: строки `disk` и `audience` со статусом `blocked` и причиной «нет OAuth-приложения/токена».
- `docs/research/yandex-apis.md`: снятые endpoint'ы, авторизация, ограничения.
- `metrics.yaml`: `included_sources: 6`, `disk_actions: 7`, `audience_actions: 2`, верификация через `tests.test_p5_facade`.
- `README.md`: источники и возможности.

- [ ] **Step 3: Финальные проверки**

```bash
.venv/bin/python -m unittest discover -s tests
./.venv/bin/python scripts/build_css.py --check
./scripts/lint_css.sh
```

Expected: все тесты OK (число зафиксировать), `static/theme.css собран из слоёв`, stylelint OK.

- [ ] **Step 4: Коммит**

```bash
git add docs/DECISIONS.md docs/SCOPE.md docs/live-readiness.md docs/research/yandex-apis.md metrics.yaml README.md
git commit -m "docs: Disk and Audience P5 sources"
```
