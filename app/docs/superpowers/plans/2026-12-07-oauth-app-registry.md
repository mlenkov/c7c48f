# OAuth-реестр приложений и изоляция интеграций — план реализации

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Своё OAuth-приложение (client_id/secret/scope) на каждый источник через редактируемый SQLite-реестр, исправленный вход по Яндексу и подтверждённая изоляция интеграций по пользователю с админ-просмотром.

**Architecture:** `auth/oauth_apps.py` становится единственным поставщиком OAuth-конфигурации: строка в `oauth_apps` (секрет зашифрован Fernet) → env `YANDEX_<SOURCE>_*` → legacy `YANDEX_PROVIDER_*`. `auth/yandex_provider.py` принимает `source` и обменивает код приложением из `state`. Админ-редактор `/admin/oauth-apps` и карточка пользователя `/admin/users/<owner>` переиспользуют существующие `admin_required`, CSRF, `cabinet()` и компоненты UI.

**Tech Stack:** Python 3.11 stdlib, Flask 3 + Jinja2, SQLite WAL, Fernet (`cryptography`), unittest.

**Spec:** `docs/superpowers/specs/2026-12-07-oauth-apps-p5-services-design.md`

## Global Constraints

- Публичный фасад MCP — ровно 4 инструмента (`list_integrations`, `search_actions`, `get_action_knowledge`, `execute_action`); не расширять.
- Секреты никогда не попадают в HTML, JSON-ответы, логи, audit и MCP-ответы; в БД только Fernet-шифротекст.
- `connection_id` — непрозрачная граница; наружу не выдавать числовые ID провайдера.
- Owner-scoped доступ: пользователь видит и использует только свои интеграции; админ видит, но не действует от имени.
- Python stdlib + Flask; новых зависимостей нет. Тесты `unittest`.
- Документация для людей — русский; идентификаторы, поля, коды — английский.
- Временные метки — ISO UTC с секундами и `Z`.
- Веб-страницы серверные Jinja; CSS собирается `scripts/build_css.py` и проверяется `--check` + stylelint.

## Review Focus

- Секрет OAuth-приложения не утекает ни в один вывод: HTML админки, audit, логи, JSON, MCP.
- Чужой `connection_id` или чужой Яндекс-аккаунт не создаёт и не читает интеграцию.
- `enabled=0` действительно блокирует приложение, а не проваливается в env.
- Refresh старого токена не ломается молча после смены приложения: либо работает через сохранённый `oauth_client_id`, либо даёт понятный `reauth_required`.
- Callback с `error` от Яндекса не выглядит как «код не вернулся» и не логирует чувствительные параметры.

---

### Task 1: Таблица `oauth_apps` и реестр с шифрованием секрета

**Files:**
- Modify: `storage/db.py` (SCHEMA)
- Modify: `auth/secrets.py`
- Create: `auth/oauth_apps.py`
- Test: `tests/test_oauth_apps.py`

**Interfaces:**
- Produces:
  - `auth.secrets.resolve_key() -> str`, `encrypt_value(key: str, value: str) -> str`, `decrypt_value(key: str, token: str) -> str`.
  - `auth.oauth_apps.SOURCES = ("direct", "metrica", "disk", "audience")`.
  - `auth.oauth_apps.allowed_scopes(source: str) -> tuple[str, ...] | None` (`None` = свободный ввод).
  - `auth.oauth_apps.callback_url() -> str`.
  - `auth.oauth_apps.get(source: str) -> dict` с ключами `source, client_id, client_secret, scopes, enabled, origin, configured`; `origin ∈ {db, env, legacy, disabled, none}`.
  - `auth.oauth_apps.all_apps() -> list[dict]` без `client_secret`.
  - `auth.oauth_apps.save(source, *, client_id, secret=None, scopes, enabled=True, updated_by="") -> dict`.
  - `auth.oauth_apps.configured(source: str) -> bool`.

- [ ] **Step 1: Написать падающий тест реестра**

```python
# tests/test_oauth_apps.py
import os
import unittest

from auth import oauth_apps
from auth.secrets import generate_key
from storage import db
from tests.db_isolation import TemporaryDatabaseTest


class RegistryTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        self._old = {k: os.environ.get(k) for k in (
            "MAIS_MCP_TOKEN_ENCRYPTION_KEY", "YANDEX_DIRECT_CLIENT_ID",
            "YANDEX_DIRECT_CLIENT_SECRET", "YANDEX_PROVIDER_CLIENT_ID",
            "YANDEX_PROVIDER_CLIENT_SECRET")}
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        for key in self._old:
            if key != "MAIS_MCP_TOKEN_ENCRYPTION_KEY":
                os.environ.pop(key, None)
        super().setUp()

    def tearDown(self):
        super().tearDown()
        for key, value in self._old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_unconfigured_source(self):
        app = oauth_apps.get("direct")
        self.assertFalse(app["configured"])
        self.assertEqual(app["origin"], "none")

    def test_saved_app_wins_and_secret_is_encrypted(self):
        oauth_apps.save("direct", client_id="cid", secret="super-secret",
                        scopes="direct:api login:info", updated_by="analytics.mais")
        row = db.query_one("SELECT secret_enc FROM oauth_apps WHERE source='direct'")
        self.assertNotIn("super-secret", row["secret_enc"])
        app = oauth_apps.get("direct")
        self.assertEqual(app["client_id"], "cid")
        self.assertEqual(app["client_secret"], "super-secret")
        self.assertEqual(app["origin"], "db")

    def test_env_fallback_and_legacy(self):
        os.environ["YANDEX_DIRECT_CLIENT_ID"] = "env-id"
        os.environ["YANDEX_DIRECT_CLIENT_SECRET"] = "env-secret"
        self.assertEqual(oauth_apps.get("direct")["origin"], "env")
        os.environ.pop("YANDEX_DIRECT_CLIENT_ID")
        os.environ.pop("YANDEX_DIRECT_CLIENT_SECRET")
        os.environ["YANDEX_PROVIDER_CLIENT_ID"] = "legacy-id"
        os.environ["YANDEX_PROVIDER_CLIENT_SECRET"] = "legacy-secret"
        self.assertEqual(oauth_apps.get("direct")["origin"], "legacy")
        self.assertEqual(oauth_apps.get("metrica")["origin"], "legacy")

    def test_disabled_blocks_env_fallback(self):
        oauth_apps.save("direct", client_id="cid", secret="s", scopes="direct:api", enabled=False)
        os.environ["YANDEX_DIRECT_CLIENT_ID"] = "env-id"
        os.environ["YANDEX_DIRECT_CLIENT_SECRET"] = "env-secret"
        app = oauth_apps.get("direct")
        self.assertFalse(app["configured"])
        self.assertEqual(app["origin"], "disabled")

    def test_save_without_secret_keeps_old_one(self):
        oauth_apps.save("metrica", client_id="cid", secret="old", scopes="metrika:read")
        oauth_apps.save("metrica", client_id="cid2", secret=None, scopes="metrika:read")
        self.assertEqual(oauth_apps.get("metrica")["client_secret"], "old")

    def test_unknown_scope_is_rejected(self):
        with self.assertRaises(ValueError):
            oauth_apps.save("direct", client_id="cid", secret="s", scopes="metrika:read")

    def test_all_apps_hides_secret(self):
        oauth_apps.save("direct", client_id="cid", secret="s", scopes="direct:api")
        self.assertNotIn("client_secret", oauth_apps.all_apps()[0])

    def test_callback_url_is_shared(self):
        self.assertTrue(oauth_apps.callback_url().endswith(
            "/oauth/yandex-provider/callback"))
```

- [ ] **Step 2: Запустить и убедиться, что падает**

Run: `.venv/bin/python -m unittest tests.test_oauth_apps -v`
Expected: FAIL — `ModuleNotFoundError: auth.oauth_apps`.

- [ ] **Step 3: Добавить DDL и helpers**

В `storage/db.py` в `SCHEMA`:

```sql
CREATE TABLE IF NOT EXISTS oauth_apps(
 source TEXT PRIMARY KEY, client_id TEXT NOT NULL DEFAULT '',
 secret_enc TEXT NOT NULL DEFAULT '', scopes TEXT NOT NULL DEFAULT '',
 enabled INTEGER NOT NULL DEFAULT 1, updated_at TEXT NOT NULL DEFAULT '',
 updated_by TEXT NOT NULL DEFAULT ''
);
```

В `auth/secrets.py` вынести работу с ключом и Fernet:

```python
def resolve_key() -> str:
    key = os.environ.get("MAIS_MCP_TOKEN_ENCRYPTION_KEY", "")
    if key:
        return key
    path = Path(__file__).resolve().parents[1] / ".secrets" / "encryption.key"
    if path.is_file():
        return path.read_text(encoding="utf-8").strip()
    raise ValueError("MAIS_MCP_TOKEN_ENCRYPTION_KEY is not set")

def encrypt_value(key: str, value: str) -> str:
    return Fernet(key.encode("utf-8")).encrypt(value.encode("utf-8")).decode("ascii")

def decrypt_value(key: str, token: str) -> str:
    try:
        return Fernet(key.encode("utf-8")).decrypt(token.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Cannot decrypt secret") from exc
```

`SecretStore` переиспользует эти функции внутри (поведение и исключения не меняются).

- [ ] **Step 4: Реализовать `auth/oauth_apps.py`**

- `SOURCE_LABELS = {"direct": "Яндекс Директ", "metrica": "Яндекс Метрика", "disk": "Яндекс Диск", "audience": "Яндекс Аудитории"}`.
- `_DEFAULT_SCOPES`: direct `("direct:api",)` (API-приложение не может запросить `login`), metrica `("metrika:read", "login:info")`, disk `("cloud_api:disk.read", "cloud_api:disk.write", "cloud_api:disk.info", "login:info")`, audience `("audience:read", "login:info")`.
- `get`: читать строку; если есть и `enabled=0` → origin `disabled`; если есть и настроена → `db`; иначе env `YANDEX_{SOURCE.upper()}_CLIENT_ID/SECRET` → `env`; для direct/metrica legacy `YANDEX_PROVIDER_*` → `legacy`; иначе `none`. `scopes` из строки/дефолта источника; `configured = bool(client_id and client_secret)`.
- `save`: `scopes.split()` должны входить в `allowed_scopes` (если не `None`); пустой scope и пустой client_id при `enabled=True` → `ValueError`; секрет шифруется `encrypt_value(resolve_key(), secret)`, `None` сохраняет прежний `secret_enc`; писать `updated_at` через UTC `Z`; возвращать `get(source)`.
- `callback_url`: `MAIS_MCP_PUBLIC_BASE` (default `http://100.75.118.96:18773`) + `/oauth/yandex-provider/callback`, с учётом `YANDEX_PROVIDER_REDIRECT_URI`.
- `all_apps`: `[{k: v for k, v in get(s).items() if k != "client_secret"} for s in SOURCES]`.

- [ ] **Step 5: Прогнать тесты**

Run: `.venv/bin/python -m unittest tests.test_oauth_apps -v`
Expected: PASS.

- [ ] **Step 6: Коммит**

```bash
git add storage/db.py auth/secrets.py auth/oauth_apps.py tests/test_oauth_apps.py
git commit -m "feat: encrypted OAuth application registry"
```

---

### Task 2: Провайдерский OAuth по source с сохранением client_id подключения

**Факт конфигурации (2026-12-07):** Direct имеет два приложения: `yandex-direct-api` (`0b6f09…`, API-тип, owner-токен, доступ к Direct API одобрен) и `yandex-direct` (`7c36…`, Web, общий callback, `login:info` + `direct:api`). `yandex-metrika` (`62c8…`), `yandex-disk` (`d770…`), `yandex-audience` (`a2d5…`) — тоже Web-приложения с общим callback. Для Direct Web-ClientID нужна отдельная заявка на доступ к Direct API; до одобрения провайдер может отвечать error 58, и это документируется как внешний блокер.

**Files:**
- Modify: `auth/yandex_provider.py`
- Modify: `webapp/views/oauth.py`
- Modify: `storage/cabinet.py`
- Modify: `storage/db.py` (`_ensure_column` для `connections.oauth_client_id`)
- Test: `tests/test_oauth_provider.py`

**Interfaces:**
- Consumes: `auth.oauth_apps.get/configured/callback_url` из Task 1.
- Produces:
  - `auth.yandex_provider.authorize_url(source: str, state: str) -> str`.
  - `auth.yandex_provider.exchange(code: str, source: str) -> dict`.
  - `auth.yandex_provider.refresh(refresh_token: str, source: str) -> dict`.
  - `auth.yandex_provider.configured(source: str) -> bool`.
  - `storage.cabinet.add_oauth_connection(..., oauth_client_id: str = "")`.
  - `storage.cabinet.refresh_connection_token(connection_id: str) -> str` использует source и `oauth_client_id` подключения.

- [ ] **Step 1: Обновить падающие тесты**

В `tests/test_oauth_provider.py` заменить `authorize_url("state123")` на `authorize_url("direct", "state123")`; ожидать `direct:api` и `login:info` в scope и **не** ожидать `metrika:read`. Добавить:

```python
def test_authorize_url_uses_source_application(self):
    url = yandex_provider.authorize_url("metrica", "state-m")
    parsed = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    self.assertEqual(parsed["client_id"], ["test-client"])
    self.assertIn("metrika:read", parsed["scope"][0])
    self.assertNotIn("direct:api", parsed["scope"][0])

def test_callback_exchanges_with_state_source(self):
    state = cabinet.create_oauth_state("analytics.mais", "metrica", None)
    with patch.object(yandex_provider, "exchange", return_value={
            "access_token": "a", "refresh_token": "r", "expires_in": 3600}) as exchange, \
         patch.object(yandex_provider, "login_for", return_value="analytics-mais"):
        self.client.get(f"/oauth/yandex-provider/callback?code=abc&state={state}")
    exchange.assert_called_once_with("abc", "metrica")

def test_refresh_uses_connection_application(self):
    cid = cabinet.add_oauth_connection(
        "analytics.mais", "direct", "client", "old", "r1", "2020-01-01T00:00:00Z",
        oauth_client_id="cid-direct")
    with patch.object(yandex_provider, "refresh",
                      return_value={"access_token": "new", "expires_in": 3600}) as refresh:
        cabinet.refresh_connection_token(cid)
    self.assertEqual(refresh.call_args.args[1], "direct")
    (Path(".secrets") / f"{db.query_one('SELECT token_ref FROM connections WHERE connection_id=?', (cid,))['token_ref']}.enc").unlink()
```

Также перевести тест на `TemporaryDatabaseTest` (tempdir вместо `/tmp/opencode/test-oauth.sqlite3` и реального `.secrets`, как в `tests/test_connection_lifecycle.py`).

- [ ] **Step 2: Запустить и убедиться, что падает**

Run: `.venv/bin/python -m unittest tests.test_oauth_provider -v`
Expected: FAIL/ERROR из-за старой сигнатуры и отсутствия `oauth_client_id`.

- [ ] **Step 3: Реализовать**

- `yandex_provider`: убрать единый `client_id()/client_secret()/SCOPES`; добавить функции с `source`, вызывающие `oauth_apps.get(source)`; `redirect_uri()` делегирует в `oauth_apps.callback_url()`; `authorize_url` добавляет `force_confirm=yes`; не забыть `login_hint` как необязательный аргумент.
- `webapp/views/oauth.py`: `start` проверяет `source in store.SOURCES and source in oauth_apps.SOURCES`; при `not oauth_apps.configured(source)` → 503 с именем источника; `callback` берёт `source = row["source"]` и передаёт в `exchange`.
- `storage/cabinet.py`: `add_oauth_connection` принимает `oauth_client_id`; `update_oauth_tokens` сохраняет его; `refresh_connection_token` читает `source, oauth_client_id` и передаёт source в `yandex_provider.refresh`.
- `storage/db.py`: `_ensure_column(con, "connections", "oauth_client_id", "TEXT DEFAULT ''")`.

- [ ] **Step 4: Прогнать тесты**

Run: `.venv/bin/python -m unittest tests.test_oauth_provider tests.test_oauth_apps -v`
Expected: PASS.

- [ ] **Step 5: Коммит**

```bash
git add auth/yandex_provider.py webapp/views/oauth.py storage/cabinet.py storage/db.py tests/test_oauth_provider.py
git commit -m "feat: per-source OAuth applications with shared callback"
```

---

### Task 3: Админ-редактор `/admin/oauth-apps`

**Files:**
- Modify: `webapp/views/admin.py`
- Create: `webapp/templates/admin/oauth_apps.html`
- Modify: `webapp/templates/admin/users.html` (ссылка)
- Modify: `webapp/templates/admin/system.html` (ссылка)
- Test: `tests/test_admin_oauth_apps.py`

**Interfaces:**
- Consumes: `auth.oauth_apps.all_apps/get/save/allowed_scopes/callback_url` из Task 1.
- Produces: `GET /admin/oauth-apps`, `POST /admin/oauth-apps/<source>`.

- [ ] **Step 1: Написать падающий тест**

```python
# tests/test_admin_oauth_apps.py
class AdminOauthAppsTest(TemporaryDatabaseTest, unittest.TestCase):
    # setUp: как в tests/test_billing_pages.py (env ключа, admin owner, session owner)

    def test_admin_sees_page(self):
        page = self.client.get("/admin/oauth-apps").get_data(as_text=True)
        self.assertIn("Яндекс Директ", page)
        self.assertIn("/oauth/yandex-provider/callback", page)

    def test_non_admin_is_forbidden(self):
        with self.client.session_transaction() as sess:
            sess["owner"] = "plain.user"
        self.assertEqual(self.client.get("/admin/oauth-apps").status_code, 403)

    def test_guest_is_redirected(self):
        self.client.get("/logout")
        response = self.client.get("/admin/oauth-apps")
        self.assertEqual(response.status_code, 302)

    def test_save_stores_secret_but_never_renders_it(self):
        response = self.client.post("/admin/oauth-apps/direct", data={
            "client_id": "cid", "secret": "top-secret", "scopes": ["direct:api"],
            "enabled": "1",
        }, follow_redirects=True)
        page = response.get_data(as_text=True)
        self.assertNotIn("top-secret", page)
        self.assertTrue(oauth_apps.configured("direct"))

    def test_bad_scope_does_not_save(self):
        response = self.client.post("/admin/oauth-apps/direct", data={
            "client_id": "cid", "secret": "s", "scopes": ["metrika:read"],
        }, follow_redirects=True)
        self.assertIn("Недопустимый scope", response.get_data(as_text=True))
        self.assertFalse(oauth_apps.configured("direct"))
```

- [ ] **Step 2: Запустить и убедиться, что падает**

Run: `.venv/bin/python -m unittest tests.test_admin_oauth_apps -v`
Expected: FAIL — 404.

- [ ] **Step 3: Реализовать**

- GET: `cabinet(current_owner(), "admin-oauth-apps", "OAuth-приложения", "admin/oauth_apps.html", apps=oauth_apps.all_apps(), allowed={s: oauth_apps.allowed_scopes(s) for s in oauth_apps.SOURCES}, callback=oauth_apps.callback_url())`.
- POST: `@admin_required`; `source` из URL; `scopes = request.form.getlist("scopes")` плюс `request.form.get("extra_scopes", "")` для audience; `secret = request.form.get("secret") or None`; `enabled = request.form.get("enabled") == "1"`. На `ValueError` — flash-ошибка через redirect с `?error=`, без сохранения. На успех `mcp.audit.log_event("oauth_app_updated", owner=current_owner(), tool="admin", outcome=source)` и redirect `?ok=1`.
- Шаблон: `page_header`, `partials/flash.html`, таблица/панель на источник, `form method="post"` с `csrf()` из `components/forms.html`, `input type="password"` для секрета с подсказкой «пусто = не менять», чекбоксы scope для источников с известным списком и textarea для audience, `callback` read-only с `onclick="this.select()"` (без нового JS).
- Ссылки «OAuth-приложения» на `/admin/users` и `/admin/system`.

- [ ] **Step 4: Прогнать тесты**

Run: `.venv/bin/python -m unittest tests.test_admin_oauth_apps tests.test_flask_app -v`
Expected: PASS.

- [ ] **Step 5: Коммит**

```bash
git add webapp/views/admin.py webapp/templates/admin/oauth_apps.html webapp/templates/admin/users.html webapp/templates/admin/system.html tests/test_admin_oauth_apps.py
git commit -m "feat: admin editor for per-source OAuth applications"
```

---

### Task 4: Вход по Яндексу — выбор аккаунта и обработка ошибок

**Files:**
- Modify: `auth/yandex.py`
- Modify: `webapp/views/auth.py`
- Test: `tests/test_login_oauth.py`

**Interfaces:**
- Produces: `authorize_url` содержит `force_confirm=yes`; callback обрабатывает `error`/`error_description`; `session["yandex_login"]` хранит реальный Яндекс-логин.

- [ ] **Step 1: Написать падающий тест**

```python
def test_login_authorize_url_forces_account_choice(self):
    url = yandex_auth.authorize_url("state-1")
    parsed = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    self.assertEqual(parsed["force_confirm"], ["yes"])

def test_login_callback_access_denied_is_explained(self):
    response = self.client.get("/auth/yandex/callback?error=access_denied&error_description=denied")
    self.assertEqual(response.status_code, 400)
    self.assertIn("доступ", response.get_data(as_text=True).lower())
```

- [ ] **Step 2: Запустить и убедиться, что падает**

Run: `.venv/bin/python -m unittest tests.test_login_oauth -v`
Expected: FAIL — нет `force_confirm`, текст «не вернул код».

- [ ] **Step 3: Реализовать**

- `auth/yandex.py::authorize_url`: `params["force_confirm"] = "yes"`.
- `webapp/views/auth.py::yandex_callback`: до проверки `code` читать `error = request.args.get("error")`; при наличии — `fail(f"Яндекс не дал доступ: {error_description or error}. Выберите аккаунт и разрешите вход.", "oauth_error", detail=f"{error}")`; `detail` проходит через `yandex_auth.log_attempt` (без токенов).
- В `finish(owner)` добавить `session["yandex_login"] = yandex_login` (передаётся из callback как `normalize_login(info["login"])`, если логин есть). Сигнатура: `finish(owner, yandex_login="")`; для пути `no_state_but_session` логин не известен и не перезаписывается.

- [ ] **Step 4: Прогнать тесты**

Run: `.venv/bin/python -m unittest tests.test_login_oauth tests.test_users -v`
Expected: PASS.

- [ ] **Step 5: Коммит**

```bash
git add auth/yandex.py webapp/views/auth.py tests/test_login_oauth.py
git commit -m "fix: force account choice on Yandex login and explain OAuth errors"
```

---

### Task 5: Привязка OAuth-подключения к владельцу сессии

**Files:**
- Modify: `webapp/views/oauth.py`
- Test: `tests/test_oauth_isolation.py`

**Interfaces:**
- Consumes: `session["yandex_login"]` из Task 4; `STORE.resolve` из `auth/store.py`.
- Produces: callback возвращает 403 при чужом логине и 502 при неизвестном логине; connection не создаётся.

- [ ] **Step 1: Написать падающий тест**

```python
def test_callback_rejects_foreign_yandex_account(self):
    state = cabinet.create_oauth_state("analytics.mais", "direct", None)
    with patch.object(yandex_provider, "exchange", return_value={"access_token": "a"}), \
         patch.object(yandex_provider, "login_for", return_value="someone-else"):
        response = self.client.get(f"/oauth/yandex-provider/callback?code=abc&state={state}")
    self.assertEqual(response.status_code, 403)
    self.assertEqual([c for c in cabinet.connections("analytics.mais")
                      if c["source"] == "direct"], [])

def test_callback_unknown_login_is_502(self):
    state = cabinet.create_oauth_state("analytics.mais", "direct", None)
    with patch.object(yandex_provider, "exchange", return_value={"access_token": "a"}), \
         patch.object(yandex_provider, "login_for", return_value="unknown"):
        response = self.client.get(f"/oauth/yandex-provider/callback?code=abc&state={state}")
    self.assertEqual(response.status_code, 502)

def test_other_owner_connection_is_forbidden(self):
    cid = cabinet.add_oauth_connection("other.owner", "direct", "client", "a", "r", "")
    with self.assertRaises(ToolError) as caught:
        STORE.resolve(cid, "analytics.mais", "direct")
    self.assertEqual(caught.exception.code, "forbidden")
```

- [ ] **Step 2: Запустить и убедиться, что падает**

Run: `.venv/bin/python -m unittest tests.test_oauth_isolation -v`
Expected: FAIL — сейчас connection создаётся для любого логина.

- [ ] **Step 3: Реализовать**

В `webapp/views/oauth.py::callback` после `login_name = yandex_provider.login_for(...)`:

```python
from auth.users import normalize_login

if login_name == "unknown":
    return render_template("public/error.html", code=502,
                           message="Яндекс не вернул логин аккаунта. Повторите подключение."), 502
expected = session.get("yandex_login") or owner
if normalize_login(expected) != normalize_login(login_name):
    return render_template("public/error.html", code=403,
                           message="Аккаунт Яндекса не совпадает с владельцем сессии."), 403
```

`normalize_login` может бросить `ValueError` на нестандартном логине: тогда 403 с тем же текстом и запись в лог без токена.

- [ ] **Step 4: Прогнать тесты**

Run: `.venv/bin/python -m unittest tests.test_oauth_isolation tests.test_connection_boundary -v`
Expected: PASS.

- [ ] **Step 5: Коммит**

```bash
git add webapp/views/oauth.py tests/test_oauth_isolation.py
git commit -m "fix: bind provider OAuth connections to the session owner"
```

---

### Task 6: Карточка пользователя для админа

**Files:**
- Modify: `webapp/views/admin.py`
- Modify: `webapp/templates/admin/users.html`
- Modify: `webapp/navigation.py`
- Create: `webapp/templates/admin/user.html`
- Test: `tests/test_admin_users.py`

**Interfaces:**
- Consumes: `user_store.list_users/get`, `STORE.connections_for`, `billing.service.current_subscription/usage_summary`, `storage.db.query_one`.
- Produces: `GET /admin/users/<owner>`; строки списка дополнены `plan`, `connections`, `last_activity`.

- [ ] **Step 1: Написать падающий тест**

```python
def test_user_detail_shows_integrations_without_secrets(self):
    owner = "detail.user"
    user_store.upsert(owner)
    cid = cabinet.add_oauth_connection(owner, "direct", "client", "access", "refresh", "")
    page = self.client.get(f"/admin/users/{owner}").get_data(as_text=True)
    self.assertIn(owner, page)
    self.assertIn("Яндекс Директ", page)
    self.assertNotIn("access", page)
    self.assertNotIn(cid, page)

def test_user_detail_unknown_is_404(self):
    self.assertEqual(self.client.get("/admin/users/nobody").status_code, 404)

def test_user_detail_non_admin_is_forbidden(self):
    with self.client.session_transaction() as sess:
        sess["owner"] = "plain.user"
    self.assertEqual(self.client.get("/admin/users/detail.user").status_code, 403)
```

- [ ] **Step 2: Запустить и убедиться, что падает**

Run: `.venv/bin/python -m unittest tests.test_admin_users -v`
Expected: FAIL — 404.

- [ ] **Step 3: Реализовать**

- `users()`: для каждой строки `user` добавить `plan = current_subscription(owner)["plan_code"]`, `connections = len(STORE.connections_for(owner))`, `last_activity = db.query_one("SELECT MAX(at) AS at FROM usage_events WHERE owner=?", (owner,))["at"]`. `page_header` показывает `Всего пользователей: N`.
- `webapp/navigation.py`: для админа добавить секцию «Администрирование» с пунктами «Пользователи» (`/admin/users`), «OAuth-приложения» (`/admin/oauth-apps`) и «Данные» (`/admin/data`) вместо одинокой ссылки «Данные». Тест: у админа в nav есть `/admin/users`, у обычного пользователя нет.
- `user_detail(owner)`: `@admin_required`; `user_store.get(owner)` или `abort(404)`; контекст `user`, `connections` (source, label, auth_type, created_at; без connection_id/token_ref), `subscription`, `usage = usage_summary(owner)`. Шаблон `admin/user.html` на `layouts/cabinet.html` с `page_header`, карточками и таблицами.
- В `users.html` добавить ссылку «Открыть» на карточку.

- [ ] **Step 4: Прогнать тесты**

Run: `.venv/bin/python -m unittest tests.test_admin_users tests.test_admin_oauth_apps tests.test_flask_app -v`
Expected: PASS.

- [ ] **Step 5: Коммит**

```bash
git add webapp/views/admin.py webapp/templates/admin/users.html webapp/navigation.py webapp/templates/admin/user.html tests/test_admin_users.py
git commit -m "feat: admin user detail with integrations and usage"
```

---

### Task 7: Документация, ADR и финальный гейт

**Files:**
- Modify: `docs/DECISIONS.md`
- Modify: `docs/SCOPE.md`
- Modify: `metrics.yaml`
- Modify: `README.md`
- Modify: `.env.example`

- [ ] **Step 1: ADR D063**

Записать: реестр `oauth_apps`, приоритет db→env→legacy, `enabled=0` = блокировка, общий callback, per-connection токены, `oauth_client_id` для refresh, `login:info` для сверки владельца, изоляция и админ-просмотр без impersonation.

- [ ] **Step 2: SCOPE/README/metrics/env**

- `docs/SCOPE.md`: раздел «OAuth-приложения» со статусами источников.
- `README.md`: переменные `YANDEX_DIRECT_CLIENT_ID/SECRET`, `YANDEX_METRICA_CLIENT_ID/SECRET`; реестр в UI; один callback.
- `metrics.yaml`: `oauth_apps_registry: true`, `oauth_apps_per_source: 4`, `oauth_callback_shared: true`, верификация через `tests.test_oauth_apps`.
- `.env.example`: добавить закомментированные `YANDEX_DIRECT_CLIENT_ID=`, `YANDEX_DIRECT_CLIENT_SECRET=`, `YANDEX_METRICA_CLIENT_ID=`, `YANDEX_METRICA_CLIENT_SECRET=` с пометкой «или задать в /admin/oauth-apps».

- [ ] **Step 3: Финальные проверки**

```bash
.venv/bin/python -m unittest discover -s tests
./.venv/bin/python scripts/build_css.py --check
./scripts/lint_css.sh
```

Expected: все тесты OK (число зафиксировать), `static/theme.css собран из слоёв`, stylelint OK.

- [ ] **Step 4: Коммит**

```bash
git add docs/DECISIONS.md docs/SCOPE.md metrics.yaml README.md .env.example
git commit -m "docs: OAuth app registry and per-user integration isolation"
```
