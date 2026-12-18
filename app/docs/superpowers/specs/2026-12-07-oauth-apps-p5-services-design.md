# OAuth-приложения по источникам, изоляция интеграций и P5-сервисы Яндекса

Дата: 2026-12-07. Статус: на утверждении.

## Зачем

Сейчас Direct и Metrica подключаются через одно OAuth-приложение
(`YANDEX_PROVIDER_CLIENT_ID/SECRET`) с общим scope `direct:api metrika:read login:info`.
Пользователь не видит выбора аккаунта при повторном входе, а при подключении
провайдера можно привязать чужой Яндекс-аккаунт к своему owner. Нужно:

- своё OAuth-приложение (client_id/secret/scope) на каждый источник, общий callback;
- реестр приложений в SQLite с админ-редактором;
- починить вход и показывать выбор аккаунта;
- каждая интеграция принадлежит пользователю; админы видят, но не действуют от его имени;
- страница пользователей для админа;
- открыть P5: Яндекс Диск (включая Документы/Таблицы как файлы) и Яндекс Аудитории.

## Цели

- `oauth_apps` в SQLite: `source`, `client_id`, зашифрованный секрет, scopes,
  `redirect_uri`, `enabled`, аудит-поля.
- Админ-страница `/admin/oauth-apps`: просмотр, добавление/замена секрета, выбор scopes,
  включение/выключение, показ callback URL и статуса «настроено/не настроено».
- `auth/oauth_apps.py` как единственный поставщик client_id/secret/scope по source.
- Callback один: `…/oauth/yandex-provider/callback`; `state` уже хранит source.
- Токены по-прежнему per-connection, не per-app.
- Вход через Яндекс: `force_confirm=yes`, обработка `error` из callback.
- OAuth-подключение отклоняется, если Яндекс-логин не совпадает с owner сессии.
- `/admin/users/<owner>`: read-only карточка интеграций, подписки и usage.
- P5-источники `disk` и `audience` в фасаде, каталоге, реестре провайдеров и документации.
- Каждый новый источник получает ADR.

## Не-цели

- API к содержимому `docs.yandex.ru`/`tables.yandex.ru`: по решению владельца
  Документы/Таблицы = файлы на Диске.
- OAuth для Wordstat (официальный путь — Yandex Cloud Search API с API-ключом
  и folder ID) и для Callibri (manual-токен).
- Импersonation: админ не получает токен пользователя и не выполняет действия от его имени.
- Seats/команды, биллинговые изменения, UI-редизайн.
- Запись в Аудитории; в этой волне только чтение.

## Ограничения

- Публичный фасад остаётся ровно из 4 MCP-инструментов.
- AGENTS.md: только разрешённые источники; новые источники — P5 с ADR.
- Секреты только в `.env`/`.secrets` или в зашифрованном виде; никогда в HTML, логах, MCP-ответах.
- `connection_id` — непрозрачная граница; числовые ID провайдера наружу не выдаются.
- Python stdlib + Flask, unittest; без новых зависимостей.
- Документация для людей — русский; идентификаторы — английский.

## Подходы и выбор

- **A. Шифрованные файлы per-source + код-реестр.** Меньше кода, секреты рядом с
  текущими, но редактирование только через файлы/SSH.
- **B. SQLite-реестр + админ-редактор. ВЫБРАН владельцем.** Единый источник для
  приложений и scopes, управление через UI, естественно расширяется при росте P5.
  Цена: новая админ-поверхность и код шифрования секрета в БД.
- **C. Только env на source.** Быстро, но плохая эксплуатация и нет статуса в UI.

Реестр B хранит **шифротекст** секрета (Fernet, тот же ключ `MAIS_MCP_TOKEN_ENCRYPTION_KEY`,
что у `SecretStore`), а не открытый секрет. Env остаётся fallback для совместимости.

## Фактические OAuth-приложения (OBSERVED)

| Источник | Приложение | client_id | Тип / платформа | Scope на 2026-12-07 |
|---|---|---|---|---|
| Direct (owner, одобрено) | `yandex-direct-api` (бывш. `mais-mcp-local`) | `0b6f093960b249de9c09eaeb93df73ff` | API-приложение, без Web | `direct:api`, `cloud_api:docs.write`, `metrika:read` |
| Direct (пользователи) | `yandex-direct` | `7c3651609fae4b4dafc16ec71f1ec55e` | Пользовательское, Web | `login:info`, `direct:api` |
| Metrica | `yandex-metrika` | `62c8bf8e5a5648ed80261e8941eaa317` | Пользовательское, Web | `login:info`, `metrika:read` |
| Disk | `yandex-disk` | `d7709b69172d411f9ca0582e5f873adb` | Пользовательское, Web | `login:info`, `cloud_api:disk.read/write/info` |
| Audience | `yandex-audience` | `a2d53c6392224c4fb6272a1c16bcd5c1` | Пользовательское, Web | `login:info`, `audience:read` |
| Вход | `mais-mcp-login` | хранится в `.secrets/yandex-login-app.enc` | Пользовательское, Web | `login:email`, `login:info` |

Все три Web-приложения зарегистрированы с общим callback
`https://ocs-vps.tailde2bf2.ts.net/oauth/yandex-provider/callback` (2026-12-07).

**Direct: два приложения.** `yandex-direct-api` (`0b6f…`) создан как приложение
«Для доступа к API»: у него нет Web-платформы, Redirect URI зафиксирован
`https://oauth.yandex.ru/verification_code`, а группа прав `login` недоступна. Оно остаётся
owner-каналом с уже одобренным доступом к Direct API. Для пользователей создано
`yandex-direct` (`7c36…`) с Web-платформой, общим callback и правами `login:info`,
`direct:api`. Ограничение: доступ к Direct API привязан к ClientID, поэтому для нового
приложения нужна отдельная заявка в Директе; до её одобрения вызовы Direct могут отвечать
error 58. OAuth-согласие при этом проходит.

Секреты приложений хранятся только в `.secrets/*.enc` или в зашифрованном реестре
(не в git и не открытым текстом). client_id публичен и может храниться в реестре.

## Решения владельца

1. У каждого источника своё OAuth-приложение: свой client_id/secret и scope;
   callback общий; токены per-connection.
2. Интеграции принадлежат пользователю; другие пользователи не видят их и не могут
   использовать; админы видят, но не действуют от имени.
3. Админам нужна страница пользователей.
4. Вход починить; Direct/Metrica развести по отдельным приложениям.
5. P5 открыть: Диск и Аудитории; Документы/Таблицы — как файлы на Диске.

## Дизайн

### 1. Модель данных

Новая таблица в `storage/db.py` (`SCHEMA`, миграция идемпотентна):

```sql
CREATE TABLE IF NOT EXISTS oauth_apps(
  source TEXT PRIMARY KEY,
  client_id TEXT NOT NULL DEFAULT '',
  secret_enc TEXT NOT NULL DEFAULT '',
  scopes TEXT NOT NULL DEFAULT '',
  enabled INTEGER NOT NULL DEFAULT 1,
  updated_at TEXT NOT NULL DEFAULT '',
  updated_by TEXT NOT NULL DEFAULT ''
);
```

- `secret_enc` — Fernet-токен, полученный через общий helper из `auth/secrets.py`
  (добавить `encrypt_value(key, value)` / `decrypt_value(key, token)`; `SecretStore`
  переиспользует их внутри). Плоский секрет не пишется ни в БД, ни в audit, ни в логи.
- Redirect URI не редактируется: он вычисляется из `MAIS_MCP_PUBLIC_BASE`
  (deployment-override — env `YANDEX_PROVIDER_REDIRECT_URI`) и показывается в UI
  только для копирования. Один callback на все приложения.
- `enabled=0` — жёсткая блокировка: env-fallback не применяется, статус «выключено».
  Админ, выключивший приложение, рассчитывает, что оно выключено.
- `updated_by` — owner администратора; в audit-событие пишется только `source` и набор
  изменённых полей (`client_id`, `scopes`, `enabled`, `secret: set|kept`).

### 2. Реестр приложений

Новый `auth/oauth_apps.py`:

```python
SOURCES = ("direct", "metrica", "disk", "audience")   # OAuth-источники
def get(source: str) -> dict            # {source, client_id, client_secret, scopes, enabled, origin}
def save(source, *, client_id, secret=None, scopes, redirect_uri="", enabled=True, updated_by="") -> dict
def configured(source: str) -> bool
def callback_url() -> str               # {MAIS_MCP_PUBLIC_BASE}/oauth/yandex-provider/callback
def allowed_scopes(source: str) -> list[str]
```

Приоритет `get`: строка реестра (если есть) → env `YANDEX_<SOURCE>_CLIENT_ID/SECRET`
→ legacy `YANDEX_PROVIDER_CLIENT_ID/SECRET` (только direct/metrica) → не настроено.
Если строка есть и `enabled=0`, результата нет: `origin="disabled"`.
`origin` = `db | env | legacy | disabled | none` для честного отображения в админке.

Scope по умолчанию (`allowed_scopes`):

| source | scope |
|---|---|
| direct | `direct:api` (API-приложение не может запросить `login`) |
| metrica | `metrika:read`, `login:info`* |
| disk | `cloud_api:disk.read`, `cloud_api:disk.write`, `cloud_api:disk.info`, `login:info`* |
| audience | `audience:read`, `login:info`* |

\* `login:info` нужен, чтобы сверить Яндекс-логин, выбранный на экране согласия,
с владельцем сессии (изоляция интеграций). Это доступ к личности, не к данным сервиса.
Решение владельца (2026-12-07): включать `login:info` во все провайдерские приложения.

Для `audience` поле scopes свободное с предупреждением «сверить с правами приложения»;
для остальных — чекбоксы известных scope. Scope не может быть пустым для OAuth-источника.

`auth/yandex_provider.py` перестаёт знать про один client_id: `authorize_url(source, state)`,
`exchange(code, source)`, `refresh(refresh_token, source)`, `login_for(token)` без изменений.
Вызовы из `webapp/views/oauth.py` передают `row["source"]`; state одноразовый, source
читается из БД, а не из query.

Wordstat и Callibri в реестре помечаются «OAuth не требуется» (Cloud API key / manual token),
строк для них нет.

### 3. Админ-редактор

`GET/POST /admin/oauth-apps` в `webapp/views/admin.py`, шаблон
`webapp/templates/admin/oauth_apps.html`, `@admin_required`, CSRF через существующий
`csrf()` из `components/forms.html`.

Страница: таблица источников (direct, metrica, disk, audience) со статусом
`настроено/из env/не настроено`, callback URL с кнопкой «Скопировать» (без JS, select-all),
форма на источник: client_id, секрет (password, пустое = сохранить текущий), чекбоксы scope,
`enabled`, кнопка «Сохранить». Секрет никогда не выводится обратно.

Ссылки: с `/admin/system` и `/admin/users`; обратно на `/admin/users`.

### 4. Вход через Яндекс

`auth/yandex.py::authorize_url` добавляет `force_confirm=yes` (документированный параметр,
который заставляет Яндекс показать согласие и выбрать аккаунт) и опционально `login_hint`.
Callback (`webapp/views/auth.py`) обрабатывает `error`/`error_description` из query:
понятная страница 400 вместо «не вернул код»; код ошибки логируется без токенов.
Тест: URL содержит `force_confirm=yes`; ошибка `access_denied` даёт 400 с текстом.

Приложение входа (`mais-mcp-login`) остаётся отдельным от провайдерских приложений:
это вход в продукт, а не доступ к API источника.

### 5. Изоляция интеграций

- `webapp/views/oauth.py::callback`: после `login_for` нормализовать логин и сравнить
  с `session["yandex_login"]`, а при его отсутствии — с owner сессии.
  `yandex_login` кладётся при входе из ответа `/info` (реальный логин, не mapped owner),
  поэтому dev-override `MAIS_MCP_YANDEX_OWNER` не ломает проверку.
  Несовпадение → 403 «Аккаунт Яндекса не совпадает с владельцем сессии»,
  state уже израсходован, connection не создаётся. Тест на чужой логин.
- Если `/info` не ответил логином (`unknown`), это не доказательство чужого аккаунта:
  возвращаем 502 с просьбой повторить, connection не создаём.
- MCP-граница уже owner-scoped (`STORE.resolve`, `list_integrations`); добавить
  регрессионный тест: чужой `connection_id` → `forbidden`, в `list_integrations`
  чужое подключение отсутствует.
- Админ не получает API для действий от имени пользователя. Кабинет админа по-прежнему
  показывает только его собственные подключения.

### 6. Страница пользователей

`GET /admin/users` расширяется таблицей: логин, почта, роль, статус, тариф, число
подключений, последняя активность, ссылка «Открыть». Новый
`GET /admin/users/<owner>` (только админ): карточки «Интеграции» (источник, label,
статус, дата создания; без `connection_id`, токенов и секретов), «Подписка» (план,
статус, период), «Usage за 30 дней» (units, вызовы по источникам). Read-only.

Данные: `user_store.list_users`, `STORE.connections_for(owner)`,
`billing.service.current_subscription`, агрегат `usage_events` (переиспользовать
`billing.service.usage_summary`). Неизвестный owner → 404.

### 7. P5-источники

Скоуп P5 открывается решением владельца; каждый источник получает ADR.

**Яндекс Диск (`disk`)** — `providers/yandex/disk.py`, API `https://cloud-api.yandex.net/v1/disk`,
заголовок `Authorization: OAuth <token>`:
- `disk.files.list` (path, limit, offset) — read, 1 unit;
- `disk.files.metadata` (path) — read, 1 unit;
- `disk.files.read_text` (path, max_bytes ≤ 1 MiB) — read, 2 units; бинарные файлы
  отклоняются `invalid_input`, содержимое помечается `content_trust: untrusted`;
- `disk.files.download_url` (path) и `disk.files.upload_url` (path, overwrite) —
  read/write: возвращают короткоживущую pre-signed ссылку Диска, а не бинарное
  содержимое. URL помечается `content_trust: untrusted` и ограничением «это capability,
  не храните его». Так Документы и Таблицы (`docx`/`xlsx`) передаются как файлы.
- `disk.files.mkdir` (path) и `disk.files.upload_text` (path, text ≤ 1 MiB) —
  write, 5 units, только через `prepare`/`execute`, при `write_enabled`.
- Ошибки 401 → `reauth_required`, 403 → `forbidden`, 404 → `not_found`, 429 → `quota_exceeded`
  с `retry_after`, 5xx → `provider_error` (общий `map_http_error`).
- Connection: `requires_connection=true`, `account_ref` = логин Диска (получать из
  `disk.files.list` root? UNKNOWN: если API не отдаёт логин, account_ref = label подключения).

**Яндекс Аудитории (`audience`)** — `providers/yandex/audience.py`,
API `https://api-audience.yandex.ru`, `Authorization: OAuth <token>`:
- `audience.segments.list` (limit, offset) — read, 1 unit;
- `audience.segments.get` (segment_id) — read, 1 unit;
- `audience.accounts.list` — read, 1 unit.
Только чтение в этой волне; создание/удаление сегментов — отдельная волна после
подтверждения точных endpoint'ов. Параметры и формат ответа снимаются в task research
по официальной документации; неизвестное → `provider_unsupported`, не выдумывать.

Оба источника:
- `catalog/actions/*.json` с `source`, `modes`, `input_schema`, error-кодами, evidence;
- `providers/registry.py`: `backend_for`/`method_for` для `disk`/`audience`;
- `mais_mcp/handlers.py::INTEGRATIONS`: `("disk", "Yandex Disk", "Файлы, документы и таблицы на Диске", True)`,
  `("audience", "Yandex Audience", "Сегменты и аккаунты Аудиторий", True)`;
- `billing/units.py`: units по таблице выше;
- фикстуры для backend `fixture` + live-тесты с подменой `urlopen`;
- `docs/research/yandex-apis.md`, `docs/SCOPE.md`, `docs/live-readiness.md`, `metrics.yaml`
  (`included_sources: 6`).

`included_sources` в `list_integrations` станет 6 (direct, metrica, wordstat, callibri, disk, audience).

### 8. Переиспользование существующего (вместо новых сущностей)

- Flask/`csrf` из `webapp/extensions.py`; формы с `csrf()` из `components/forms.html`.
- `admin_required`/`login_required`/`current_owner` из `webapp/security.py`.
- `cabinet()`-обёртка, `layouts/cabinet.html`, `components/ui.html` (`page_header`, `badge`,
  `card`), `partials/flash.html`, существующие классы `table`, `panel`, `form-*`.
- `storage.db.execute/query_one/query`, `TemporaryDatabaseTest`.
- `auth.secrets.SecretStore` и его Fernet-ключ.
- `providers.yandex.common.request_json`, `ProviderError`, `map_http_error`, `redact`.
- `billing.service.usage_summary`, `current_subscription` для админ-карточки.
- `auth.admins` для проверки роли.

### 9. Тесты

- `tests/test_oauth_apps.py`: get/save/приоритет db→env→legacy, шифрование секрета
  (в БД нет плейнтекста), scope-валидация, disabled.
- `tests/test_admin_oauth_apps.py`: admin 200, non-admin 403, guest 302, секрет не в HTML,
  сохранение/смена секрета, audit без секрета.
- `tests/test_login_oauth.py`: `force_confirm`, обработка `error`.
- `tests/test_oauth_isolation.py`: чужой Yandex-логин → 403, чужой connection_id → forbidden.
- `tests/test_admin_users.py`: список и карточка, 403/404, отсутствие токенов/connection_id.
- `tests/test_disk_live.py`, `tests/test_audience_live.py`: транспорт, типы ошибок,
  write-гейты, курсоры, отсутствие секретов.
- Полный suite + `build_css.py --check` + `lint_css.sh`.

### 10. Миграция и rollout

- Таблица создаётся `CREATE IF NOT EXISTS` при старте; пустая = используется env.
- Админ вводит приложения в UI; env можно оставить как fallback.
- Billing-флаг не меняется. `MAIS_MCP_BILLING_ENABLED` не влияет на реестр.
- Токены per-connection. В `connections` добавляется `oauth_client_id` (публичный
  идентификатор приложения, которым был выдан токен; не секрет). Refresh использует
  его, пока приложение резолвится; после смены приложения может потребоваться один
  reconnect → `reauth_required` с понятным сообщением. Это честно документируется:
  «старые подключения работают, пока их приложение доступно».
- `docs/DECISIONS.md`: D063 — реестр OAuth-приложений и per-source scope;
  D064 — Яндекс Диск; D065 — Яндекс Аудитории.
- `docs/SCOPE.md`, `metrics.yaml`, `README.md`, `docs/preview.md` обновляются.

## Что оставляется билдеру

- Точные имена scope Аудиторий и endpoint'ы сегментов снять из официальной документации
  в task research; неизвестное не выдумывать.
- Точная схема ответа Disk API для логина аккаунта; если логина нет — account_ref = label.
- Порядок ADR и точные формулировки.
- Разбиение на задачи и выбор моделей/субагентов в плане.

## Открытые вопросы

Нет. Документы/Таблицы решены как файлы на Диске; Wordstat и Callibri остаются
не-OAuth источниками; `login:info` включён во все провайдерские приложения.
