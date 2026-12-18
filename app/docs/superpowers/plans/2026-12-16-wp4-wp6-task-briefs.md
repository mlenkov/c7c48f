# WP-4 / WP-5 / WP-6 / WP-B — детальные task-брифы

Дата: 2026-12-16  
Статус: draft-for-execution (развёрнуто из финализированного плана 2026-12-16)  
Формат: цель → файлы → шаги → негативные тесты → детерминированный гейт → флаг/откат → evidence.

Общие правила (наследуются из плана): 1 бриф = 1 PR (`feat/T-x.y-*`), DECISIONS-запись обязательна, негативные тесты сначала красные на parent-коммите, метрики считаются из evidence, статусы только `done / not_done / confirmed_unavailable`.

---

## WP-4 lite. Надёжность (ADR-11, A9)

Цель волны: не блокируя запуск нагрузочным перфекционизмом, снять очевидные эксплуатационные риски (сетевые вызовы без политики, отсутствие backup/restore-пруфа, отсутствие smoke под конкуренцией, отсутствие watchdog). Полный 300-user гейт — **pre-sales milestone** (отдельный бриф WP-4-full, не стартует без триггера).

### T-4.1 «HTTP-клиент провайдеров: httpx + retry/backoff»

**Цель:** единая политика таймаутов/ретраев/лимитов для исходящих вызовов провайдеров; убрать разброс urllib-поведения.  
**Файлы:** `providers/yandex/common.py`, `providers/callibri/*`, `providers/max/*`, `providers/xmlriver/*` (если backend не dormant-hidden; см. ADR-06), `pyproject.toml` (httpx), новый `providers/http_client.py` (или эквивалент), тесты `tests/test_*provider*`, `tests/test_http_client.py`.  
**Шаги:**
- Ввести общий HTTP wrapper (httpx.Client/limits) с явными timeout(connect/read/write/pool), max_connections, retry policy.
- Retry только для безопасных/idempotent GET/READ и для явно безопасных транспортных сбоев (connect/DNS/429/502/503/504) с exponential backoff + jitter; уважать `Retry-After`.
- Для POST/submit операций retry запрещён по умолчанию, кроме случаев с доказанной идемпотентностью (зафиксировать таблицей в DECISIONS).
- Сохранять текущую классификацию ошибок (`provider_error`/`timeout`/`rate_limit`) и request-state контракт (см. T-1.5).
- Логировать attempt, source, action, latency_ms, status_class без секретов.

**Негативные тесты (красные на старом коде):**
1. Mock 429 + `Retry-After: 1` на read-действии → выполняется повтор после ожидания, итог успех; мутация «не уважать Retry-After/не ретраить» падает.
2. Mock timeout на non-idempotent submit → ровно 1 исходящий запрос, ошибка `unknown/sent` (не silent retry).
3. Mock sequence 502,502,200 на read → успех на 3-й попытке; счётчик attempts == 3.
4. Фейковый токен в заголовке/URL не попадает в логи/exception (регрессия T-1.5).

**Гейт:** все provider contract tests зелёные; новый тестовый набор retry-policy зелёный; в коде провайдеров нет прямых `urllib.request.urlopen` вне обоснованного wrapper (grep gate).  
**Флаг/откат:** `MAIS_MCP_HTTP_RETRY=0` аварийно отключает retry (timeouts остаются). Откат — revert PR.  
**Evidence:** diff, лог тестов с attempt-count/timings, grep-результат по urllib.

### T-4.2 «SQLite backup: Litestream + restore drill»

**Цель:** доказуемо восстанавливаемая БД.  
**Файлы:** `deploy/` (litestream config/unit), `docs/runbook.md`, `scripts/backup_restore_drill.py` (или shell-скрипт), CI/ops notes (не секреты), `.env.example` только имена переменных.  
**Шаги:**
- Добавить Litestream конфиг для `MAIS_MCP_DB_PATH` (WAL mode уже включён) с pin версии, включающей фикс silent-replication failure (версию зафиксировать в DECISIONS).
- Systemd unit/инструкция для Litestream; секреты только через env/secret store, не в репо.
- Скрипт restore-drill: восстановить БД в temp path, выполнить `PRAGMA integrity_check`, проверить наличие ключевых таблиц и `schema_migrations`, посчитать контрольные counts (users/connections/usage_events) на тестовой копии.
- Документировать RPO/RTO ожидания для текущего объёма (малый VPS).

**Негативные тесты:**
1. Restore-drill на “битой”/неполной копии → non-zero exit (мутация «всегда success» падает).
2. Integrity check failure в тестовом harness → drill fail.
3. Конфиг без обязательного DSN/credentials в prod-mode → явный fail-fast (не тихий no-backup).

**Гейт:** restore-drill выполнен на копии текущей схемы и задокументирован; `PRAGMA integrity_check=ok`.  
**Флаг/откат:** backup можно выключить только явным флагом `MAIS_MCP_BACKUP_ENABLED=0` (default on в prod). Откат — stop litestream unit, restore из последней валидной копии.  
**Evidence:** лог restore-drill, вывод `integrity_check`, версия Litestream, скрин/лог systemd статуса (без секретов).

### T-4.3 «Smoke 30 concurrent + watchdog/MemoryMax»

**Цель:** подтвердить базовую конкурентную живучесть под малой нагрузкой и защиту от OOM.  
**Файлы:** `scripts/load_smoke.py` (или существующий `scripts/load_test_direct.py` адаптировать), `deploy/systemd` units, `docs/runbook.md`, `tests/test_concurrency_smoke.py` (локальный детерминированный).  
**Шаги:**
- Детерминированный smoke: 30 параллельных `tools/list` + 10 параллельных `execute_action` read на mock/fixture backend; проверить отсутствие 5xx/утечек соединений/дедлоков.
- Отдельный live-smoke профиль (ручной, не CI) для Direct/Metrica/Callibri с rate-limit safe параметрами.
- Systemd: `MemoryMax`, `Restart=on-failure`, `RestartSec`, watchdog (если применимо), раздельные лимиты для web и mcp процессов (после T-2.1).
- Зафиксировать pre-sales гейт: “300 concurrent” не закрывается этой задачей.

**Негативные тесты:**
1. Искусственная задержка провайдера + 30 concurrent запросов → нет deadlock, все запросы завершаются (success или ожидаемая ошибка), пул соединений не растёт бесконтрольно.
2. Smoke-скрипт возвращает non-zero при любом 5xx/traceback.
3. Конкурентный burst сверх rate-limit → предсказуемые `rate_limited` ответы, не 500.

**Гейт:** локальный smoke 30 concurrent зелёный; live-smoke отчёт по доступным источникам с evidence; systemd unit’ы проходят `systemd-analyze verify` (где доступно).  
**Флаг/откат:** `MAIS_MCP_LOAD_SMOKE_CONCURRENCY` параметризует запуск.  
**Evidence:** CSV/JSON отчёт smoke (latency p50/p95, error rate), логи systemd, вывод verify.

### T-4.4 «Pre-sales WP-4-full (capacity gate, deferred)»

**Цель:** закрыть обещание “300 пользователей”.  
**Триггер старта:** перед продажами/публичным onboarding >30 активных пользователей.  
**Состав (развернуть отдельным брифом при триггере):** профилирование MCP+Flask под 300 concurrent, PostgreSQL migration decision point, отдельный worker/queue для долгих отчётов, SLO/алерты, soak test 60 мин, rollback план.  
**Гейт:** не блокирует WP-5/W1 pilot.  
**Evidence:** load-report, ресурсные графики, decision record.

---

## WP-5. Онбординг, токены, VK Ads read-only (ADR-07/09)

Цель волны: “подключи за 5 минут” для реальных клиентов и безопасная делегация агенту; первая новая интеграция (VK Ads) read-only как проверка архитектуры T-3.2.

### T-5.1 «Self-connect UX + docs: 5 минут до первого вызова»

**Цель:** пользователь сам подключает свой Яндекс-аккаунт и получает рабочий MCP-конфиг без ручной магии.  
**Файлы:** `webapp/views/cabinet.py`, `webapp/templates/cabinet/integrations*.html`, `webapp/templates/public/docs*.html` / docs pages, `app/docs/connecting-agents.md`, `app/docs/PLAYBOOKS.md`, `app/docs/SMOKE.md`, новые сниппеты конфигов (Claude/Cursor/OpenCode) в docs/static.  
**Шаги:**
- Явно развести UX по источникам: где browser OAuth (web redirect), где code-flow/токен-flow (Direct сейчас) и почему; убрать ложное ожидание “Войти через Яндекс” там, где flow иной (связь с ADR-06/текущим кодом).
- Добавить “Проверить подключение” (safe read probe) после connect для каждого источника.
- Страница/блок “Подключить за 5 минут”: создать токен → скопировать конфиг → вставить в клиент → вызвать `list_integrations`.
- Конфиги для Claude Desktop/Cursor/OpenCode (актуальные форматы) + troubleshooting (401/403/rate limit/connection_required).
- Для Direct явно указать ограничение и рабочий путь (code flow / agency constraints), без обещания browser OAuth если не реализован.

**Негативные тесты:**
1. Шаблон/контрактный тест: для источника с `web_redirect=false` UI не рендерит кнопку/текст “Войти через Яндекс” как browser OAuth.
2. Док-сниппет тест (snapshot/contains): конфиги содержат корректный endpoint `/mcp`, auth header форму, не содержат реальных токенов/секретов.
3. “Проверить подключение” для отсутствующего connection_id → предсказуемая ошибка, не 500.

**Гейт:** ручной smoke по чеклисту “новый пользователь” проходит за ≤5 минут на staging; скриншоты/видео evidence; docs и UI согласованы.  
**Флаг/откат:** UI-флаг `MAIS_MCP_UI_SELF_CONNECT_V2=1` (если нужен поэтапный rollout).  
**Evidence:** скриншоты, smoke checklist, diff шаблонов/docs.

### T-5.2 «Scoped agent tokens (read-only default, TTL, revoke)»

**Цель:** безопасная делегация агентству/оператору без расшаривания connection.  
**Файлы:** `auth/api_tokens.py`, `storage/db.py/migrations` (scope/expires_at/readonly fields), `webapp/views/cabinet.py`/`views/api.py`, `webapp/templates/cabinet/*token*`, `mcp/protocol.py` или middleware (enforce scope), `tests/test_api_tokens*.py`, `tests/test_token_scopes.py`.  
**Шаги:**
- Расширить модель токена: `scope` (`read_only`/`read_write`), `expires_at` (обязателен для новых токенов, кроме явно помеченного legacy admin case), `label`, `last_used_at`, `revoked_at`.
- Default при создании в UI/API — `read_only` + срок (например 30 дней) с явным выбором.
- Enforcement: read_only токен не может вызвать `execute_action` с mode, приводящим к change/execute/write-классу (по action kind/mode), даже если action запрошен.
- Кабинет: список токенов, маска, срок, последнее использование, отзыв одним действием.
- Старые токены: пометить как legacy, не ломать; миграция с безопасным default.

**Негативные тесты:**
1. Read-only token + `execute_action` write/change mode → `forbidden`/`scope_denied` до провайдера (мутация «не проверять scope» падает).
2. Истёкший токен → 401/invalid token; отозванный токен → 401.
3. Создание токена без срока в UI/API по умолчанию невозможно (если политика обязательного срока включена).
4. Token scope не расширяется через параметр запроса.

**Гейт:** тесты scopes/expiry/revoke зелёные; существующие read-сценарии работают; migration на копии БД проходит.  
**Флаг/откат:** `MAIS_MCP_ENFORCE_TOKEN_SCOPES=1` (включать после миграции). Откат — флаг off (только read-only enforcement), данные не теряются.  
**Evidence:** тест-лог, migration log, скрин кабинета токенов.

### T-5.3 «Per-source status/SLO page + diagnostics»

**Цель:** прозрачный статус интеграций и быстрый self-diagnosis.  
**Файлы:** `webapp/views/public.py` или `cabinet.py`, `storage/*` (агрегаты health), `mcp/telemetry_health.py`, шаблон status page, `docs/SMOKE.md`.  
**Шаги:**
- Публичная/кабинетная страница статуса: источник, backend mode (live/fixture/disabled), последнее успешное read, последний error class, состояние OAuth/config.
- Не раскрывать секреты, owner-specific данные, account IDs.
- Health агрегируется из telemetry/audit событий (ограниченное окно).

**Негативные тесты:**
1. Страница не содержит токенов/секретов/connection_id чужих owners (snapshot + запретные паттерны).
2. При отсутствии данных показывает `unknown/not_checked`, не “ok”.
3. Ошибка провайдера отражается как degraded/error после события.

**Гейт:** UI рендерится; тесты на redaction/статусы зелёные.  
**Флаг/откат:** `MAIS_MCP_STATUS_PAGE=1`.  
**Evidence:** скрин, тест-лог.

### T-5.4 «VK Ads read-only интеграция (первая новая)»

**Цель:** добавить VK Ads (read-only) без правок core handlers, подтверждая T-3.2 канарейку.  
**Файлы:** `integrations/manifests/vk_ads.json` (новый), `catalog/actions/vk_ads.*.json`, `providers/vk_ads/*` (новый), `providers/registry.py` (только если T-3.2 ещё не выполнен; целевое состояние — без ручного хардкода), `auth/*` (OAuth/app config если нужен), `tests/test_vk_ads_*`, docs.  
**Шаги:**
- Спроектировать по `integration-standard.md`: auth model, minimal read набор (кампании, объявления/группы если доступны, статистика, справочники аккаунта) — 10–15 action cards.
- Только read-only; никаких write/delete.
- Манифест + каталог + адаптер + контрактные тесты + mock provider tests.
- Credential/OAuth хранение через существующий SecretStore/OAuth apps механизм.
- Док “как подключить VK Ads”.

**Негативные тесты:**
1. Канарейка архитектуры: diff не трогает `mais_mcp/handlers.py` бизнес-логику (допускается только реестр/генерация если T-3.2 не завершён; фиксировать в PR). Мутация “добавить специальный if source=='vk_ads' в handlers” — отклоняется ревью-гейтом.
2. Любая write/delete action id в vk_ads каталоге → fail валидации каталога (политика read-only волны).
3. Contract tests: schema/required fields/unknown fields/normalised errors.
4. Owner isolation: чужой connection_id → отказ до запроса к VK API.

**Гейт:** `list_integrations` показывает vk_ads (при включённом флаге), `search_actions/get_action_knowledge/execute_action(read)` проходят на mock; live smoke — `confirmed_unavailable` если нет тестового доступа, либо `done` с evidence.  
**Флаг/откат:** `MAIS_MCP_VK_ADS_ENABLED=0` по умолчанию до завершения smoke.  
**Evidence:** каталог cards, mock test log, live smoke evidence/статус, скрин UI.

### T-5.5 «Direct connect: решение UX/flow (code-flow truthfulness)»

**Цель:** убрать несоответствие ожидания “browser OAuth” и фактического code-flow.  
**Файлы:** `webapp/views/cabinet.py`, `webapp/views/oauth.py`, `webapp/templates/cabinet/integrations.html`, `auth/yandex_provider.py`, docs.  
**Шаги:**
- Зафиксировать ADR/DECISIONS: Direct остаётся code-flow в v1 (или меняется на web redirect) с техническим обоснованием.
- Если остаётся code-flow: UI текст/кнопка/инструкция однозначны (“Получить код/ввести код”), добавить deep-link на страницу выдачи кода и проверку после submit.
- Если меняется на web redirect: реализовать полный callback flow, owner-binding, state, тесты.
- Обновить SMOKE/PLAYBOOKS.

**Негативные тесты:**
1. Для code-flow режима UI не содержит “Войти через Яндекс” (регрессия T-5.1.1).
2. Чужой код/чужой login в Direct flow → отказ, connection не создаётся (регрессия D5).
3. Ошибка provider при обмене кода → понятная ошибка без утечки токена.

**Гейт:** smoke “подключить Direct” проходит по документации; негативные тесты зелёные.  
**Флаг/откат:** feature flag на новый UX текст/flow.  
**Evidence:** скрин, лог smoke, DECISIONS запись.

---

## WP-6. Security/Ops hardening

Цель волны: наблюдаемость, аудит, безопасные дефолты, supply-chain гейты.

### T-6.1 «CSP + security headers hardening»

**Цель:** убрать слабую CSP (`unsafe-inline`/`unsafe-eval` где возможно) без поломки кабинета.  
**Файлы:** `webapp/__init__.py`, шаблоны/статика (`app/static/*`, `templates/*`), тесты `tests/test_webapp_security.py`.  
**Шаги:**
- Инвентаризация inline scripts/styles.
- Ввести nonce-based CSP (или hash-based для статичных inline блоков); убрать `unsafe-inline` из script-src.
- Оставить совместимый fallback через флаг на переходный период.
- Добавить/проверить заголовки: `X-Content-Type-Options`, `Referrer-Policy`, `frame-ancestors`/`X-Frame-Options` согласованность, `Permissions-Policy` (минимально).

**Негативные тесты:**
1. Ответ HTML содержит CSP с nonce; inline script без nonce не исполняется в browser smoke (Playwright/локальная проверка).
2. Security test падает при возврате `unsafe-inline` в script-src (мутация).
3. Основные страницы кабинета/логина рендерятся и ключевые JS-действия работают (регрессия).

**Гейт:** security header tests зелёные; ручной smoke кабинета/логина/OAuth страниц.  
**Флаг/откат:** `MAIS_MCP_CSP_STRICT=1`; откат флагом.  
**Evidence:** заголовки до/после, скриншоты страниц, тест-лог.

### T-6.2 «Supply-chain gates: pip-audit/gitleaks/dep policy»

**Цель:** автоматические security gates в CI.  
**Файлы:** `.github/workflows/ci.yml`, `pyproject.toml/uv.lock`, `.gitleaks*` (если нужен), docs.  
**Шаги:**
- `pip-audit` (или uv equivalent) в CI; политика fail на high/critical (с allowlist по сроку и DECISIONS).
- `gitleaks` на PR и на history scan по расписанию.
- Dependency update policy (pin + planned bump).

**Негативные тесты:**
1. Канареечная заведомо уязвимая зависимость в тестовой ветке валит job.
2. Канареечный fake secret валит gitleaks.
3. CI job не помечен `continue-on-error`.

**Гейт:** jobs видимы и обязательны в branch protection (после настройки репо).  
**Флаг/откат:** временный allowlist только с issue+expiry в DECISIONS.  
**Evidence:** CI logs, отчёты audit/gitleaks.

### T-6.3 «Token policy + impersonation audit UX»

**Цель:** управляемые сроки токенов и прозрачная impersonation-сессия.  
**Файлы:** `auth/api_tokens.py`, `webapp/views/admin.py`, `webapp/views/cabinet.py`, шаблоны admin/cabinet, audit log, тесты.  
**Шаги:**
- Политика TTL токенов (дефолты по ролям/use-case); предупреждение о long-lived tokens.
- Impersonation banner в UI (“вы действуете как X”) + заметный выход.
- Audit event на start/end impersonation; уведомление владельцу (минимум in-app notification/log event; email опционально отдельным флагом).
- Ограничить опасные действия в impersonation (настройки безопасности/токены/удаление) — явный список.

**Негативные тесты:**
1. Impersonation сессия без баннера/аудит-события → тест падает.
2. Попытка выполнить запрещённое действие в impersonation → отказ.
3. Создание токена без TTL при включённой политике → отказ/принудительный default (по решению, зафиксировать).

**Гейт:** тесты прав/аудита зелёные; ручной smoke admin impersonation.  
**Флаг/откат:** `MAIS_MCP_IMPERSONATION_STRICT=1`.  
**Evidence:** audit log записи, скрины баннера, тест-лог.

### T-6.4 «Structured logs + request_id + /metrics + alerts»

**Цель:** отлаживаемость и минимальный SRE-контур.  
**Файлы:** `webapp/__init__.py`, `mcp/*`, `providers/*`, logging config, `webapp/views/public.py`/new metrics endpoint, deploy alerts docs.  
**Шаги:**
- Генерировать `request_id` на входе (HTTP/MCP), прокидывать в logs/audit/evidence metadata где уместно.
- Структурные JSON-логи (минимум для MCP/proxy/provider errors).
- `/metrics` (Prometheus text) с базовыми метриками: requests total/latency/errors by tool/source, rate_limited, provider_errors, auth_failures, db_busy.
- Док/конфиг алертов: 5xx rate, auth failures spike, provider timeout spike, DB busy, backup stale.

**Негативные тесты:**
1. Два параллельных запроса → разные request_id в логах/ответных метаданных.
2. `/metrics` не содержит секретов/PII.
3. Ошибка провайдера инкрементирует provider_error metric (тест счётчика).

**Гейт:** метрики доступны локально; лог содержит request_id; алерт-правила задокументированы.  
**Флаг/откат:** `MAIS_MCP_METRICS_ENABLED=1`, `MAIS_MCP_LOG_JSON=1`.  
**Evidence:** пример логов, scrape `/metrics`, docs alerts.

---

## WP-B. Биллинг (dormant → live, отдельная волна)

**Триггер старта:** продуктовое решение о запуске биллинга. До триггера действует только T-1.6 guard (dormant).  
**Цель:** безопасный платёжный контур без потери денег/двойных активаций.

### T-B.1 «Reconciliation платежей + idempotent apply»

**Цель:** устранить D6 (окно “оплачено, но не активировано”).  
**Файлы:** `billing/payments.py`, `billing/service.py`, `storage/migrations` (payment state machine fields), `scripts/reconcile_payments.py`, tests.  
**Шаги:**
- Явная state machine платежа (`created/pending/paid/applied/failed/refunded/unknown`).
- `apply_payment()` идемпотентен по payment_id/provider_payment_id.
- Reconciliation job: подтягивает статус у провайдера, безопасно дозакрывает paid-but-not-applied.
- Все money-side effects в транзакции; при ошибке после paid — запись остаётся для reconciliation.

**Негативные тесты:**
1. Crash/exception между “paid” и “applied” → reconciliation применяет ровно один раз.
2. Повторный webhook/callback → нет двойного начисления.
3. Два параллельных apply → один успех, второй no-op.

**Гейт:** инвариант “каждый paid имеет ровно одно применение” на тестовом наборе; reconciliation dry-run report.  
**Флаг/откат:** `BILLING_ENABLED=0` по умолчанию; reconciliation отдельным cron/manual job.  
**Evidence:** таблица состояний до/после, лог reconciliation.

### T-B.2 «Деньги в копейках + rounding policy»

**Цель:** убрать float money (A6).  
**Файлы:** billing/storage migrations, API/UI форматтеры, tests.  
**Шаги:** хранить integer minor units; округление только на границе отображения; миграция существующих значений с проверкой.  
**Негативные тесты:** сумма 0.1+0.2 сценарии в старом представлении невозможны; миграция сохраняет total.  
**Гейт:** все billing tests зелёные; пересчёт balances сходится.  
**Evidence:** migration report, выборочные записи.

### T-B.3 «Payment tx durability + fiscalization/54-ФЗ + dunning»

**Цель:** эксплуатационная готовность платёжки.  
**Файлы:** `storage/db.py` (опция synchronous для платежных tx), billing/payment provider integration, docs/legal ops.  
**Шаги:** `synchronous=FULL` (или эквивалентная гарантия) для payment-critical транзакций; фискализация по 54-ФЗ (provider-specific); dunning/уведомления о неуспехе.  
**Негативные тесты:** payment apply не подтверждается без durable commit; повтор уведомления не дублирует чек/начисление.  
**Гейт:** end-to-end sandbox платежа + чек/док evidence.  
**Флаг/откат:** `BILLING_ENABLED`, `BILLING_FISCALIZATION_ENABLED`.  
**Evidence:** sandbox logs, чек IDs (redacted), reconciliation report.

---

## Карта дополнения (WP-4/5/6/B)

| Бриф | Закрывает | Зависимости |
|---|---|---|
| T-4.1 | A9 (частично), reliability HTTP | WP-1 done |
| T-4.2 | backup/restore risk | WP-0/1 |
| T-4.3 | ADR-11 lite gate | T-2.1 желательно |
| T-4.4 | 300-user promise | pre-sales trigger |
| T-5.1 | ADR-07 onboarding UX, Direct truthfulness | WP-2 |
| T-5.2 | ADR-07 scoped tokens | T-1.6, WP-2 |
| T-5.3 | ops transparency | T-6.4 частично |
| T-5.4 | ADR-09 VK Ads read-only | T-3.2 canary |
| T-5.5 | Direct flow mismatch | T-5.1 |
| T-6.1 | A14 CSP | WP-0 CI |
| T-6.2 | supply chain | T-0.2 |
| T-6.3 | A14 impersonation/tokens | T-5.2 |
| T-6.4 | observability | T-1.5 |
| T-B.1 | D6 | T-1.6 guard, billing trigger |
| T-B.2 | A6 money | T-B.1 |
| T-B.3 | 54-ФЗ/durability | T-B.1/B.2 |
