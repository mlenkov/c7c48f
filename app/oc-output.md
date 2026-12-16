# OAuth провайдеров — отчёт

OAuth провайдеров реализован: отдельное приложение, `state`, шифрование access/refresh, бейджи OAuth/Токен, refresh при истечении. 98 тестов зелёные.

## (а) Файлы

| Файл | Что |
|---|---|
| `auth/yandex_provider.py` | **новый**: конфиг, authorize URL, exchange, refresh, login_for |
| `storage/cabinet.py` | +`oauth_states`, `add_oauth_connection`, `update_oauth_tokens`, `oauth_tokens`, `refresh_connection_token`; `auth_type`/`expires_at` в выдаче |
| `storage/db.py` | +таблица `oauth_states`; миграция колонок `connections.auth_type`, `connections.expires_at` |
| `mcp/server.py` | `GET /oauth/yandex-provider/start`, `GET /oauth/yandex-provider/callback` |
| `ui/cabinet.py` | пикер: «Войти через Яндекс» + «Через токен»; бейдж типа подключения |
| `static/theme.css` | стили `.source-info/.source-actions` |
| `tests/test_oauth_provider.py` | **новый**: 8 тестов |
| `docs/DECISIONS.md` | D044 |

## (б) Код OAuth flow

```python
# auth/yandex_provider.py
SCOPES = ("direct:api", "metrika:read", "login:info")

def client_id():     return env("YANDEX_PROVIDER_CLIENT_ID") or secret("client_id")
def client_secret(): return env("YANDEX_PROVIDER_CLIENT_SECRET") or secret("client_secret")
def redirect_uri():  return env("YANDEX_PROVIDER_REDIRECT_URI") or f"{PUBLIC_BASE}/oauth/yandex-provider/callback"

def authorize_url(state):
    return "https://oauth.yandex.ru/authorize?" + urlencode({
        "response_type": "code", "client_id": client_id(),
        "redirect_uri": redirect_uri(), "scope": scopes(),
        "state": state, "force_confirm": "yes"})

def exchange(code):
    data = _post({"grant_type": "authorization_code", "code": code,
                  "client_id": client_id(), "client_secret": client_secret(),
                  "redirect_uri": redirect_uri()})
    if not data.get("access_token"): raise ProviderOAuthError(...)
    return data

def refresh(refresh_token):
    return _post({"grant_type": "refresh_token", "refresh_token": refresh_token,
                  "client_id": client_id(), "client_secret": client_secret()})
```

```python
# mcp/server.py
if path == "/oauth/yandex-provider/start":
    owner = session_owner(cookie) or redirect("/login")
    source = qs["source"][0]
    if source not in ("direct","metrica","wordstat"): 400
    if not yandex_provider.configured(): 503 с инструкцией
    state = cabinet.create_oauth_state(owner, source, integration_id)
    redirect(302, yandex_provider.authorize_url(state))

if path == "/oauth/yandex-provider/callback":
    state_row = cabinet.pop_oauth_state(state, owner)   # одноразовый, owner-scoped
    if not code or not state_row: 400
    data = yandex_provider.exchange(code)
    login = yandex_provider.login_for(data["access_token"])
    if state_row["integration_id"]:
        cabinet.update_oauth_tokens(id, owner, access, refresh, expires)
    else:
        cabinet.add_oauth_connection(owner, source, login, access, refresh, expires)
    redirect(303, "/integrations?connected=" + source)
```

Хранение: `token_ref = oauth-<10hex>`, в `.secrets/<ref>.enc` — `access_token`, `refresh_token`, `expires_at`, `login`. В БД только `token_ref`, `auth_type='oauth'`, `expires_at`.

## (в) SQL миграция

```sql
CREATE TABLE IF NOT EXISTS oauth_states(
  state TEXT PRIMARY KEY, owner TEXT NOT NULL, source TEXT NOT NULL,
  integration_id TEXT, created_at TEXT);
CREATE INDEX IF NOT EXISTS idx_oauth_states_owner ON oauth_states(owner);

ALTER TABLE connections ADD COLUMN auth_type TEXT DEFAULT 'manual';
ALTER TABLE connections ADD COLUMN expires_at TEXT DEFAULT '';
```

Миграция идемпотентная: `PRAGMA table_info` → `ALTER` только если колонки нет.

## (г) Примеры вызовов

```
GET /oauth/yandex-provider/start?source=direct
→ 302 https://oauth.yandex.ru/authorize?response_type=code
      &client_id=0b6f09…73ff
      &redirect_uri=https%3A%2F%2Focs-vps.tailde2bf2.ts.net%2Foauth%2Fyandex-provider%2Fcallback
      &scope=direct%3Aapi+metrika%3Aread+login%3Ainfo
      &state=<32> &force_confirm=yes

GET /oauth/yandex-provider/callback?code=…&state=…
→ 303 /integrations?connected=direct

GET /oauth/yandex-provider/start?source=callibri   → 400 (OAuth только для Яндекса)
GET /oauth/yandex-provider/start (без cookie)      → 301 /login
GET /oauth/yandex-provider/callback?state=forged   → 400
```

## (д) Тесты

```
Ran 98 tests in 8.427s
OK
```

Добавлены 8 тестов:
1. `authorize_url` содержит client_id, scope, state, response_type.
2. `/start` → 302 на `oauth.yandex.ru`, state создаётся в БД.
3. `/start` без сессии → 301 `/login`.
4. `/start?source=callibri` → 400.
5. callback с моком exchange создаёт OAuth-подключение, токены расшифровываются, в файле нет plaintext, редирект `/integrations?connected=metrica`.
6. callback с чужим state → 400.
7. refresh обновляет access/refresh и `expires_at`.
8. страница интеграций содержит кнопку OAuth и бейдж «OAuth».

## (е) Чек-лист

| # | Пункт | Статус |
|---|---|---|
| 1 | `/oauth/yandex-provider/start?source=direct` → 302 на Яндекс | ✅ проверено локально и на публичном хосте |
| 2 | callback → обмен кода → сохранение → `/integrations` | ✅ моки exchange/login; редирект 303 |
| 3 | Бейдж «OAuth» в списке | ✅ + кнопка «Войти через Яндекс» в пикере |
| 4 | Refresh при истечении | ✅ `refresh_connection_token`, вызывается в `verify_connection` |
| 5 | Manual mode работает | ✅ формы «Через токен» без изменений |
| 6 | Тесты | ✅ 98 (90 + 8) |

## Отклонения

1. **Scope Метрики — `metrika:read`**, а не `metrica:read` из брифа: у Яндекса scope называется с «k». Переопределяется `YANDEX_PROVIDER_SCOPES`, если приложение требует другой набор.
2. **Живой consent не проходился.** Callback проверен моками; реальный обмен кода не выполнялся, чтобы не выдавать приложению доступ к вашему Директу без явного согласия. Для production нужно убедиться, что redirect URI `https://ocs-vps.tailde2bf2.ts.net/oauth/yandex-provider/callback` добавлен в приложение `0b6f09…73ff` в консоли Яндекс OAuth.
3. **Fallback на manual** остаётся основным путём: при отсутствии `YANDEX_PROVIDER_CLIENT_ID/SECRET` `GET /start` отдаёт 503 с инструкцией, формы «Через токен» работают.
4. **Refresh не встроен в live-адаптеры провайдеров** (Direct/Metrica/Wordstat): функция есть и вызывается при «Проверить доступ», но фонового обновления перед каждым MCP-вызовом нет — это следующий шаг.
5. **`state` хранится в БД**, а не в cookie-сессии: переживает рестарт, одноразовый, привязан к owner.
6. **Wordstat** использует тот же Яндекс-токен и тот же OAuth-flow; отдельного приложения нет.
7. **Callibri** — только manual, как и договаривались.
