# Финализированный план: решения, ТЗ-брифы для ИИ-исполнителя, гейты приёмки

Дата фиксации: 2026-12-16  
Статус: финализирован (все 10 развилок закрыты)  
Источник: сообщение пользователя/архитектора в сессии аудита.

Все 10 развилок закрыты. Ниже — реестр решений (ADR), обновлённая последовательность волн, пошаговые task-брифы в вашем формате приёмки и полная карта «находка → задача» (100% покрытие, отложенное явно помечено с триггером возврата).

---

## 1. Реестр решений (фиксирую как архитектор, вносите в DECISIONS.md)

| # | Решение | Обоснование / следствия |
|---|---|---|
| ADR-01 | **Переход на официальный MCP Python SDK v2 (`MCPServer`)**. Локальный пакет `mais_mcp/` → `mais_mcp/` | Снимаем D7/D8 навсегда: неготиация версий (актуальная ревизия 2026-07-28), сессии, конкурентный dispatch — из SDK, не из нашего кода |
| ADR-02 | **Два процесса за nginx**: Flask+Waitress — кабинет/OAuth/админка; uvicorn+SDK — только `/mcp` и stdio. Общая SQLite (WAL) | Асинхронный SDK не монтируется в WSGI чисто; разделение заодно лечит A9 (долгие отчёты больше не голодят кабинет). На 3.8 GB это +~150 MB — приемлемо |
| ADR-03 | **Streamable HTTP в stateless-режиме** на старте; MCP Tasks — отдельной волной за флагом | Проще эксплуатация, рестарты без потери сессий. Долгие отчёты Direct уже живут по паттерну submit→get — его и сохраняем |
| ADR-04 | **Write-контур: staged rollout.** W0 — сейчас всё выключено; W1 — после зелёных WP-1/WP-2 + 2 недели стабильного live-read: один пилот `direct.campaigns.budget.set` на своём аккаунте, allowlist owner'ов, dry-run по умолчанию, обязательный read-back после записи; W2 — MAX send/edit; **delete-класс в v1 не включаем никогда** | Запись — необратимый риск. Пилот на своём аккаунте = нулевой ущерб клиенту при сбое |
| ADR-05 | **Биллинг — dormant-волна WP-B** после запуска сервиса. Сейчас: флаг off, роуты отдают «disabled», молчаливые except в платежах получают логирование (дёшево), reconciliation/копейки — в WP-B с триггером «перед `BILLING_ENABLED=true`» | Ваш ответ №4. Не тратим бюджет приёмки на неработающий контур, но и не оставляем мины |
| ADR-06 | **XMLRiver — dormant**: адаптер и тесты остаются, backend исключается из реестра/поиска/`list_integrations` при выключенном флаге; Wordstat = только Yandex Cloud; из `.env.example` и онбординг-доков убираем | Ваш ответ №8. Мёртвый код не должен торчать в discovery LLM-клиента |
| ADR-07 | **Onboarding: owner-bound self-connect + scoped agent-токены.** Клиент сам подключает свой Яндекс (проверка владельца в обоих OAuth-потоках), для агентства выпускает read-only токен с обязательным сроком и отзывом. Агентский Client-Login — отложен | Ваша бизнес-модель «клиенты сами платят за рекламные аккаунты» + лечение D5. Делегация через токен, а не через расшаривание connection — меньше новая поверхность атаки |
| ADR-08 | **Python 3.11 pinned**, uv + lockfile, CI на 3.11 (3.12 — informational) | Требование SDK v2; README уже декларирует 3.11 |
| ADR-09 | **VK Ads — первая новая интеграция** после WP-3, read-only (кампании, статистика), по вашему integration-standard; запись — не раньше W2 | Половина вашего реального рекламного стека; SPEC wave B начинается с него |
| ADR-10 | **Репозиторий**: история от текущего root-коммита, protected `main`, feature-ветки `feat/T-x.y-*`, PR на задачу, conventional commits, тег `v0.2.0` после WP-2. `.agents/skills` → отдельный репозиторий `mais-agent-skills` (подключение скриптом). Артефакты (`evidence.json`, `oc-output.md`, `PROMPT.md`) — из git. `connections.json` → `fixtures/`, сидинг только при `MAIS_MCP_DEV_FIXTURES=1` | Ваш ответ №2. Продуктовый репозиторий ≠ склад промптов и скиллов |
| ADR-11 | **Ёмкость**: полный гейт «300 пользователей» переносится на pre-sales milestone. Сейчас — WP-4 lite: smoke на 30 concurrent, Litestream + restore-drill, watchdog/MemoryMax | Ваш ответ №6: не блокируем запуск нагрузочным перфекционизмом |

---

## 2. Последовательность волн (обновлённая)

```
WP-0 Гигиена/CI (2–3 д) → WP-1 P0-корректность (4–6 д) → WP-2 SDK-миграция (5–8 д)
→ LIVE-READ PILOT (2 нед стабильности, смоуки Direct/Metrica/Callibri)
→ WP-3 Архитектура (6–10 д) → WP-4 lite Надёжность (2–3 д)
→ WP-5 Онбординг + VK Ads read-only (5–8 д) → W1 write-пилот Direct
→ WP-B Биллинг (отдельная волна) → W2 MAX-записи → pre-sales нагрузочный гейт
```

Каждая WP закрывается моим приёмочным прогоном гейтов на head PR-ветки, а не отчётом агента.

---

## 3. Task-брифы для ИИ-исполнителя

Формат каждого брифа: цель → файлы → шаги → **негативные тесты (обязаны падать на старом коде)** → детерминированный гейт → флаг/откат → evidence-артефакты. Общие требования ко всем задачам: запись в DECISIONS.md; `not_done` ≠ подтверждённое отсутствие (в смоуках и отчётах статусы только `done / not_done / confirmed_unavailable` с причиной); метрики приёмки пересчитываются из evidence, не из слов агента.

### WP-0. Гигиена и supply chain

```
T-0.1 «Чистый репозиторий»
Файлы: .gitignore, fixtures/, scripts/install-skills.sh, удалить evidence.json/oc-output.md/PROMPT.md из индекса
Шаги: ADR-10 целиком; .agents → отдельный репозиторий; демо-сидинг за флагом MAIS_MCP_DEV_FIXTURES=1,
      except Exception: pass в _seed_fixture_connections заменить на log.warning.
Негативные тесты: (1) старт с пустой БД и флагом off → 0 демо-connections (мутация «сидить всегда» падает);
      (2) gitleaks на истории → 0 находок.
Гейт: git ls-files не содержит артефактов; чистый клон + установка + unittest зелёный.
Evidence: вывод gitleaks, лог сида, diff .gitignore.
```

```
T-0.2 «pyproject + lock + CI»
Файлы: pyproject.toml, uv.lock, .github/workflows/ci.yml, requirements.txt (удалить или генерировать из lock)
Шаги: uv; зависимости mcp>=2,<3, cryptography, PyYAML, jsonschema, uvicorn, httpx (для WP-4),
      flask-стек пины из текущего requirements; ruff + mypy (нестрогий baseline, strict на изменённых файлах);
      CI: uv sync → ruff → mypy → unittest discover → coverage-артефакт; live-тесты — отдельный job,
      skip без env (верифицировать гейтинг всех *_live.py, оформить единым маркером).
Негативные тесты: (1) «чистая установка» в CI без ручных доустановок (ловит D4 навсегда — мутация
      «удалить cryptography из lock» роняет smoke); (2) тест-канарейка: намеренно сломанный тест валит CI.
Гейт: CI зелёный на PR; pip-audit и gitleaks — отдельные джобы.
Evidence: лог CI, coverage.xml, отчёт pip-audit.
```

### WP-1. P0-корректность (до любых продаж и до SDK-миграции)

```
T-1.1 «Evidence timestamp» (D1)
Файлы: mais_mcp/evidence.py (после переименования в T-2.1 — либо правим до и переносим), providers/*
Шаги: make() вычисляет retrieved_at в момент вызова; удалить модульную константу RETRIEVED_AT.
Негативные тесты: подмена часов между двумя вызовами → разные retrieved_at;
      мутация «вернуть константу импорта» обязана падать.
Гейт: ни один вызов make() в providers не передаёт замороженное время; тест свежести зелёный.
Evidence: diff + лог теста с двумя timestamp.
```

```
T-1.2 «Атомарные intents + TTL + idempotency-conflict» (D2, A7, A8)
Файлы: reports/intents.py, storage/migrations.py (v3: expires_at, input_hash), retention.py
Шаги: confirm/mark_executed = UPDATE ... WHERE status='prepared' (+expires_at>now) с rowcount==1
      в BEGIN IMMEDIATE; TTL prepared/confirmed (env, дефолт 30 мин) → ошибка intent_expired;
      повтор idempotency_key с другим input_hash → conflict; retention чистит expired intents,
      oauth_codes, отозванные/истёкшие agent_tokens.
Негативные тесты: (1) 16 потоков на один intent → ровно 1 успех, остальные conflict (мутация
      «убрать WHERE status» падает); (2) просроченный intent → предсказуемый отказ;
      (3) тот же ключ + другой payload → conflict, старый план НЕ исполняется.
Гейт: тесты зелёные; EXPLAIN/лог транзакций подтверждает атомарность; retention-прогон на копии БД.
Evidence: лог конкурентного теста, вывод retention --dry-run.
```

```
T-1.3 «Резервирование квот/units/cost» (D3)
Файлы: billing/service.py (check_limits/record_usage), storage/db.py, mais_mcp/handlers.py
Шаги: reserve_usage() — атомарный дебет rollup (UPDATE ... WHERE units+X<=limit, rowcount)
      ДО вызова провайдера; компенсация при неудаче; финальный usage-event с outcome.
      Решение по биллингу неудачных вызовов зафиксировать в contract.md (верифицировать текущее поведение).
Негативные тесты: N параллельных вызовов при остатке 1 → ровно 1 успех; rollup сходится с суммой events
      до единицы; crash между reserve и записью → компенсация/восстановление детерминированы.
Гейт: инвариант «rollup == Σ events» проверяется пересчётом из evidence, не из кода.
Evidence: лог нагрузочного теста квот, пересчёт агрегатов.
```

```
T-1.4 «Owner-binding в manual-code OAuth» (D5)
Файлы: webapp/views/oauth.py (code_submit), clients.py
Шаги: login_name получать для ВСЕХ yandex-источников (убрать "unknown"); проверка login==session owner
      идентична callback(); при недоказуемом login — явный отказ, connection не создаётся.
Негативные тесты: чужой логин в code-flow → отказ + отсутствие записи в connections (мутация
      «убрать проверку» падает); metrica больше не принимает "unknown".
Гейт: оба OAuth-потока проходят один и тот же набор owner-binding тестов.
Evidence: diff + лог негативных тестов.
```

```
T-1.5 «Наблюдаемость ошибок и точность evidence» (A13)
Файлы: mcp/protocol.py (или SDK-middleware после T-2), providers/yandex/common.py, mcp/errors.py
Шаги: log.exception со стеком на каждый -32603; redact-паттерны для key=/user=/URL-query + тест-мутация
      с фейковым ключом; классификация сетевых ошибок: DNS/refused до отправки → not_sent,
      timeout после отправки → unknown (вместо слепого "sent").
Негативные тесты: (1) исключение провайдера → в логе есть traceback (мутация «глушить» падает);
      (2) фейковый ключ в URL ошибки не переживает redact; (3) gaierror → requestState=not_sent.
Гейт: ни одного except Exception без логирования в mcp/ и providers/ (grep-гейт в CI).
Evidence: лог с traceback, diff классификатора.
```

```
T-1.6 «Login throttling + dormant-биллинг guard» (A14 частично, ADR-05)
Файлы: webapp/views/auth.py, billing-роуты, обобщённый ratelimit
Шаги: token-bucket на /login/password (5/мин на IP+login, экспоненциальный backoff);
      billing-роуты при флаге off → единый disabled-ответ, создание платежа невозможно;
      молчаливые except в _rollback_payment/_mark_failed → log.error (саму reconciliation НЕ делаем — WP-B).
Негативные тесты: 6-я попытка логина за минуту → 429; POST платежа при off-флаге → отказ без записи в БД.
Гейт: bruteforce-тест зелёный; billing dormant-тест зелёный.
Evidence: лог throttle, diff.
```

```
T-1.7 «Фикс утечки пула» (A5)
Файлы: auth/users.py, storage/db.py
Шаги: upsert — явный try/finally close() (или contextlib.closing); аудит всех with db.connect().
Негативные тесты: 1000 upsert → pool._open не дрейфует (мутация «вернуть with» падает).
Гейт: тест стабильности пула зелёный.
Evidence: лог теста, diff.
```

### WP-2. Миграция на SDK v2 (ADR-01/02/03)

```
T-2.1 «Переименование пакета + двухпроцессная топология»
Файлы: mcp/ → mais_mcp/, deploy/mais-mcp-http.service (uvicorn unix-socket), nginx-конфиг,
      storage/migrations.py → CLI python -m mais_mcp.storage.migrate
Шаги: переименование во всех импортах/тестах; /mcp → ASGI-сокет, остальное → Flask-сокет;
      миграции — ExecStartPre деплоя, оба процесса при старте сверяют schema_version и отказываются
      работать при рассинхроне; авто-миграция из per-request пути убрана.
Негативные тесты: (1) процесс со старой schema_version → отказ старта (не тихая работа);
      (2) GET /mcp без токена → 401; (3) кабинет жив при убитом MCP-процессе.
Гейт: systemd-рестарт обоих юнитов без даунтайма кабинета; smoke обоих сокетов.
Evidence: логи старта, nginx-конфиг, diff импортов.
```

```
T-2.2 «MCPServer: 4 инструмента с паритетом контракта»
Файлы: mais_mcp/server.py (новый), tools.py, handlers.py → тонкие адаптеры
Шаги: MCPServer + @mcp.tool(); input-схемы — pydantic-модели, зеркальные текущим TOOL_DEFINITIONS;
      structuredContent байт-в-байт совместим; Bearer-верификация через auth-механизм SDK против
      существующих api_tokens/agent_tokens + env preview; rate-limiter и Origin-check — middleware.
      Следовать официальному migration guide (py.sdk.modelcontextprotocol.io), не выдумывать API.
Негативные тесты: (1) test_contract_parity против Atlas — зелёный по structuredContent;
      (2) чужой connection_id → отказ до провайдера (D005-инвариант); (3) невалидный Bearer → 401;
      (4) Origin: evil.com → отказ.
Гейт: MCP Inspector + реальные клиенты (Claude/Cursor/OpenCode) коннектятся по HTTP и stdio;
      паритет-тесты зелёные.
Evidence: лог Inspector, записи клиентов, diff паритет-тестов.
```

```
T-2.3 «Текстовый контент: компактность вместо дубля» (A11, часть 1)
Шаги: content[].text — краткое резюме (≤500 символов), полный payload только в structuredContent;
      include_context — усечение с явным флагом truncated; DECISIONS-запись о сознательном разрыве
      text-паритета (только text-ассерты паритет-тестов правятся, structuredContent — нет).
Негативные тесты: ответ на 100 connections → text ≤ лимита (мутация «вернуть indent-дубль» падает).
Гейт: замер токенов ответа до/после (пересчёт из evidence, не оценка).
Evidence: два дампа ответа + счётчик токенов.
```

```
T-2.4 «Конкурентный stdio + долгие операции» (D8)
Шаги: stdio-entry через SDK (конкурентный dispatch из коробки); синхронные провайдеры — в worker-threads
      SDK; семафор на источник (Direct reports — не более K параллельных поллингов); ping не блокируется.
Негативные тесты: долгий вызов (mock 60 с) + параллельный ping → ping отвечает <1 с (мутация
      «последовательный цикл» падает).
Гейт: тест конкурентности зелёный; отчёт на 10 мин не роняет сессию клиента.
Evidence: лог теста с таймингами.
```

```
T-2.5 «jsonschema вместо самописного валидатора» (A10)
Шаги: валидация input_schema action-карточек — jsonschema (Draft 2020-12) + лимит глубины;
      самописный validators.py удалить после переноса тестов.
Негативные тесты: True против enum [1] → отказ (ловит quirk ==); payload глубины 1000 →
      предсказуемая validation_error, не RecursionError/-32603.
Гейт: все прежние validator-тесты зелёные на jsonschema + новые негативные.
Evidence: diff, лог тестов.
```

```
T-2.6 «Поиск и discovery» (A11, часть 2; ADR-06)
Шаги: search_actions по title/tags/aliases + ранжирование; стабильные курсоры;
      xmlriver-действия скрыты из search/list при выключенном backend (флаг integrations_enabled).
Негативные тесты: запрос по alias находит действие; xmlriver не возвращается при off-флаге
      (мутация «показывать всегда» падает).
Гейт: discovery-тесты + смоук LLM-клиента «найди действие по русскому синониму».
Evidence: дампы search до/после.
```

### WP-3. Архитектура (после live-read pilot)

```
T-3.1 Декомпозиция billing/service.py → subscriptions/usage/payments_apply/admin_stats (поведение 1:1,
      тесты переезжают; гейт — все биллинг-тесты зелёные без изменения ассертов).
T-3.2 Каталог = единственный источник правды: ACTION_METHOD/dispatch генерируются из карточек;
      call_provider — через Provider.read(action_id, args, context); хардкод-списки источников удалены.
      Негативный тест-канарейка: «новая интеграция = каталог+адаптер, 0 правок handlers» (fixture-интеграция).
T-3.3 Fail-closed kind/risk: нет явного kind → change+confirmation; JSON Schema карточек + CI-гейт валидации
      каталога. Негативные: карточка без kind у max.messages.delete-подобного действия → требует confirm
      (мутация «set-эвристика» падает).
T-3.4 Секреты/контекст: единый ref-namespace (верифицировать cabinet vs live), кэш с инвалидацией по версии
      записи, явный ConnectionContext везде, ambient contextvars удалены. Негативный: ротация секрета в БД →
      следующий вызов использует новый токен без ожидания TTL.
T-3.5 Схема БД: FK-ограничения (миграция v4 с проверкой сирот до включения), удалить мёртвую sessions
      (после верификации), унификация времени. Копейки — WP-B (триггер: перед биллингом).
T-3.6 Центральный Settings (pydantic-settings), fail-fast в prod (SECRET_KEY, encryption key, backend),
      удаление мёртвого extra_usage. Негативный: prod-старт без SECRET_KEY → отказ, не случайный ключ.
```

### WP-4 lite / WP-5 / WP-6 (кратко, брифы разверну по запросу)

- **WP-4 lite:** httpx Session + retry/backoff с Retry-After; Litestream в S3 (**пин версии с фиксом сайлент-сбоя репликации**) + ежемесячный restore-drill; watchdog/MemoryMax; smoke 30 concurrent. Полный 300-user гейт — pre-sales.
- **WP-5:** «подключи за 5 минут» (конфиги Claude/Cursor/OpenCode, доки per-source, статус-страница SLO); scoped agent-токены (read-only default, обязательный срок, отзыв в кабинете) по ADR-07; **VK Ads read-only** по integration-standard (каталог ~10–15 карточек, адаптер, контрактные тесты, 0 правок handlers — канарейка T-3.2 обязана пройти на нём).
- **WP-6:** CSP (nonce/hash для инлайн-скриптов), pip-audit в CI, политика сроков токенов, баннер имперсонации + уведомление владельцу, структурные логи с request_id, /metrics, алерты.
- **WP-B (триггер: решение о запуске биллинга):** reconciliation-job платежей, копейки везде, `synchronous=FULL` на платежных транзакциях, фискализация 54-ФЗ, dunning. До этого — dormant-гейт T-1.6.

---

## 4. Карта «находка → задача» (100% покрытие)

| Находка | Задача | Статус |
|---|---|---|
| D1 evidence timestamp | T-1.1 | WP-1 |
| D2 гонка confirm | T-1.2 | WP-1 |
| D3 TOCTOU квот | T-1.3 | WP-1 |
| D4 зависимости | T-0.2 | WP-0 |
| D5 code-flow binding | T-1.4 | WP-1 |
| D6 окно активации платежа | T-1.6 (guard) + WP-B | **deferred**, триггер: BILLING_ENABLED |
| D7 протокол/версии/сессии | T-2.1/2.2 | WP-2 |
| D8 блокирующий stdio | T-2.4 | WP-2 |
| A1 god-module billing | T-3.1 | WP-3 |
| A2 двойной источник правды | T-3.2 | WP-3 |
| A3 «set»-эвристика | T-3.3 | WP-3 |
| A4 ambient-контекст/секреты | T-3.4 | WP-3 |
| A5 утечка пула | T-1.7 | WP-1 |
| A6 FK/деньги/sessions | T-3.5 + WP-B (копейки) | частично deferred |
| A7 retention/intents TTL | T-1.2 | WP-1 |
| A8 idempotency payload | T-1.2 | WP-1 |
| A9 urllib/потоки | T-2.1/2.4 + WP-4 | WP-2/4 |
| A10 самописный валидатор | T-2.5 | WP-2 |
| A11 токен-эффективность | T-2.3/2.6 | WP-2 |
| A12 конфиг-спрей | T-3.6 | WP-3 |
| A13 наблюдаемость/redact | T-1.5 | WP-1 |
| A14 login/CSP/токены | T-1.6 + WP-6 | WP-1/6 |
| A15 гигиена репозитория | T-0.1/0.2 | WP-0 |

---

## 5. Протокол приёмки (как я принимаю работу агента)

1. Агент работает **по одному брифу за PR** (`feat/T-x.y-*`), в PR — ссылка на бриф, DECISIONS-запись, evidence-пакет (логи тестов, coverage-diff, дампы до/после).
2. **Негативные тесты сначала красные на старом коде**: агент прикладывает лог прогона новых тестов против parent-коммита. Если тест не падает на мутации — он не считаетсяcatching, задача возвращается.
3. Я перепроверяю гейты на head PR: прогон тестов, пересчёт метрик из evidence (токены ответов, инвариант rollup==Σevents, тайминги ping), grep-гейты (никаких `except: pass`, никаких хардкод-источников).
4. Статусы только `done / not_done / confirmed_unavailable` с причиной; «не успел» ≠ «отсутствует». Live-смоуки Direct (заявка подтверждена на вашем втором аккаунте — используем его), Metrica, Callibri — с evidence по каждому источнику отдельно.
5. Паритет с Atlas: structuredContent — неприкосновенен; любые сознательные разрывы (text-контент) — только через DECISIONS и праву ассертов с обоснованием.

---

## Примечания по аудиту (добавлено при фиксации)

- Карта кода: `app/docs/CODE_MAP.md`.
- Фактические подтверждения из аудита (runtime smoke, 2026-12-16): MCP ядро работает (4 tools, owner isolation, evidence, rate limit); live Direct/Metrica routing подтверждён до уровня валидации/connection gate (`connection_id is required` без вызова провайдера). `list_integrations` в runtime показал `direct/metrica/wordstat/callibri` = live, `disk/audience` = fixture, connections=0.
- **Расхождение статусов (исправлено по приёмке):** `.env.example` (`MAIS_MCP_LIVE_SOURCES=metrica,callibri,direct`) не включает `wordstat`; `docs/INTEGRATIONS_STATUS.md` (2026-12-14) помечает источники как stubbed/live-unknown; `docs/SMOKE.md` — пустой чек-лист без evidence. По протоколу это `not_done` до реального live-smoke evidence по каждому источнику.
- Открытые операционные долги вне плана (сделать до/параллельно WP-1): отозвать временный MCP токен, сменить owner пароль, заполнить `SMOKE.md`/`INTEGRATIONS_STATUS.md` реальными подключениями.
- Несоответствие ADR-06 текущему коду: Direct сейчас использует code-flow (не web browser OAuth в `/integrations`) — это нужно явно решить в WP-5/ADR-07 реализации (UX+документация или смена flow).
- Несоответствие ADR-10 текущему состоянию: `.agents/skills` уже попал в initial import; нужен T-0.1 для вынесения.
- **D5 (исправлено по приёмке):** `code_submit` в `webapp/views/oauth.py` **не** проверяет owner-binding (для non-direct ставит `login_name="unknown"`, сравнения с владельцем сессии нет; `storage/cabinet.add_oauth_connection` тоже не проверяет). Owner-binding есть только в `callback`. D5 открыт полностью; закрывается T-1.4 + негативные тесты.
- `mais_mcp/` переименование (ADR-01/T-2.1) затронет все импорты/тесты/deploy; делать только отдельной задачей.
