# DECISIONS — mais-mcp

Каждое решение, влияющее более чем на один файл. Формат: ID, дата, контекст, решение,
альтернативы, последствия. Новые решения добавляются в конец, старые не переписываются.

---

## D001 — Стек: Python 3.11, stdlib-first, cryptography для токенов (2026-11-30)

**Контекст:** нужен воспроизводимый минимальный стек без глобальных установок.
Локально доступны Python 3.11.2, cryptography 38.0.4, Node 24.18.0.

**Решение:** MCP-сервер на Python 3.11 stdlib (`http.server`/WSGI, `json`, `hashlib`,
`hmac`, `secrets`); схема — собственный валидатор по JSON Schema без тяжёлых RPM;
шифрование секретов — `cryptography` (Fernet/AES) с ключом из локального `.secrets/`.

**Альтернативы:** Node + Zod (больше зависимостей, тот же контракт); MCP SDK (тянет
транспорт и сделать 200 инструментов соблазнительнее, чем 4).

**Последствия:** один язык на `mais_mcp/`, `catalog/`, `providers/`, `auth/`, `reports/`;
тесты — `unittest` из stdlib. Версии фиксируются в `project.yaml`.

---

## D002 — Публичный фасад ровно из 4 инструментов (2026-11-30)

**Контекст:** Atlas публикует 4 стабильных инструмента; остальное — внутренние детали.

**Решение:** в `tools/list` ровно `list_integrations`, `search_actions`,
`get_action_knowledge`, `execute_action`. Любой неизвестный инструмент или режим —
предсказуемая ошибка.

**Альтернативы:** «по одному инструменту на действие» (200 инструментов) — прямо
запрещено промптом и ломает публичный контракт.

**Последствия:** `catalog/` — данные, а не MCP-инструменты; action'ы доступны только
через `execute_action`.

---

## D003 — Только три Яндекс-источника (2026-11-30)

**Контекст:** ATLAS имеет 33 кода источников; MVP ограничен Яндексом.

**Решение:** `direct`, `metrica`, `wordstat`. Остальные не добавляются даже как
заглушки; в `docs/SCOPE.md` ведётся таблица «включено / отложено / причина».

**Альтернативы:** включить webmaster/yandex_audiences «заодно» — отклонено: P5 после P4,
каждый со своим ADR.

**Последствия:** `catalog/` содержит только `direct.*`, `metrica.*`, `wordstat.*`;
проверка `grep -R` на этапе P4.

---

## D004 — Запись отключена до рабочего read-контура (2026-11-30)

**Контекст:** режимы записи описаны в публичном контракте, но read-контур ещё не рабочий.

**Решение:** режимы `prepare/execute/status/reconcile` реализованы в контракте и
валидаторах, но до закрытия P2 `execute` возвращает `write_disabled`.
Подтверждение всегда отдельное, даже при full-access.

**Альтернативы:** разрешить запись сразу — отклонено: нельзя проверять safety-контур
на нерабочем read-контуре.

**Последствия:** тест write_disabled на P2, негативные тесты подтверждения на P3.

---

## D005 — `connection_id` как непрозрачный публичный идентификатор (2026-11-30)

**Контекст:** числовые ID аккаунтов утекают в примеры и подменяются.

**Решение:** `connection_id` — строка, выдаётся только `list_integrations`; сервер
проверяет владельца перед обращением к провайдеру; числовой ID не принимается.
Для wordstat — `null`, проверка владельца не требуется.

**Альтернативы:** принимать `account_id` напрямую — отклонено: обход границы аккаунта.

**Последствия:** ownership-проверка в `auth/` вызывается до любого `providers/*` вызова;
негативный тест «чужой connection_id» на P1/P3.

---

## D006 — Обязательный evidence-конверт (2026-11-30)

**Контекст:** любые числа без источника и ограничений превращаются в выдумку.

**Решение:** каждый ответ инструмента и отчёт содержит `evidence` с полями `source`,
`retrieved_at`, `authority`, `confidence`, `limitations`, `locator`; статусы
`OBSERVED / INFERRED / HYPOTHESIS / UNKNOWN`; неизвестное уходит в `open_questions`.
Внешние тексты (объявления Директа) помечаются `content_trust: untrusted`.
Никаких score 0–100 без калибровки.

**Альтернативы:** «провайдер вернул — значит истина» — отклонено: провайдер может
вернуть неполные или устаревшие данные.

**Последствия:** общий helper для обёртывания ответов в `mais_mcp/`, тесты `tests/evidence`.

---

## D007 — Скиллы OpenCode только после живого прогона (2026-11-30)

**Контекст:** скилл без проверенной цепочки действий закрепляет неверный контракт.

**Решение:** `skills/*/SKILL.md` не создаются до P4; отдельная задача после согласования.

**Альтернативы:** написать скиллы сразу по промпту — отклонено phase gate.

**Последствия:** каталог `skills/` может отсутствовать до P4.

---

## D008 — Wordstat: server-side creds, connection_id null (2026-11-30)

**Контекст:** Atlas отдаёт regional actions без подключения аккаунта; официальный
Wordstat API требует folder ID и API-ключ Yandex Cloud.

**Решение:** ключ хранится только в защищённом локальном хранилище сервера,
в `execute_action` не принимается; `connection_id = null`.

**Альтернативы:** передавать ключ в `input` — отклонено: секрет уйдёт в MCP и логи.

**Последствия:** `.env.example` содержит имя переменной, но не значение; в P2 —
тест «секрет не попал в ответ».

---

## D009 — Два транспорта: stdio для opencode, HTTP для Inspector (2026-11-30)

**Контекст:** DoD требует `opencode mcp add mais-mcp -- ...`, а гейт P1 — Inspector
через HTTP `/mcp`.

**Решение:** один код `mcp/protocol.py`, два адаптера в `mcp/server.py`: stdio по
умолчанию (`python3 -m mais_mcp`) и HTTP (`python3 -m mais_mcp --transport http`, `127.0.0.1`).
В stdio логи идут в stderr; токен берётся из env, а не из аргументов.

**Альтернативы:** только HTTP — усложняет локальное подключение агентов.

**Последствия:** `mcp/__main__.py`, тесты `tests/test_http.py`, проверка Inspector.

---

## D010 — Deterministic anyOf вместо type-массивов в схемах (2026-11-30)

**Контекст:** `inspector tools/list --strict` предупреждал о низкой портативности
`type: ["string","null"]` (проблема с Gemini/OpenAPI-подмножеством).

**Решение:** nullable-поля описываются через `anyOf` с отдельными `type`; валидатор
поддерживает `anyOf`.

**Альтернативы:** оставить type-массивы — legal JSON Schema, но 5 предупреждений.

**Последствия:** `mcp/tools.py`, `mcp/validators.py`; `--strict` проходит без warning.

---

## D011 — Факт получения знания хранится в процессе (2026-11-30)

**Контекст:** нужно доказать порядок `get_action_knowledge → execute_action`.

**Решение:** `auth/store.py` хранит пары `(owner, action_id)` после успешной карточки;
`execute_action` требует наличия пары. Для MVP (один процесс, один владелец) достаточно.

**Альтернативы:** подпись в `intent_id` — сложнее и не описана в контракте Atlas.

**Последствия:** негативный тест `knowledge_required`; при перезапуске сервера
гарант сбрасывается (agent должен снова прочитать знание).

---

## D012 — Симулированная запись вместо реального вызова Директа (2026-11-30)

**Контекст:** P3 требует проверенного потока prepare → execute → status → reconcile,
но реальных OAuth-токенов и отдельного решения на запись нет.

**Решение:** действие `direct.campaigns.budget.set` использует бэкенд
`simulated_write`, который не делает сетевых вызовов и возвращает артефакт с
`simulated: true, provider_call: false`. `execute` по умолчанию возвращает
`write_disabled`; включение — только `MAIS_MCP_WRITE_ENABLED=true` после отдельного
решения. Отклонённая попытка execute не меняет статус intent.

**Альтернативы:** реальная запись в Директ — запрещена до отдельного этапа и
непроверена на тестовых данных.

**Последствия:** `reports/intents.py`, `tests/test_safety.py`, аудит-лог.

---

## D013 — Админка с одноразовым токеном и HttpOnly-сессией (2026-11-30)

**Контекст:** нужна минимальная админка для подключений и контекста, но токен
не должен попадать в URL, cookie, HTML или логи.

**Решение:** `POST /admin/login` принимает токен один раз и выдаёт случайный
`mais_mcp_session` (HttpOnly, SameSite=Strict) с TTL 1 час. Формы подключений не
имеют поля для токена — секреты остаются в зашифрованном `SecretStore`.

**Альтернативы:** BASIC-авторизация или токен в query string — отклонено из-за
утечки в логи/историю браузера.

**Последствия:** `admin.py`, маршруты `/admin`, `/docs` в `mcp/server.py`.

---

## D014 — Фиксация знания локально, без записи в KB (2026-11-30)

**Контекст:** правило экосистемы требует зафиксировать знание после работы с
`source` и `status`, но KB MCP предоставляет только `kb_search/kb_get/kb_list`,
а писать в `~/projects/mais/knowledge/` запрещено правилом «не трогать соседние каталоги».

**Решение:** знание фиксируется в `evidence.json` (каждый источник имеет `source`,
`retrieved_at`, `authority`, `confidence`, `status`, `limitations`) и в `docs/research/*`.
Перенос в KB — отдельная задача после явного разрешения владельца.

**Альтернативы:** писать напрямую всоседний каталог KB — отклонено правилом экосистемы.

**Последствия:** `evidence.json` — источник истины по доказательствам проекта.

---

## D015 — Переключатель backend: fixture / live (2026-11-30)

**Контекст:** живые токены получены, но доступ к Direct заблокирован одобрением
заявки, в Метрике нет счётчиков, для Wordstat нет Cloud-ключа.

**Решение:** `MAIS_MCP_PROVIDER_BACKEND=fixture|live`. По умолчанию fixture —
детерминированные тестовые данные с явным evidence. Live-адаптеры
(`providers/yandex/live.py`) используют реальные хосты и токены из зашифрованного
SecretStore; при отсутствии прав возвращают предсказуемый `provider_unavailable`.

**Альтернативы:** выдумывать данные или открывать raw endpoint'ы наружу — отклонено.

**Последствия:** `tests/test_live_adapters.py` (30 тестов всего), `.env.example`.

---

## D016 — Своё OAuth-приложение вместо прокси через Atlas (2026-11-30)

**Контекст:** Atlas не смог подключить Директ/Метрику для аккаунта пользователя.

**Решение:** зарегистрировано приложение `mais-mcp-local` с `direct:api` и
`metrika:read`; токен, client secret и refresh token хранятся зашифрованно в
`.secrets/`. Наш сервер обращается к Яндексу напрямую, а не через Atlas.

**Альтернативы:** проксировать вызовы через Atlas MCP — зависимость от чужого аккаунте
и тарифа; отклонено.

**Последствия:** внешние блокеры зафиксированы в `docs/research/atlas-contract.md` §7.

---

## D017 — Клиентские аккаунты: токен и логин на connection (2026-11-30)

**Контекст:** пользователь попросил подключать клиентские аккаунты так же, как в Atlas.

**Решение:** каждый connection в `auth/connections.json` несёт `token_ref` (имя
зашифрованного секрета) и `account_ref` (логин/идентификатор аккаунта). Live-адаптер
читает токен по `token_ref` через `contextvars` и передаёт `Client-Login` в Директ.
Админка умеет сохранять токены зашифрованно (`/admin/tokens`) и добавлять подключения
с этими полями.

**Альтернативы:** один общий токен на все аккаунты — не позволяет разделить клиентов
и не соответствует модели owner-scoped connection_id.

**Последствия:** `providers/yandex/live.py`, `mais_mcp/handlers.py`, `admin.py`,
`tests/test_live_adapters.py`.

---

## D018 — Доступ к клиентским аккаунтам предоставляется в Яндексе (2026-11-30)

**Контекст:** вопрос пользователя: можно ли с личного аккаунта дать доступ к `demo-owner`.

**Решение:** да, но это делается на стороне Яндекса, а не кодом:
- Директ: «Представители» → добавить логин и права (или агентский доступ);
- Метрика: счётчик → «Доступ» → добавить логин;
- после этого OAuth-токен `demo-owner` видит клиентские данные, а `Client-Login`
  выбирает конкретный кабинет.

---

## D019 — Инструменты реверс-инженерии (2026-11-30)

**Контекст:** в промпте перечислены discipline-источники; `morluto/rea` был помечен
опциональным, поэтому на старте был взят только discipline (evidence.json), а не MCP.

**Решение:** установлены локально (project-level, `.agents/skills/`) `mcp-builder`
и `morluto/rea` (5 skills: rea-analysis-optimization, rea-changelog-update,
rea-ci-tests-audit, rea-tool-design, reverse-engineer-anything). Тяжёлый REA MCP
в runtime не поднимается — берём только дисциплину и схемы доказательств.

**Последствия:** живые схемы Atlas сняты через Inspector и зафиксированы в EV-17…19;
дальнейший разборможно продолжить через rea-tool-design.

---

## D020 — Глубокий teardown Atlas и eval-набор (2026-11-30)

**Контекст:** пользователь поставил цель «собственный продукт не хуже Atlas».

**Решение:** снят полный контракт живого фасада: 5 oneOf-ветвей `execute_action`,
22 поля карточки знания, `usage_rules`/`confirmation_rules`/`permissions`,
таксономия ошибок (`tool_not_found`, `error`, `not_found`, `requestState`/`stage`),
пагинация `cursor`/`offset` с partial-флагами. Перенесено в наш фасад: карточка
расширена, `context` и `partial` в `list_integrations`, отдельный `tool_not_found`,
`requestState: not_sent`. Добавлены `docs/research/atlas-teardown.md` и eval-набор
из 10 вопросов (`evals/evaluation.xml`, `evals/run_eval.py`).

**Альтернативы:** остаться на упрощённой схеме P1 — не соответствует цели.

**Последствия:** `tools/list --strict` → 0 errors, карточка 24 поля, `evals/run_eval.py`
→ `10/10 eval questions passed`.

---

## D021 — Полный каталог Wordstat по контракту Atlas (2026-11-30)

**Контекст:** пользователь попросил расширить каталог до уровня Atlas в рамках Яндекса.

**Решение:** все 11 действий `wordstat.*` добавлены в `catalog/actions/` с входными
схемами и правилами, скопированными из живых карточек Atlas (EV-29): regions tree,
resolve, distribution, dynamics, glossary, capabilities, session context и 4
semantics-действия. Валидатор расширен поддержкой `maxLength`/`minItems`/`maxItems`.
Semantics — локальная long-operation: `submit` → `get` → `rows.get` →
`download_url`, без пустого успеха.

**Альтернативы:** оставить 2 действия — каталог был бы вдвое беднее видимого
каталога Atlas.

**Последствия:** `tests/test_wordstat_catalog.py` (6 тестов), всего 39 тестов;
`search_actions query=wordstat` → 11 действий.

---

## D022 — Каталог Direct из живого Atlas (2026-11-30)

**Контекст:** после подключения Direct в Atlas стали видны реальные действия.

**Решение:** через `list_integrations` получен `connection_id`, `search_actions` с
курсорной пагинацией перечислил 97 действий Direct (39 `kind=read`), все 39 карточек
сняты через `get_action_knowledge` и перенесены в `catalog/actions/direct.*.json`.
Для действий без тестовых данных реализован честный `generic_read`: пустой набор
с явным ограничением, без выдуманных значений. Отчёты переведены на модель Atlas
`reports.submit` → `reports.get(report_id)`. Изменяющие действия не добавлены
(read-only MVP). Метрика в Atlas не подключилась — её карточки остаются UNKNOWN.

**Альтернативы:** оставить 4 самописных действия Direct — каталог был бы беднее
живого в 10 раз.

**Последствия:** 54 манифеста (39 read Direct + 11 Wordstat + 8 иных), 42 теста,
eval 10/10.

---

## D023 — Callibri и демо-счётчик Метрики (2026-11-30)

**Контекст:** владелец явно попросил добавить Callibri и подключить демо-Метрику
`https://metrika.yandex.ru/overview?id=12345678` для отладки; боевые аккаунты — позже.

**Решение:** Callibri добавлен как 4-й источник (`callibri.calls.list`,
`callibri.leads.list`) с фикстурами и живым адаптером `site_get_statistics`;
это прямое изменение скоупа «только Яндекс», зафиксировано в AGENTS.md и SCOPE.md.
Демо-счётчик Метрики 12345678 добавлен как owner-scoped connection, живые цели и
визиты проверены через OAuth-токен (EV-31); ссылка на счётчик — в context/project.yaml
и docs/connecting-agents.md.

**Альтернативы:** ждать боевые аккаунты — отклонено: нужна отладка на реальных полях.

**Последствия:** 46 тестов, eval 10/10, источники в list_integrations:
direct/metrica/wordstat/callibri. Живой Callibri требует зашифрованный `callibri-token`.

---

## D024 — XmlRiver как опциональный дешёвый Wordstat-backend (2026-11-30)

**Контекст:** официальный Wordstat API требует платёжного аккаунта Cloud и стоит
20 ₽/1000 (topRequests/dynamics) и 50 ₽/1000 (regions); задача — минимизировать
себестоимость. Браузерный путь не имеет официальных квот и упирается в капчу.

**Решение:** добавлены действия `wordstat.xmlriver.top_requests.get` и
`wordstat.xmlriver.dynamics.get` с адаптером к `https://xmlriver.com/wordstat/new/json`.
Ключи user/key хранятся зашифрованно; частота ограничена 5 rps; `get_info.engine.wordstat`
проверяется перед выгрузкой. Переключение — `MAIS_MCP_WORDSTAT_BACKEND=xmlriver`.
Браузер остаётся только для точечных проверок с handoff на капчу; обход капчи запрещён.

**Альтернативы:** только официальный API — дороже для массовых regions и требует
платёжного аккаунта; только браузер — нестабильно и без гарантий.

**Последствия:** `docs/research/wordstat-cost-and-frequency.md`, 49 тестов,
`tests/test_xmlriver.py`.

---

## D025 — Tailscale-only на этапе разработки (2026-11-30)

**Контекст:** пользователь confirmed, что preview нужен для оценки и разработки,
а публичный аналог `https://…/mcp` разворачивается только после завершения продукта.

**Решение:** до релиза `mais-mcp` доступен только по Tailscale
(`http://100.75.118.96:18773/mcp`), без публичного домена и TLS. Публичный деплой —
отдельный этап после финальной оценки. Скрипт `deploy/preview.sh` и токен в
`.secrets/preview-token.txt` — рабочий режим, не продакшн.

**Альтернативы:** сразу поднимать домен/TLS — отклонено: нет нужды и увеличивает
поверхность до полной готовности.

**Последствия:** `docs/preview.md`, `deploy/preview.sh`; деплой не выполнялся.

---

## D026 — Atlas-подобная оболочка поверх ядра (2026-11-30)

**Контекст:** пользователь отметил, что MCP-контракт скопирован, но визуально продукт не похож на Atlas; выбрал порядок «сначала оболочка, потом ядро».

**Решение:** добавлены серверные страницы `ui/render.py` с навигацией Atlas
(Обзор / Интеграции / Проекты / Подписки и лимиты / Подключения / Документация),
каталогом действий и карточкой действия. Вход — через `/admin/login`, токен в HTML
не выводится. Публичный деплой не выполнялся (D025).

**Альтернативы:** углублять ядро без визуального продукта — отклонено на этом шаге.

**Последствия:** `tests/test_ui.py`, всего 53 теста; preview и все страницы отвечают 200.

---

## D027 — Публичная точка входа и подключение агента (2026-12-01)

**Контекст:** пользователь отметил, что точка входа не похожа на Atlas: у Atlas есть публичный лендинг с CTA и страница «Подключение агента».

**Решение:** `/` стал публичным лендингом (hero, CTA, документация, вход), дашборд перенесён на `/dashboard`, `/docs` и `/getting-started` публичны. На `/getting-started` можно создать MCP API-токен (plaintext показывается один раз, хранится только SHA-256 в `auth/tokens.json`), получить готовый промпт/конфиги и видеть статус «Агент подключился» по событию `initialize` в аудит-логе. Каноничный хост/домен отложен до финального деплоя (D025).

**Альтернативы:** оставить вход через /admin/login — отклонено: не похоже на продукт.

**Последствия:** `auth/api_tokens.py`, `ui/render.py`, `mcp/server.py`, тесты; preview: `/`, `/getting-started`, `/dashboard`.

---

## D028 — Дизайн-система по opencode.ai (2026-12-01)

**Контекст:** пользователь сравнил лендинг и логин с Atlas и указал, что оформление
выглядит как «детская поделка»; эталоном выбран opencode.ai.

**Решение:** снята дизайн-система opencode.ai (светлый фон #fbfbfb, моноширинные
заголовки, чёрные кнопки без скруглений, левый рейл с [1]…[n], синий акцент #007aff,
Inter для текста) и перенесена в `ui/render.py` и `admin.py`: лендинг,
`/getting-started`, логин, дашборд, каталог, админка. Данные и токены не менялись.

**Альтернативы:** копировать Atlas визуально — отклонено по прямому указанию.

**Последствия:** все страницы preview перерисованы; проверено скриншотами
лендинга, логина и дашборда; 57 тестов.

---

## D029 — Темы и AI-режим как у opencode.ai (2026-12-01)

**Контекст:** пользователь указал, что у opencode.ai есть светлая/тёмная темы и
отдельный режим для ИИ; попросил скачать/исследовать сайт.

**Решение:** ассеты opencode.ai скачаны в `runs/opencode-research/` (не в git),
токены и компоненты зафиксированы в `docs/research/opencode-design.md`.
Добавлены три состояния темы (system/light/dark) с `localStorage` и кнопкой в рейле,
а также Markdown-режим `?format=markdown` с `text/markdown` и ссылкой `[>]`.

**Последствия:** `ui/render.py` (THEME_HEAD, theme_controls, dark-токены),
`ui/markdown.py`, `mcp/server.py` (`_send_text`, format=markdown); 59 тестов.

---

## D030 — AI-режим через `.md`-адреса и llms.txt (2026-12-01)

**Контекст:** после сравнения с opencode.ai выяснилось, что у него ИИ-режим — это
не query-параметр, а отдельные адреса `/index.md`, `/docs.md`, `/llms.txt` с
`Content-Type: text/markdown`, `Link: <canonical>; rel="canonical"`,
`Access-Control-Allow-Origin: *` и AI-преамбулой.

**Решение:** наш AI-режим переведён на тот же контракт: `/index.md`,
`/docs.md`, `/getting-started.md`, `/dashboard.md`, `/integrations.md`,
`/projects.md`, `/catalog.md`, `/catalog/<action>.md`, `/llms.txt`.
В Markdown добавлена преамбула «source of truth / cite canonical / see llms.txt».
Иконка `[>]` заменена на SVG opencode-стиля, ссылка ведёт на `.md`-адрес.
Query `?format=markdown` оставлен как fallback.

**Последствия:** `ui/markdown.py`, `mcp/server.py` (`_send_text`, `.md` routing),
проверено `curl`: `text/markdown`, canonical Link, ACAO; 59 тестов.

---

## D031 — AI-режим как клиентский toggle, а не переход (2026-12-01)

**Контекст:** у opencode кнопка Markdown не уводит на raw-страницу: она подменяет
только контент, сохраняет меню и меняется на «View this page as a person».
Пользователь указал на это расхождение.

**Решение:** `[>]` теперь кнопка `ai-toggle`: fetch текущего `.md`-адреса,
замена только `main.page` на Markdown-блок с хлебными крошками и кнопкой
«Скопировать Markdown», URL не меняется. Повторный клик возвращает исходный HTML.
Кнопка меняет иконку/aria-label/active-состояние. Добавлен `HEAD` для `.md`/`llms.txt`.

**Последствия:** `ui/render.py` (MAIS_MD_ICON/MAIS_PERSON_ICON, maisToggleAI),
`mcp/server.py` (do_HEAD). Проверено: URL тот же, nav сохранён, toggle on/off работает.

---

## D032 — Вход через Яндекс OAuth (2026-12-01)

**Контекст:** на `/admin/login` не было авторизации через Яндекс, как у Atlas.

**Решение:** создано отдельное OAuth-приложение `mais-mcp-login` (login:email,
login:info) с callback `http://100.75.118.96:18773/auth/yandex/callback`;
client_id/secret хранятся зашифрованно. Добавлены `/auth/yandex/start` (state-cookie)
и `/auth/yandex/callback` (обмен кода, `login.yandex.ru/info`, сессия).
В dev все Яндекс-логины мапятся на `MAIS_MCP_YANDEX_OWNER`/`MAIS_MCP_OWNER`;
сессия OAuth-callback ставится с `SameSite=Lax`, иначе браузер не отдаёт её
после кросс-сайтового редиректа.

**Последствия:** `auth/yandex.py`, `admin.create_session`, `mcp/server.py`;
кнопка «Войти через Яндекс» на логине; 63 теста. Проверено полным входом:
Yandex → callback → `/dashboard`.

---

## D033 — Multi-user: регистрация через Яндекс и owner-scoped данные (2026-12-01)

**Контекст:** разные пользователи должны регистрироваться как в Atlas и создавать
свои подключения и токены; `demo-owner` — администратор.

**Решение:** `auth/users.py` — реестр пользователей (первая авторизация через Яндекс
= регистрация). Owner = Яндекс-логин, поэтому `demo-owner` видит свои подключения.
`/signup` ведёт в OAuth, callback делает upsert пользователя и создаёт сессию.
`/users` доступен `MAIS_MCP_ADMIN_OWNERS` (по умолчанию `demo-owner`).
Подключения и API-токены уже хранят owner, поэтому изоляция не требует изменения фасада.
Существующие подключения мигрированы на `demo-owner`.

**Последствия:** `auth/users.py`, `auth/yandex.py`, `mcp/server.py`, `ui/render.py`,
`tests/test_users.py`; 66 тестов; preview token теперь принадлежит `demo-owner`.

---

## D034 — Переход на SQLite (2026-12-02)

**Контекст:** JSON-файлы не дают транзакций, блокировок, TTL сессий и восстановления
intents; для multi-user продукта нужна нормальная БД.

**Решение:** `storage/db.py` на stdlib `sqlite3` (WAL). Таблицы: `users`,
`connections`, `api_tokens`, `sessions`, `intents`, `idempotency`, `audit_events`.
Однократная миграция из `auth/*.json` и `runs/audit.jsonl`. Секреты провайдеров
остаются в зашифрованных файлах; knowledge-grants — эфемерные в памяти.
Хранилища (`auth/store`, `auth/users`, `auth/api_tokens`, `admin` sessions,
`reports/intents`, `mcp/audit`) переписаны на SQLite.

**Последствия:** БД `runs/mais-mcp.sqlite3` (gitignored), `MAIS_MCP_DB_PATH`;
66 тестов; проверено: 7 таблиц, 5 подключений, сессия в БД, MCP list_integrations.

---

## D035 — Live-отчёт и статус источников (2026-12-02)

**Контекст:** после перехода на SQLite следующий шаг — живой read-контур.

**Решение:** добавлен выборочный live `MAIS_MCP_LIVE_SOURCES` (сейчас `metrica`),
чтобы Метрика работала на реальном демо-счётчике 12345678, а Direct/Wordstat/Callibri
оставались на фикстурах без падения. Добавлены `/reports` (недельный отчёт:
live-визиты/лиды Метрики + fixture-расход Директа) и `/status` (live/fixture,
подключения, блокеры). Есть Markdown-версии `/reports.md` и `/status.md`.

**Последствия:** `reports/live_report.py`, `reports/health.py`, `ui/render.py`,
`mcp/server.py`, `deploy/preview.sh` (`live_sources=metrica`); 68 тестов.
Проверено: `/reports` → 4 live-визита Метрики и 35 000 ₽ fixture-Директа;
`/status` → metrica live, direct/wordstat/callibri fixture с причинами.

---

## D036 — Callibri подключает пользователь, site_id вводит он (2026-12-02)

**Контекст:** Atlas подключает Calltouch как пользовательский сервис. Callibri API
не отдаёт список сайтов: `site_get_statistics` требует `site_id`, list-эндпоинты
возвращают 404/429. Значит, `site_id` — часть пользовательского подключения.

**Решение:** в форме `/admin` источник `callibri` принимает `user_email` (account_ref),
`site_id` и `token_ref`. Значение `site_id` хранится в `connections.site_id` и
используется live-адаптером. Для теста оставлен fixture; реальный `site_id`
(например, Berit) пользователь вводит сам при подключении.

**Последствия:** `admin.py` (валидация email + numeric site_id), `tests/test_users.py`
(69 тестов). Список сайтов через API не предполагается.


---

## D037 — Уточнение Callibri: `/get_sites` и Berit live (2026-12-02)

**Контекст:** предыдущий вывод «API не отдаёт список сайтов» был неверным: в
официальной справке Callibri есть `GET /get_sites`, лимит 1 запрос/секунду.

**Решение:** добавлено действие `callibri.sites.list` (live `/get_sites`) и
live-адаптер собирает `calls`, `feedbacks` и `chats`, маскируя PII
(`phone/email/name/comment`). По токену получены проекты; **Демо-сайт — site_id 100001**
(active, `berit.ru`), подключение обновлено. Недельный отчёт теперь включает
Callibri: 67 обращений и 48 лидов за демо-период.
Старый D036 оставлен как история; его вывод про отсутствие списка сайтов отменён.

**Последствия:** `providers/callibri/live.py`, `catalog/actions/callibri.sites.list.json`,
`reports/live_report.py`, `ui/render.py`; 69 тестов.

---

## D038 — Двухшаговое подключение Callibri (2026-12-02)

**Контекст:** пользователь обязан указать email и токен; только после успешной
проверки доступа ему предлагается выбрать `site_id`.

**Решение:** в `/admin` отдельная форма Callibri: `label`, `user_email`, `token`.
POST `/admin/callibri/verify` вызывает `GET /get_sites`; при ошибке ничего не
сохраняется. При успехе токен шифруется, создаётся pending-запись с проверенным
списком сайтов, показывается `<select>` с `site_id`. POST `/admin/callibri/connect`
проверяет владельца и что `site_id` есть в проверенном списке, затем создаёт
connection. Обход «сразу ввести site_id» убран из общей формы Direct/Metrica.

**Последствия:** `admin.py` (`verify_callibri`, `connect_callibri`), `storage/db.py`
(`pending_callibri`), `mcp/server.py` (два route), `tests/test_callibri_admin.py`;
71 тест. Проверено: неверный токен → «Проверка не прошла», подключение не создаётся.

---

## D039 — Редизайн страницы входа (2026-12-02)

**Контекст:** страница логина должна соответствовать брифу: центрированная карточка
в стиле opencode.ai/console/login, только OAuth, преимущества, legal-блок, cookie-модалка.

**Решение:** `/admin/login` полностью перерисован: фон #fafafa, карточка 420px,
радиус 16px, мягкая тень, заголовок «Войти в MAIS MCP», кнопка Яндекса #FC3F1D
с иконкой, три преимущества, ссылки на `/oferta`, `/privacy`, `/cookies`,
модалка «Настройки аналитики и cookies» на localStorage. Вход по токену вынесен
на отдельный `/admin/login/token`, чтобы на основной странице не было лишних полей.

**Последствия:** `admin.py` (`login_page`, `token_login_page`), `ui.render.legal_page`,
`mcp/server.py` (routes), `tests/test_yandex_auth.py`; 72 теста.

---

## D040 — Публичный доступ через Tailscale Funnel (2026-12-02)

**Контекст:** владелец включил Funnel в tailnet; нужен внешний HTTPS-доступ ко всему продукту.

**Решение:** приложение слушает `127.0.0.1:18773`, Funnel публикует
`https://ocs-vps.tailde2bf2.ts.net/` (весь продукт: лендинг, логин, дашборд, MCP).
OAuth callback переведён на `https://ocs-vps.tailde2bf2.ts.net/auth/yandex/callback`,
`MAIS_MCP_PUBLIC_BASE` задаёт публичные ссылки в UI/Markdown. Секреты и Bearer-токены
обязательны; админка за сессией.

**Последствия:** `deploy/public.sh`, `auth/yandex.py`, `ui/render.py` (base_url),
`ui/markdown.py`, docs. Проверено с внешнего ingress: `/healthz` 200, `/admin/login`
200, `initialize` 200.

---

## D041 — Дизайн-система в статике и новая главная (2026-12-02)

**Контекст:** токены и компоненты жили внутри `login_page()`; главная не имела
дизайн-языка opencode (монохром, инверсные CTA, волосяные бордеры, mono-типографика).

**Решение:** дизайн-система вынесена в `static/theme.css` (обе темы, кнопки, карточка,
модалка, тоггл, focus-visible, reduced-motion, лендинг) и `static/ui.js` (тоггл темы +
`theme-color` sync + copy-кнопки). Анти-FOUC остался инлайном в `<head>`. `/admin/login`
подключён к статике без изменения разметки; новые роуты: `GET /static/<file>`.
Главная `/` переписана: SVG-wordmark, 4 инструмента, 4 источника, evidence-терминал,
3 шага с copy, безопасность, инверсный CTA, футер. Цифра действий берётся из каталога
(сейчас 59, не хардкод 58). Тема — только localStorage, тёмная по умолчанию.

**Последствия:** `admin.py`, `ui/render.py` (landing), `mcp/server.py` (static), новые
`static/theme.css`, `static/ui.js`; фикстура `tests/test_entrypoint.py` обновлена под
новую разметку (тестов по-прежнему 72). Проверено: 922 computed-property сравнения
логина до/после в обеих темах — 0 расхождений.

---

## D042 — Главная: ценностное позиционирование вместо документации (2026-12-02)

**Контекст:** страница читалась как техдокументация: hero говорил «MCP-сервер», а не
«что я получу». Референс — atlas-mcp.ru.

**Решение:** hero переписан на ценность («Превратите вашего ИИ-ассистента в маркетолога»)
+ три буллета (контекст бизнеса / безопасность / всё в одном месте). Добавлены две
секции: «Посмотрите, как это работает» (диалог с ассистентом) и «Реальные сценарии»
(4 карточки). Технические секции сохранены и сдвинуты ниже; tools переименован в
«Архитектура», статистика переехала из hero в эту секцию. Финальный CTA — «Попробовать
бесплатно» + «Войти через Яндекс». Дизайн-система, логин и бэкенд не менялись.

**Последствия:** `ui/render.py` (landing), `static/theme.css` (+demo, +scenarios,
+hero-points), фикстура `tests/test_entrypoint.py` (CTA «Попробовать бесплатно»),
тестов по-прежнему 72. Calltouch из референса заменён на Callibri — Calltouch не в скоупе.

---

## D043 — Полировка лендинга v3 и /docs в дизайн-системе (2026-12-02)

**Контекст:** демо на главной выглядело как ответ по «реальным данным», хотя MVP
отдаёт фикстуры; /docs оставался сырым `<pre>` вне дизайн-системы; CTA «Попробовать
бесплатно» вела в два разных места.

**Решение:** роль в демо — «сверяю источники через MAIS MCP», под терминалом
примечание про `authority = local-fixture`. `scenario-prompt` — `--chip-fg`
(9.5:1 light / 11.38:1 dark). Обе CTA ведут на `/admin/login`, `/signup` — 302-алиас
туда же. Title/OG под новое позиционирование, в description добавлен второй тезис.
`/docs` рендерится в `body.site` с общей шапкой/футером и `.prose`; markdown
конвертируется минимальным конвертером (`_md_to_html`: заголовки, списки, код,
инлайн-разметка). В разделе 1 docs источники дополнены `callibri`.

**Последствия:** `ui/render.py` (+`_site_header/_site_footer`, `_md_to_html`,
`docs_page`), `static/theme.css` (+`.prose`, mobile padding героя), `mcp/server.py`
(`/signup` → 302), `docs/connecting-agents.md`. Тестов 72, все зелёные.

---

## D044 — OAuth провайдеров Яндекса (2026-12-02)

**Контекст:** подключения Директа/Метрики/Wordstat были только manual (токен вручную).
Нужен OAuth-flow как в Atlas: «Войти через Яндекс» → согласие → токен с API-scopes.

**Решение:** отдельное OAuth-приложение (`YANDEX_PROVIDER_CLIENT_ID/SECRET` или
`.secrets/yandex-oauth-app.enc`). Маршруты `GET /oauth/yandex-provider/start?source=…`
и `GET /oauth/yandex-provider/callback`. `state` хранится в таблице `oauth_states`
(owner-scoped, одноразовый). Токены (access + refresh + expires_at) шифруются в
SecretStore, в `connections` добавлены `auth_type` и `expires_at`. При истечении
токен обновляется через `refresh_token`. В пикере источника — две кнопки
(«Войти через Яндекс» / «Через токен»), в карточке — бейдж `OAuth`/`Токен`.
Callibri остаётся manual.

**Scopes:** `direct:api metrika:read login:info` (реальный scope Метрики — `metrika:read`,
не `metrica:read`); переопределялось `YANDEX_PROVIDER_SCOPES`.
**Уточнение (D063):** с 2026-12-07 переменная `YANDEX_PROVIDER_SCOPES` не читается —
scope задаётся per-source в реестре `oauth_apps`; в production её нет.

**Последствия:** `auth/yandex_provider.py`, `storage/cabinet.py`, `storage/db.py`,
`mcp/server.py`, `ui/cabinet.py`, `static/theme.css`, `tests/test_oauth_provider.py`.
Тестов — 98. Живой consent не проходился: callback проверен моками обмена кода;
для production нужно добавить redirect URI `…/oauth/yandex-provider/callback`
в приложение Яндекс OAuth.

---

## D045 — Несколько администраторов (2026-12-03)

**Контекст:** администратор был один — дефолт `demo-owner`; роль хранилась только в env,
добавить второго можно было лишь правкой строки.

**Решение:** `auth/admins.py`: env-список `MAIS_MCP_ADMIN_OWNERS` (разделители `, ; пробел`)
объединяется с таблицей `admins`. Добавлять/убирать администраторов можно на `/admin/system`
(только для админов), env-админов из UI убрать нельзя. `/admin/users` показывает роль.
`admin` добавлен в env-дефолт (`deploy/*.sh`, `.env.example`) и в таблицу `admins`.

**Последствия:** `auth/admins.py`, `storage/db.py` (`admins`), `mcp/server.py`
(`/admin/system`, POST `/admin/system/admins`), `ui/render.py` (`users_page` c ролью),
`tests/test_admins.py`. Тестов — 106.

---

## D046 — Публичная страница /status (2026-12-03)

**Контекст:** ссылка «Статус» вела на `/healthz` через порт 8443 (Tailscale Funnel);
это не MCP-требование и не стандартный адрес — агенты `/healthz` не проверяют.

**Решение:** `/status` — публичная страница статуса в стиле status.opencode.ai:
общий статус, платформа (Web, MCP API, Status API), 4 источника (live/fixture,
последний успех/ошибка), легенда, инциденты за 90 дней из `audit_events` (только
провайдерские сбои). `/healthz` остаётся машиночитаемым JSON и упоминается только
на странице статуса. Ссылка в футере лендинга ведёт на `/status`, `:8443` из UI убран.

**Последствия:** `reports/public_status.py`, `ui/render.py` (`public_status_page`),
`static/theme.css`, `mcp/server.py`, `tests/test_status.py`; тестов — 110.

---

## D047 — Публичная страница /data (2026-12-03)

**Контекст:** у opencode.ai/data — открытая аналитика использования моделей. У нас
единица — интеграция, а не модель.

**Решение:** `/data` — публичная страница «Данные интеграций»: сводка за 7 дней,
stacked-график вызовов по дням (окно от первого дня с данными, минимум 3 дня),
топ интеграций (вызовы, доля, Δ), топ-10 действий, надёжность (ok / ошибки
провайдера), таблица по дням и методика. Данные — `audit_events` с `action_id`
источника; без owner, аргументов и клиентов. JSON: `/data/index.json`.
Ссылка «Данные» в футере лендинга.

**Последствия:** `reports/public_data.py`, `ui/render.py` (`data_page`),
`static/theme.css`, `mcp/server.py`, `tests/test_data.py`, `storage/db.py`
(`MAIS_MCP_SKIP_LEGACY` для тестов). Тестов — 114.

---

## D048 — /data → админка и редизайн под референс (2026-12-03)

**Контекст:** страница данных была публичной и слишком упрощённой относительно
opencode.ai/data.

**Решение:** `/data` перенесена в админку: `GET /admin/data` (только суперпользователи,
иначе 403), JSON — `/admin/data.json`. Публичные `/data` и `/data/index.json` отдают 301
на админские URL. Ссылка «Данные» убрана из публичного футера и добавлена в сайдбар
кабинета для админов. Дизайн переработан: hero с updated/бейджем, 4 карточки метрик,
stacked SVG-график с табами «По дням / По неделям / Доля», таблицы действий и
надёжности, календарь активности, блок методики. Онбординг на странице скрыт.

**Последствия:** `ui/render.py` (`data_page`, SVG-хелперы), `ui/cabinet.py` (nav+shell),
`mcp/server.py` (роуты), `static/theme.css`, `static/cabinet.js` (табы),
`reports/public_data.py` (weekly/accounts/errors), `tests/test_data.py`. Тестов — 117.

---

## D050 — Веб-слой на Flask + Jinja2 + Waitress (2026-12-03)

**Контекст:** весь HTTP-слой был самописным (`http.server`, ручной роутинг, строки
вместо шаблонов, своя статика и cookies).

**Решение:** приложение переведено на Flask 3.1 + Jinja2 + Waitress (WSGI, 16 потоков).
Доменная логика (`mais_mcp/`, `storage/`, `auth/`, `reports/`, `catalog/`) не менялась.
`webapp/app.py` — фабрика приложения и маршруты; `templates/` — Jinja-шаблоны
(публичный base, логин, токен-логин, документация, правовые, кабинет).
Сессии остались серверными (SQLite, 30 дней, скользящее продление), cookie
ставится через общий `session_cookie()`. MCP `/mcp` — Flask-роут с bearer-токеном.
`deploy/public.sh` и `deploy/preview.sh` запускают `waitress-serve app:app`.
Legacy `mcp/server.py` оставлен для старых тестов и stdio-режима.

**Последствия:** `webapp/`, `app.py`, `requirements.txt` (Flask/Jinja2/Waitress),
`deploy/*.sh`, `tests/test_flask_app.py`. Тестов — 127.

---

## D051 — Завершение миграции: Flask-native архитектура (2026-12-03)

**Контекст:** после первого этапа оставались Python-генераторы страниц, самописные
сессии и `mcp/server.py`.

**Решение:** веб-слой полностью на Flask 3.1 + Jinja2 + Waitress + Flask-WTF.
`webapp/` — фабрика (`create_app`), конфиг, `security` (login/admin декораторы),
blueprints `public`, `auth`, `cabinet`, `admin`, `api`, `oauth`, `mcp`.
Все страницы — Jinja-шаблоны (`layouts/`, `partials/`, `public/`, `cabinet/`, `admin/`),
в Python HTML не осталось. Сессии — нативная Flask signed-cookie (30 дней, permanent),
CSRFProtect на формах и JSON API (JS шлёт `X-CSRFToken`). Удалены `mcp/server.py`,
`admin.py`, `ui/render.py`, `ui/cabinet.py`; stdio вынесен в `mcp/stdio.py`,
`python -m mais_mcp --transport http` запускает waitress.
Тесты переведены на Flask test client; устаревшие тесты старого handler удалены.

**Последствия:** +Flask-WTF/WTForms в requirements; `deploy/*.sh` запускают waitress;
`MAIS_MCP_COOKIE_SECURE=1` в публичном деплое. Тестов — 94. Двухшаговый Callibri (`/api/callibri/verify` → `/api/callibri/connect`)
живёт в кабинете: проверка `/get_sites`, выбор `site_id`, токен шифруется, при удалении подключения файл секрета удаляется.


---

## D052 — Яндекс-вход: одноразовый код и повторный callback (2026-12-03)

**Симптом:** после возврата с Яндекс ID `/auth/yandex/callback` отдавал 400
`Yandex OAuth error: token HTTP 400`.

**Причина:** код подтверждения Яндекса одноразовый (TTL 10 минут). В 12:36:50 МСК
код был успешно обменян (`users.updated_at`), а повторный запрос с тем же кодом
получил `invalid_grant` («Code has expired»). Повторный callback возможен при
обновлении/повторе навигации браузером или прокси.

**Решение:** callback идемпотентен. Успешный обмен записывается в `oauth_codes`
(хранится только SHA-256 кода, 15 минут); повтор с тем же кодом сразу ставит сессию
и редиректит в кабинет, не обращаясь к Яндексу. State-cookie удаляется после любого
ответа. Если state уже удалён, но сессия есть, — редирект в `/integrations`.
Технический код ошибки Яндекса (`invalid_grant` и т.п.) показывается на странице.
Каждая попытка пишется в `runs/oauth.log` (fingerprint кода, event, UA; сам код не пишется).

**Дополнение (2026-12-03):** редиректы на `/login` для закрытых страниц отдают `302` +
`Cache-Control: no-store`. Ранее использовался `301`, который браузеры кешируют: после
визита без сессии `/admin/data` мог навсегда уводить на `/login`. Пункт «Данные» в меню
кабинета выводится только администраторам (`admin_store.is_admin`), прямой заход
не-админа на `/admin/data` — `403`.

---

## D053 — Закрытые страницы: возврат после входа и сброс кеша (2026-12-03)

**Симптом:** `/admin/data` уводил на `/login`, затем на `/integrations`, и цикл повторялся.

**Причина:** старые ответы `301 /login → /integrations` (и `301 /integrations → /login`)
остались в HTTP-кеше браузера. Без сессии сервер отдаёт редирект на вход, браузер
подставляет закешированный 301 и замыкает цикл.

**Решение:** все редиректы на вход — `302` + `Cache-Control: no-store`; закрытая
страница ведёт на `/login?next=<путь>&reset=1`. Логин возвращает на `next` (только
локальный путь, open redirect отклоняется). `/login?reset=1` отдаёт
`Clear-Site-Data: "cache"` — браузер один раз очищает закешированные 301 этой версии.
Ссылки «Войти» на публичных страницах ведут на `/login?next=/integrations&reset=1`.
Пункт «Данные» — только админам; прямой заход не-админа — `403`.

---

## D054 — Дизайн-система шаблонов (2026-12-03)

**Контекст:** после перехода на Flask/Jinja шаблоны были отдельным слоем, но
оставались мёртвые дубли, повторяющаяся разметка, инлайновые стили и один
CSS-файл на 680 строк.

**Решение:** шаблоны стандартизированы. Удалены 7 неиспользуемых шаблонов в корне.
Добавлены `layouts/` (4), `partials/` (9), `components/` (`ui`, `forms`, `modals`).
Страницы кабинета/админки переведены на макросы `page_header`, `badge`,
`empty_state`, `modal`, `field`, `textarea`, `csrf`. Навигация вынесена в
`webapp/navigation.py`, добавлен context processor (`site_name`, `current_year`).
CSS разложен на `tokens`, `base`, `components`, `pages/*`; `static/theme.css`
собирается `scripts/build_css.py` (есть `--check`). Добавлены stylelint
(конфиг корректности, без форматирования) и `docs/templates.md`.
Тесты: `StrictUndefined` для всех страниц, макросы, сборка CSS.
Визуальная проверка: login/docs — 0 отличающихся пикселей, landing — 14 пикселей
сглаживания, status — только динамические метки времени.

---

## D055 — Дизайн-система на визуальном языке OpenCode (2026-12-04)

**Контекст:** владелец выбрал почти пиксельную близость к opencode.ai,
нейтральный акцент и дизайн-систему внутри проекта (без отдельного фреймворка).

**Что взято:** нейтральная шкала и семантические токены из `@opencode/ui`
(MIT, `packages/ui/src/styles/tokens`), типографика Inter + JetBrains Mono,
body 15px, mono-подписи, радиусы 3/5/8px, тонкие границы, `light-dark()`.
Шрифты Self-hosted (OFL), лицензии в `static/fonts/`.
Лендинг перестроен в редакционную схему: левый индекс, крупный заголовок,
двухколоночные секции, карточки источников, таблицы, evidence, цифры,
гигантский wordmark в футере. Документация получила левое содержание и id
заголовков (`md_toc`). Кабинет, данные и статус переведены на те же токены.

**Что не делали:** не копировали логотип/wordmark/ассеты OpenCode; не строили
Bootstrap-подобный фреймворк; не подключали SolidJS-пакет `@opencode/ui`
(он не совместим с Jinja). Дизайн-система остаётся в проекте: tokens + CSS +
Jinja-макросы + docs.

**Последствия:** добавлены 435 КБ шрифтов; `light-dark()` требует современного
браузера; тема по умолчанию системная; 136 тестов.


---

## D056 — Ревизия дизайн-системы и справочник компонентов (2026-12-04)

**Контекст:** после перевода на язык OpenCode нужно было проверить нативность
структуры Flask + Jinja2 и собрать страницу со всеми компонентами.

**Оптимизации:**
- `webapp/markdown.py`: `md_render()` отдаёт HTML и TOC за один проход; docs-view
  больше не парсит Markdown дважды. TOC корректно пропускает code fences.
- Табы вынесены из `static/cabinet.js` в общий `static/ui.js`; добавлен
  компонент `.tabs` и демо на `/design`. Данные продолжают работать.
- `forms.field` поддерживает `id`, `min`, `max`, `step`, `pattern`, `disabled`;
  label связывается через `for`. `ui.button` поддерживает `disabled`.
- `.modal:not([hidden])` показывает модалку и вне `.admin-shell`.
- CSS разделён: `pages/docs.css`, `pages/design.css`; сборка и тест покрытия
  исходников обновлены.
- Шрифты Inter и JetBrains Mono предзагружаются в layout.
- `form-error`, `aria-invalid`, `btn:disabled` перенесены в `components.css`.

**Страница:** `/design` — токены, типографика, отступы, кнопки, бейджи, формы,
карточки, таблицы, табы, пустое состояние, модалка, код, иконки, доступность.
Ссылка — в футере и в документации.

**Проверки:** 136 тестов, build --check, stylelint; `/`, `/docs`, `/design`,
`/status`, `/login`, `/login/token` — 200, без console errors; шрифты
`document.fonts.check` — true; тема system→light→dark→system; табы данных
переключаются.

---

## D057 — Публичный URL: Caddy + Tailscale-сертификат (2026-12-04)

**Симптом:** `https://ocs-vps.tailde2bf2.ts.net` не открывался в браузере на
устройстве в tailnet, при этом публичный Funnel 443 и `:8443` отвечали 200.

**Причина:** на порту 443 слушает Caddy (для `ai.mais.agency`). Устройства в
tailnet резолвят `ocs-vps…ts.net` в `100.75.118.96`, попадают в Caddy, а у Caddy
нет сертификата для этого имени: `cert access denied` → TLS internal error.
Публичный Funnel 443 обслуживается Tailscale и работает; tailnet `:8443` тоже.

**Решение:** в `/etc/caddy/Caddyfile` добавлен сайт
`ocs-vps.tailde2bf2.ts.net` со статическим Tailscale-сертификатом
(`/etc/caddy/certs/`) и `reverse_proxy 127.0.0.1:18773`. Caddy перезагружен.
Сертификат обновляется ежемесячно:
`/usr/local/sbin/mais-mcp-cert-renew` + `/etc/cron.d/mais-mcp-cert-renew`
(`tailscale cert --min-validity=720h` и `systemctl reload caddy`).

**Почему не внешний IP:** `87.242.118.115` — динамический адрес за NAT;
прямая публикация потребовала бы проброса портов, отдельного TLS и обошла бы
Caddy/Funnel. Домен `mcp.mais.agency` уже резолвится на сервер и может быть
добавлен в Caddy позже, если нужен брендовый URL.

**Проверка:** tailnet 443 — 200, public 443 — 200, `ai.mais.agency` — 302;
страница открывается в браузере; `/docs`, `/design`, `/status` — 200.

---

## D058 — Графики данных в стиле OpenCode (2026-12-04)

**Проблема:** старые графики были stacked area с сеткой и пастельными цветами;
на opencode.ai/data — плотные стековые бары с яркими сериями, подписями
тоталов и дат, hover-подсказками.

**Решение:** `webapp/charts.py::svg_stacked` переписан на **вертикальные
стековые бары**. Режимы:
- `area` — дневные бары;
- `bars` — недельные;
- `share` — 100% стек.
Добавлены: подписи тоталов и дат над барами (выравнивание по слотам),
базовая линия без сетки, `data-date/data-total` и `data-code/data-value` на
сегментах, `<title>` и кастомный `.chart-tooltip` в `ui.js`.
Палитра источников — яркая (`#ed6aff`, `#ff8904`, `#51a2ff`, `#00bc7d`).
Карточки серий под графиком работают в обе стороны: наведение на карточку
подсвечивает ряд во всех барах, наведение на сегмент подсвечивает карточку;
клик закрепляет выбор. Невыбранные сегменты становятся серыми
(`grayscale(1)`), выбранный сохраняет цвет. Наведение на столбец подсвечивает
фон столбца и затемняет остальные столбцы, не отдельные сегменты; наведение
на сегмент скрывает фон столбца и оставляет цветным только этот сегмент. При наведении показывается
плавающая легенда (`.chart-tooltip`): цветовые метки не меняются, у
невыбранных строк серый текст, у выбранной — основной. По оси времени
движется подпись-курсор с датой и тоталом, статические подписи скрываются.
На `/design` показывается 30-дневный демо-ряд с переключением day/week/share;
на реальной странице добавлена заметка «история с … · активных дней …»,
потому что данных пока мало (5 дней).

**Проверки:** 136 тестов, build --check, stylelint; `/design` и `/admin/data`
рендерятся, tooltip показывается, tab’ы переключаются, console errors — 0.

---

## D059 — Карточки как отдельный компонент (2026-12-04)

**Решение:** добавлен базовый `.card` с тремя размерами через `data-size`:
`compact` (72px), `default` (96px), `featured` (154px). Макрос
`ui.card(title, text='', size='default', meta='')` с `caller` для футера/действий.
Стили: поверхность `--card`, граница, радиус 8px, hover/focus, `.is-active`.
На `/design` — секция «Карточки» с тремя размерами, кодом и примерами панелей.
Тест макроса и экранирования добавлен.

---

## D060 — SVG-атлас иконок сервисов (2026-12-04)

**Решение:** иконки сервисов собраны в один SVG-спрайт
`static/icons/atlas.svg` и доступны через макрос
`ui.icon(name, size=24, cls='')`:
`<svg class="icon"><use href="/static/icons/atlas.svg#service-direct"></use></svg>`.
Символы: `service-direct`, `service-metrica`, `service-wordstat`,
`service-callibri`, `service-yandex-id`, плюс UI-иконки
`ui-activity`, `ui-folder`, `ui-key`, `ui-plug`, `ui-check`, `ui-arrow-right`.

Страница-атлас: `/icons` — сетка иконок, ID, сниппеты и ссылка на спрайт.
Иконки используются на лендинге, в кабинете (`/integrations`) и в
`/design#icons`.

**Источники:** Metrica и Callibri — из `atlas-mcp.ru/source-icons`;
Direct, Wordstat и Yandex ID — векторные марки по официальным логотипам.
Логотипы не перекрашиваются; для UI-иконок используется `currentColor`.

**Проверки:** 136 тестов, build --check, stylelint; `/icons` — 200,
11 карточек, спрайт подключается, console errors — 0.

---

## D061 — Live-волна: транспорт, ошибки, реестр, квоты (2026-12-05)

**Контекст:** после product shell (D050–D060) ядро работало на фикстурах и
legacy-адаптерах. Нужен был production-контур чтения: реальные Yandex API,
типизированные ошибки, единый реестр действий, курсоры/контекст по контракту
Atlas и дневные квоты. Внешние доступы при этом оставались заблокированы.

**Решение (сводно по волне):**
- **Транспорт.** Direct — API v5 `api.direct.yandex.com/json/v5/<service>`:
  `{"method": "get", "params": …}`, Reports — `{"params": …}` без `method`;
  sandbox-база переключается `MAIS_MCP_DIRECT_BASE`. Общий
  `providers/yandex/common.py::request_json` добавляет `Authorization`,
  `Accept-Language: ru`, `Client-Login` и таймаут 30 с. Metrica — REST
  `api-metrika.yandex.net` (`/management/v1/counters`, `/stat/v1/data`).
  Wordstat — `searchapi.api.cloud.yandex.net/v2/wordstat/*` (folderId), XmlRiver —
  отдельный backend через `MAIS_MCP_WORDSTAT_BACKEND=xmlriver`. Callibri —
  `api.callibri.ru`, окна `site_get_statistics` ≤ 7 дней, PII маскируется.
- **Ошибки.** HTTP и коды провайдеров сводятся к типам `invalid_input`,
  `reauth_required`, `forbidden`, `not_found`, `conflict`, `quota_exceeded`,
  `provider_error`, `provider_unavailable`, `provider_unsupported` с
  `retryable`, `request_state` (`not_sent`/`sent`) и `stage`. Ответ провайдера с
  HTTP 200 и телом `error` не считается успехом. Секреты вырезаются из текстов
  ошибок.
- **Реестр.** `providers/registry.py::backend_for(source)` — ленивые импорты;
  `method_for(action_id)` маршрутизирует `read` без расширения фасада. Неизвестное
  действие/источник даёт предсказуемую ошибку, а не тихую фикстуру.
- **Контракт.** `list_integrations` и `search_actions` получили `cursor` /
  `next_cursor` / `partial`; контекст — `include_context`; знание хранится в
  SQLite с TTL и проверяется до `execute_action`; API-токены проверяют
  `expires_at`/`revoked_at`; OAuth-подключения обновляются по `refresh_token`, при
  невозможности — `reauth_required`.
- **Квоты.** Дневные лимиты и rate limits (Task 12) считаются по `usage_events`;
  превышение — `quota_exceeded` до вызова провайдера.
- **Статус.** `/status` и `/reports` берут live/fixture/blocked из фактического
  состояния; источник без credential никогда не показывается `operational`.

**Альтернативы:** оставить legacy `LiveBackend` и фикстуры — отклонено: нельзя
проверить ошибки, пагинацию и квоты. Подставить фикстуру при ошибке провайдера —
отклонено: это маскировало бы `blocked`. Расширить фасад инструментами на каждое
действие — запрещено D002.

**Последствия:** live-код готов для четырёх источников; фактические live-ответы
на 2026-12-05 не получены (все `blocked`), поэтому `live_sources=0`,
`live_scenarios_passed=0` в `metrics.yaml`. Запись по-прежнему `write_disabled`.

**Проверки на 2026-12-05:**
- `.venv/bin/python -m unittest discover -s tests` → `Ran 385 tests ... OK`.
- `scripts/build_css.py --check` → `static/theme.css собран из слоёв`;
  `scripts/lint_css.sh` → exit 0.
- `scripts/live_smoke.py --source direct --source metrica --source wordstat --source callibri --json`
  → 4 × `blocked` (нет ключа шифрования / `YANDEX_FOLDER_ID`).
- `curl /healthz` → `200`; `curl -X POST /mcp` без Bearer → `401`.
- `tests/test_provider_errors.py`, `tests/test_contract_parity.py`,
  `tests/test_connection_lifecycle.py`, `tests/test_quotas.py` — зелёные.

---

## D062 — Биллинг: фиксированная подписка, units по действиям, Альфа-Банк (2026-12-07)

**Контекст:** после live-волны (D061) понадобился коммерческий контур: тарифы,
лимиты, платежи, кабинет владельца и админский обзор. Ограничение по числу
интеграций не отражает стоимость провайдерских вызовов, а безлимит не даёт
защиты от перерасхода. Нужен счётчик, понятный пользователю до вызова.

**Решение:**
- **Фиксированная подписка** на 30 дней (не календарный месяц): месячное окно
  начинается в `period_start`, продление — на ту же дату (анниверсари).
- **Free — только дневное окно**, 20 units в сутки MSK. Недельного и месячного
  окон у Free нет; запись, отчёты и платный Wordstat недоступны.
- **Три платных тарифа** с тремя окнами (день/неделя/месяц): Старт 690 ₽
  (100/400/1 200), Про 1 290 ₽ (300/1 200/4 000), Агентство 2 990 ₽
  (1 000/4 000/15 000 units). Цены — из `billing/plans.py`, единственного
  источника для `/pricing`, `/billing`, лендинга и БД.
- **Интеграции безлимитны на всех тарифах.** Лимит считается по действиям:
  discovery — 0, простой read — 1, тяжёлые чтения — 2–5, `prepare`/`execute` —
  5, `status`/`reconcile` — 0 (`billing/units.py`).
- **Учёт — `usage_events`**, а не токены и не тела запросов: owner, время,
  action, source, units, cost, outcome. `audit_events` остаются журналом
  действий и не дублируются.
- **Альфа-Банк Интернет-эквайринг (RBS):** `register.do` /
  `getOrderStatusExtended.do`, callback `POST /billing/callback/alfabank`,
  сверка суммы с тарифом, идемпотентная активация и повторная проверка
  статуса через API. Провайдер изолирован в `billing/alfabank.py`.
- **Extra Usage выключен** (`MAIS_MCP_EXTRA_USAGE_ENABLED=false`): в этой волне
  `extra_usage=true` отклоняется, докупка units не реализована.
- **Enforcement за флагом** `MAIS_MCP_BILLING_ENABLED=false`: страницы и учёт
  работают, тарифные лимиты и уведомления включаются только явным решением
  владельца. Когда флаг включён, тарифные окна авторитетны, а legacy
  request-caps и дневной Wordstat-лимит не применяются, чтобы не перекрывать
  оплаченный тариф; остаётся только денежный cost-cap. Когда флаг выключен,
  legacy-лимиты действуют как раньше.
- **Не зависит от флага:** 20 API-токенов на owner и локальный rate limit
  10 запросов/секунду на owner (`window: "second"`) действуют всегда — это
  анти-abuse предохранители, а не тарифные окна.

**Альтернативы:**
- *Лимит по числу интеграций* — отклонён: не связан с ценой провайдерских
  вызовов, наказывает за подключения и не ограничивает тяжёлые отчёты.
- *Полный безлимит* — отклонён: нет защиты от перерасхода и abuse, нельзя
  показать ценность платных тарифов.
- *Токенная тарификация* — отклонена: токены непрозрачны пользователю, зависят
  от формата ответа и не совпадают с нашими затратами на API.
- *YooKassa / Stripe* — отклонены: нужна РФ-специфика (рубли, 54-ФЗ, чеки,
  возвраты) и отношения с банком владельца; Stripe недоступен для РФ-мерчанта.

**Последствия:** существующие пользователи получают Free лениво при первом
обращении; backfill из `audit_events` не делается, история `/billing`
начинается с даты включения. Платёжный live-контур **blocked**: в worktree нет
merchant-доступа Альфа-Банка, а чеки, возвраты и 54-ФЗ не подтверждены банком;
до этого платежи не запускаются. `/pricing`, `/billing` и `/admin/billing`
доступны, но production пока отдаёт старую сборку (`404` на эти пути).

**Уточнения финальной волны (2026-12-07):**
- Продление не автоматическое: оплаченный период заканчивается в `period_end`,
  продолжение — только после новой оплаты. За 3 дня до конца пишется
  уведомление `renewal_due` (дедупликация на подписку/сутки MSK), а на
  `/billing` явно сказано, что автосписания нет.
- Раннее продление того же тарифа продлевает `period_end` на 30 дней, а не
  начинает период заново от `now`; месячное окно идёт 30-дневными циклами от
  исходной даты.
- Отложенный downgrade без успешной оплаты этого тарифа в текущем периоде
  уходит на Free в `period_end`; `pending_plan_code` сохраняется как намерение
  на `/billing` и активируется более поздним платежом.
- `past_due` за неуспешную оплату того же тарифа открывается только в окне
  `[period_end - 3 дня, period_end + 3 дня]`, а не в любой момент периода.
- Возврат банка (orderStatus 4) помечает платёж `refunded`; выручка и
  `payments_30d` учитывают только `succeeded`.
- `billing_accounts.balance_rub` показывается на `/billing` как доступный
  кредит. Он будет применён к следующей оплате, когда появится инициация
  платежа; отдельного пути списания кредита в этой волне нет.

**Блокеры включения платежей (записано, не строилось):**
- **I1 — нет маршрутов инициации/подписки/отмены.** Кабинет не создаёт платёж
  и не управляет подпиской; доступны только callback и read-only страницы.
- **I8 — активация только по callback банка.** Нет сверки на возврате
  пользователя (`return_url`); доверять только callback и `getOrderStatus`.
- Оба блокера упираются в merchant-доступ Альфа-Банка и 54-ФЗ (чеки, возвраты).
  До подтверждения банком непроверяемые банковские сценарии не реализуются.

**Проверки на 2026-12-07:**
- `.venv/bin/python -m unittest discover -s tests` → `Ran 763 tests ... OK`.
- `scripts/build_css.py --check` → `static/theme.css собран из слоёв`;
  `scripts/lint_css.sh` → exit 0.
- Локально: `/pricing` → 200 (4 тарифа), `/billing` → 302 гость / 200 владелец,
  `/admin/billing` → 403 не-админ / 200 админ.
- Free: 20 units разрешены, 21-й — `quota_exceeded` с `window=daily`,
  `reset_at` в ISO UTC.
- Публично: `GET /pricing|/billing|/admin/billing` → `404`, `/healthz` → `200`.

---

## D063 — Реестр OAuth-приложений и per-source scope (2026-12-07)

**Контекст:** Direct и Metrica подключались через одно приложение провайдера с общим
набором scope. Нельзя было выдать каждому источнику своё приложение, отдельно
выключить источник и ротировать секрет без правки `.env`; пользователь мог привязать
к своей сессии чужой Яндекс-аккаунт. Нужен реестр приложений, общий callback и
проверка владельца при подключении.

**Решение:**
- **Реестр `oauth_apps`** — таблица `source, client_id, secret_enc, scopes, enabled,
  updated_at, updated_by`. Источники: `direct`, `metrica`, `disk`, `audience`.
  `client_id` публичен; `secret_enc` — только Fernet-шифртекст, ключ остаётся
  локальным (`MAIS_MCP_TOKEN_ENCRYPTION_KEY` / `.secrets/encryption.key`). Плоский
  секрет не пишется в БД, audit, ответы и шаблоны.
- **Приоритет `get`:** строка реестра → env `YANDEX_<SOURCE>_CLIENT_ID/SECRET` →
  legacy env `YANDEX_PROVIDER_CLIENT_ID/SECRET` (только direct/metrica) → legacy
  файл `.secrets/yandex-oauth-app.enc` (только direct/metrica) → «не настроено».
  Существующая строка авторитетна: пустой или нечитаемый `secret_enc` даёт
  `configured=false`, а не подстановку env-пары, чтобы не переключить приложение
  молча. `enabled=0` — жёсткая блокировка без какого-либо fallback.
- **Один callback на все приложения:**
  `{MAIS_MCP_PUBLIC_BASE}/oauth/yandex-provider/callback` (переопределяется
  `YANDEX_PROVIDER_REDIRECT_URI`). `state` хранит owner, source и
  `integration_id`; source берётся из `state`, а не из query. Web-приложения
  источников зарегистрированы с этим callback (2026-12-07).
- **Токены per-connection.** `connections` получает `auth_type`, `expires_at` и
  `oauth_client_id`; токены принадлежат конкретному owner+connection.
  `oauth_client_id` фиксирует, каким приложением выдан `refresh_token`, и
  `refresh` использует его, даже если админ уже заменил приложение источника:
  ротация не ломает подключения, у которых id уже записан. Пустой legacy
  `oauth_client_id` привязывается лениво на первом refresh: сначала пробуется
  legacy-файл `.secrets/yandex-oauth-app.enc`, которым был выдан refresh-токен,
  и только если файла уже нет — текущее приложение источника; выбранный
  client_id сохраняется в `connections.oauth_client_id`. Записанный legacy-id
  резолвится точным совпадением в тот же файл и на последующих refresh.
  Выключенная строка реестра — жёсткая блокировка и для пустого id: legacy-файл
  её не обходит. Непустой id обязан резолвиться — в приложение источника, в
  legacy-файл с тем же id или в другое настроенное приложение реестра. Если
  приложение выключено, id не резолвится, файл удалён или refresh отклонён —
  `reauth_required`, а не тихая подмена приложения.
- **Scope по источникам.** direct: `direct:api login:info`; metrica:
  `metrika:read login:info`; disk: `cloud_api:disk.read/write/info login:info`;
  audience: `audience:read login:info` (свободный ввод с предупреждением).
  Админ выбирает только известный набор scope; дубликаты удаляются.
  `login:info` — единственный доступ к личности, нужен только для сверки
  владельца, не для данных сервиса. Для включённого приложения `save()`
  отклоняет набор без `login:info`: без него любое согласие заканчивалось бы
  `502`. `YANDEX_PROVIDER_SCOPES` из D044 больше не читается — scope задаётся
  per-source в реестре; в production этой переменной нет.
- **Привязка к владельцу.** Callback после обмена кода вызывает
  `login.yandex.ru/info`, нормализует логин и сравнивает с
  `session["yandex_login"]` (fallback — owner сессии). `unknown` логин → `502`;
  несовпадение или нестандартный логин → `403`. Проверка стоит до создания и до
  переподключения, поэтому чужой аккаунт не может ни добавить connection, ни
  перезаписать токены существующего. Для админа правило то же — привилегий нет.
  Приложение входа (`mais-mcp-login`) остаётся отдельным от провайдерских; вход
  использует `force_confirm=yes` и разбирает `error` из callback.
- **Админка без impersonation.** `GET/POST /admin/oauth-apps` — просмотр,
  сохранение/замена секрета, выбор scope, включение/выключение, показ общего
  callback и статуса (`настроено`, `из env`, `из файла`, `выключено`,
  `не настроено`, `секрет не читается`; внутренний `origin` —
  `db`/`env`/`legacy`/`legacy_file`/`disabled`/`none`). Поле секрета никогда
  не перерисовывается: пустое значение =
  «не менять». `GET /admin/users/<owner>` — read-only карточка интеграций,
  подписки и usage; `connection_id`, `token_ref` и токены в шаблон не попадают,
  POST → `405`.
- **Direct — два приложения.** `yandex-direct-api` — owner-приложение API-типа с
  одобренным доступом к Direct API; `yandex-direct` — Web-приложение с общим
  callback, `login:info` и `direct:api`, используемое для пользовательских
  интеграций. Для Web-ClientID нужна отдельная заявка на доступ к Direct API;
  до её одобрения Direct может отвечать error 58, и это внешний блокер, а не
  ошибка реестра.

**Альтернативы:**
- *Одно общее приложение провайдера* — отклонено: один набор scope, ротация
  ломает все источники, нельзя выключить источник отдельно.
- *Только шифрованные файлы per-source без реестра* (вариант A) — отклонён
  владельцем: нет UI, сложнее аудит и ротация.
- *Хранить `client_secret` открытым текстом в SQLite* — запрещено AGENTS и
  моделью угроз: допустим только шифртекст при локальном ключе.
- *Fallback на env при нечитаемом секрете в БД* — отклонён: молчаливая смена
  приложения ломает consent и identity при refresh.
- *«Войти как пользователь» для просмотра его интеграций* — отклонено: нужен
  read-only обзор без impersonation и без токенов.

**Последствия:** legacy env и `.secrets/yandex-oauth-app.enc` продолжают работать
для direct/metrica, пока в реестре нет строки. Старые подключения с пустым
`oauth_client_id` обновляются через legacy-файл и лениво закрепляются за ним,
поэтому удалять файл можно только после refresh/переподключения всех старых
подключений. Ротация ключа шифрования требует заново сохранить секреты в
админке: `save` не включает приложение с нечитаемым старым шифртекстом и
отклоняет смену `client_id` без нового секрета. Приложения `disk` и `audience`
есть в реестре, но в фасаде, каталоге и провайдерском реестре не появляются до
отдельного решения P5. Live-согласие в этом worktree **не выполнялось**: нет
ключа шифрования и credential, поэтому OAuth live-контур остаётся
непроверенным; секреты в документацию не попадают.

**Проверки на 2026-12-07:**
- `.venv/bin/python -m unittest discover -s tests` → `Ran 870 tests ... OK`.
- `scripts/build_css.py --check` → `static/theme.css собран из слоёв`;
  `scripts/lint_css.sh` → exit 0.
- `tests.test_oauth_apps`, `tests.test_oauth_provider`, `tests.test_oauth_isolation`,
  `tests.test_admin_oauth_apps`, `tests.test_login_oauth`, `tests.test_admin_users`
  — зелёные.

---

## D064 — Яндекс Диск как P5-источник (2026-12-07)

**Контекст:** владелец открыл P5 и попросил добавить Яндекс Диск, включая Документы и
Таблицы. Публичного API к содержимому `docs.yandex.ru`/`tables.yandex.ru` не найдено;
владелец решил, что Документы и Таблицы = файлы на Диске.

**Решение:** источник `disk` в `list_integrations` с OAuth-приложением `yandex-disk`
(scopes `cloud_api:disk.read/write/info`, `login:info`) и общим callback. Действия:
`disk.files.list`, `disk.files.metadata`, `disk.files.read_text`, `disk.files.download_url`,
`disk.files.upload_url`, `disk.files.mkdir`, `disk.files.upload_text`. Бинарное содержимое
не проходит через MCP: для файлов отдаются короткоживущие pre-signed ссылки, помеченные
как capability и `content_trust: untrusted`. Запись (`mkdir`, `upload_text`) идёт только
через `prepare`/`execute` и `write_enabled`. `site_id` не используется, `account_ref` =
Яндекс-логин OAuth.

**Последствия:** `providers/yandex/disk.py`, 7 карточек каталога, `providers/registry.py`,
`storage/cabinet.SOURCES`, `billing/units.py`, `integrations/manifests/disk.json`
(`available: true`), тесты `tests/test_disk_live.py`. Fixture-набора для Диска нет:
в fixture-режиме действие вернёт типизированную ошибку, а не выдуманные данные.

---

## D065 — Яндекс Аудитории как P5-источник (2026-12-07)

**Контекст:** владелец открыл P5 для Яндекс Аудиторий. API официально документирован
(`https://yandex.ru/dev/audience/ru/`), требует OAuth-токен и отдаёт сегменты, гранты,
пиксели, представителей и аккаунты.

**Решение:** источник `audience` с OAuth-приложением `yandex-audience`
(`audience:read`, `login:info`). В этой волне только чтение:
`audience.segments.list` (`GET /v1/management/segments`) и
`audience.accounts.list` (`GET /v1/management/accounts`). Создание и изменение
сегментов не включаем до отдельного подтверждения контрактов. API не отдаёт общее
число сегментов: `total` считается по странице, что явно указано в `limitations`.
Полигоны и прочие тяжёлые вложенные поля отбрасываются, `connection_id` обязателен.

**Последствия:** `providers/yandex/audience.py`, 2 карточки каталога,
`integrations/manifests/audience.json` (`available: true`), `providers/registry.py`,
units, тесты `tests/test_audience_live.py`. Весь ответ API помечается
`content_trust: untrusted`.

---

## D066 — MAX как P5-источник (2026-12-07)

**Контекст:** владелец попросил добавить мессенджер MAX обычным источником MAIS MCP:
в реестр интеграций, публичный фасад, кабинет и каталог действий. API снят с
`https://dev.max.ru/docs-api` (OBSERVED 2026-12-07): база
`https://platform-api2.max.ru`, заголовок `Authorization: <access_token>` без
префикса, часть методов отвечает HTTP 200 с `success:false`. Пункт P3 в
`docs/PRIORITIES.md` ранее описывал MAX как `kind: channel`; это решение владельца
меняет трактовку для текущей волны, не отменяя будущий channel-сценарий.

**Решение:** источник `max` (`available: true`, `oauth: false`,
`requires_connection: true`) с ручным подключением: бот-токен (`token`, secret,
`store_as: access_token`) и `chat_id` по умолчанию (identity). Действия:
`max.me.get`, `max.chats.get`, `max.chats.members`, `max.messages.list` — чтение;
`max.messages.send`, `max.messages.edit`, `max.messages.delete` — запись только
через `prepare` → подтверждение в чате → `execute` с тем же `intent_id` и
`summary_hash` → `status`. `GET /chats` не используется: с июня 2026 не
поддерживается. `max.messages.list` ограничен 100 сообщениями; тексты помечаются
`content_trust: untrusted`. `chat_id` в action input необязателен: без него берётся
`account_ref` подключения. Units: list 2, send/edit/delete 5, остальные 1.
Ошибки: 401 → `reauth_required`, 403 → `forbidden`, 404 → `not_found`,
429 → `quota_exceeded` с `retry_after`, 5xx и `success:false` → `provider_error`;
в публичную ошибку `success:false` попадает только код MAX, не текст ответа.

**Последствия:** `providers/max/live.py`, 7 карточек `catalog/actions/max.*.json`,
`integrations/manifests/max.json`, `SOURCE_ORDER` и `ACTION_METHOD`,
`_BACKENDS["max"]`, `billing/units.py`, маршрутизация `mais_mcp/handlers.py`,
`tests/test_max_live.py` и parity-ожидания реестра/фасада. Fixture-методов нет:
в fixture-режиме действие возвращает типизированную `provider_unavailable`, а не
выдуманный ответ. Live-статус `blocked`: токена в окружении нет, а домен использует
сертификат Минцифры, который может отсутствовать в доверенных на Linux; сетевой
тест не делался. Webhook `/subscriptions` и long polling `/updates` в контракт не
входят.

---

## D067 — Волна 1: migration runner, throttle, submit_many, планировщик, атомарный prepare (2026-12-08)

**Контекст:** аудит SQLite-слоя и горячего пути после изучения PocketBase. Ориентир
PocketBase, не зависимость; стек и 4 инструмента фасада не меняются.

**Решение (волна 1, все задачи смержены):**
- **A0:** реестр миграций `schema_migrations` (`storage/migrations.py`). Baseline v2
  соответствует текущей схеме; существующая БД с `user_version=2` получает запись
  baseline без повторного DDL. Каждая миграция в `BEGIN IMMEDIATE`, ошибка откатывает
  версию. `_init_once` читает реестр, `user_version` поддерживается равным максимуму.
- **B1:** запись `last_used_at` не чаще `MAIS_MCP_LAST_USED_INTERVAL_SECONDS` (60) на
  токен, in-memory LRU 4096, первый вызов пишет сразу.
- **B2:** `Writer.submit_many()` — список функций одним queue-item и одной транзакцией.
- **B3:** `jobs.IntervalJob` — без наложения тиков, исключение не убивает цикл,
  `MAIS_MCP_JOBS_ENABLED` по умолчанию false.
- **B4 (P0):** `IntentStore.prepare` — оба INSERT в одной `BEGIN IMMEDIATE`,
  конкурентный повтор возвращает существующий intent.

**Проверка:** `Ran 1136 tests in 46.680s — OK`. Load test 300 потоков, `--think-ms 1000`:
до волны 273 RPS / read p95 559 мс / prepare p95 419 мс; после 277 RPS /
read p95 427 мс / prepare p95 457 мс (разброс одного прогона; p50 без изменений).

**Последствия:** baseline больше не задаётся `SCHEMA_VERSION`; любое изменение схемы —
новая миграция ≥3. Старые intent-сироты остаются (миграция вне B4). Дублирование
`billing._write_transaction` и `db.write_transaction` — кандидат на следующую волну.

---

## D068 — Волна 2: индексы, кэш публичных данных, N+1 админки, один барьер телеметрии (2026-12-08)

**Контекст:** продолжение аудита SQLite/горячего пути (D067).

**Решение (все задачи смержены):**
- **A1:** миграция 3 с частичными индексами `subscriptions(period_end) WHERE status='active'`,
  `subscriptions(grace_until) WHERE status='past_due'`, `audit_events(owner,id)`,
  `audit_events(at)`. `_DUE_ROWS_SQL` — `UNION ALL` индексируемых веток, `grace_until`
  NULL/'' — отдельные equality-ветки. `check_limits` вызывает `expire_subscriptions`
  один раз (`current_subscription(..., expire=False)`). `token_stats` — sargable
  диапазон MSK-суток.
- **B5:** `/admin/users` без N+1: один expiry, подписки картой, `GROUP BY owner`
  для подключений и активности; GET не создаёт Free-строки. 2 пользователя 25→13
  запросов, 8 пользователей 65→13.
- **B6:** TTL-кэш `public_data.overview(days)` (45 с, env, thread-safe, bounded,
  ошибки не кэшируются).
- **C1:** usage и audit пишутся одним `submit_many(wait=True)`; `build_usage_write`
  и `build_event_write`; при `MAIS_MCP_TELEMETRY_ASYNC=0` — прежний синхронный путь.

**Проверка:** `Ran 1160 tests in 50.565s — OK`. Load test 300 потоков,
`--think-ms 1000`: 277 RPS, read p50/p95 = 40/435 мс, prepare p95 = 288 мс
(до волны 2: read p95 427, prepare p95 457; исходный baseline: 559/419).

**Последствия:** правило выбора текущей подписки продублировано в SQL админки
(`_CURRENT_PLANS_SQL`) — менять синхронно с `billing.service._CURRENT_ROW_SQL`.
`token_stats.today` теперь по MSK-суткам. Ошибка телеметрии логируется, а не
пробрасывается: исход вызова не зависит от записи аудита.

---

## D069 — C3: решение по SQLite/Postgres и `wait=False` (2026-12-08)

**Контекст:** после волн A1–C2 нужно решить по данным, нужны ли отказ от ожидания
телеметрии или переход на Postgres.

**Измерение:** 300 потоков, `--think-ms 1000`: 278 RPS, read p50/p95/p99 =
20/389/442 мс, prepare p95 365 мс, `busy-retry = 0`, ошибок 0. Синхронная телеметрия
(`MAIS_MCP_TELEMETRY_ASYNC=0`) даёт те же p95 в пределах разброса.

**Решение:** Postgres не вводить, `wait=False` не включать. Ни один триггер из
`docs/PRIORITIES.md` не сработал; хвост p95 не связан с блокировками SQLite или
барьером телеметрии. Пересматривать при появлении триггера и повторном замере.
Отчёт: `reports/c3-capacity-2026-12-08.md`.

---

## D070 — Direct через код подтверждения (2026-12-08)

**Контекст:** заявка на второе Direct-приложение (`yandex-direct`, Web) отклонена: Яндекс
требует одно приложение и одну одобренную заявку на сервис, а приложение может
обслуживать неограниченное число логинов. Одобрено приложение `yandex-direct-api`
(`0b6f…`) типа «Для доступа к API»: у него нет Web-callback, Redirect URI зафиксирован
`https://oauth.yandex.ru/verification_code`, группа прав `login` недоступна.

**Решение:** Direct подключается потоком «код подтверждения» на одобренном приложении:
`/oauth/yandex-provider/start?source=direct` ведёт на authorize без `redirect_uri`;
пользователь получает код на странице Яндекса и вставляет его на
`/oauth/yandex-provider/code`; сервер обменивает код на токен (без `redirect_uri`),
получает логин Direct-аккаунта через `clients.get` и создаёт owner-scoped подключение.
`login:info` для Direct не требуется и не запрашивается; сверка с владельцем сессии
для этого потока невозможна (токен не содержит Yandex-логина), вместо неё
подключение привязано к owner сессии и записывает Direct-логин в `account_ref`.
Web-приложения (`metrica`, `disk`, `audience`) продолжают использовать callback.

**Последствия:** `auth/oauth_apps.web_redirect`, `yandex_provider.code_authorize_url`/
`exchange_code`, маршрут `/oauth/yandex-provider/code`, шаблон `cabinet/direct_code.html`.
Валидация `login:info` в реестре применяется только к источникам с Web-callback.

---

## D071 — Калибровка SLO и known gaps после волны 4 (2026-12-08)

**Контекст:** после волн 1–4 (D067–D069 и A1–C2) нужно зафиксировать, что означает
результат нагрузочного замера для SLO из `docs/PRIORITIES.md` и какие ограничения
сознательно остаются открытыми. Иначе синтетический замер легко прочитать как
«релиз принят» или, наоборот, как «релиз заблокирован навсегда».

**Измерение:** синтетический профиль `scripts/load_test.py` — 300 VU,
`--think-ms 1000`, 8 секунд, mix 70/20/5/5, in-process, временная БД,
fixture-провайдер. Результат: **278 RPS**, read p50/p95/p99 = **20/389/442 мс**,
prepare p95 = **365 мс**, `busy-retry = 0`, ошибок **0**. Источник:
`reports/c3-capacity-2026-12-08.md`. Разброс одного и того же прогона по p95 —
**389/419/435 мс** (см. таблицу прогонов в отчёте), поэтому одиночная цифра
не является точным значением.

**Решение:**

1. **SLO p95 < 300 мс на синтетическом профиле не достигнут** (389 мс). Цель
   **не меняется**: 300 мс остаются целевым значением для read-ответа без
   провайдера. Снижать цель под результат замера запрещено.
2. **Релизный гейт P1 применяется к реальному профилю, а не к синтетическому.**
   Синтетический профиль (300 VU, fixture-провайдер, in-process, один хост) —
   диагностический инструмент поиска узких мест; он не является приёмочным
   доказательством ни «за», ни «против» релиза. Приёмочным считается замер
   p95 на реальном профиле (реальные каналы, реальные задержки провайдеров,
   штатный процесс и хранилище). **Гейт P1 сейчас не зелёный:** приёмочный
   замер реального профиля ещё не выполнен, поэтому релиз по P1 не принимается.
3. **Условия пересмотра решения** (любое из):
   - p95 реального профиля > 300 мс;
   - p95 DB wait > 20–30 мс при CPU < 50%;
   - `busy-retry > 0` или частые `SQLITE_BUSY`;
   - устойчивый рост очереди записи;
   - появление второго процесса/хоста.
   При срабатывании — повторный замер тем же стендом и пересмотр D069
   (SQLite/Postgres, `wait=False`).

**Known gaps (сознательно открытые):**

- **A5 — внешние ключи (FK) отложены.** В схеме нет `FOREIGN KEY`, поэтому
  возможны orphan-строки `account_meta` и `intents`, указывающие на удалённое
  подключение. Митигация: retention (`retention.py`, TTL `intents` 90 дней в
  терминальном статусе) плюс ручной cascade в `delete_connection`
  (`storage/cabinet.py`: удаляет `account_meta` вместе с подключением).
  Ручной cascade обязателен к поддержке при любом новом потребителе
  `connection_id`; полноценные FK — отдельная задача с миграцией.
- **Legacy `api_tokens` живёт до 2027-03-01** или до следующей мажорной
  миграции — что наступит раньше. Таблица остаётся только для чтения как
  fallback в `auth/api_tokens.verify`; новые токены в неё не пишутся
  (пишутся в актуальное хранилище). После контрольной даты/миграции —
  **drop отдельной миграцией**, не в составе другой волны.
- **Разброс одного load-прогона.** p95 синтетики колеблется 389/419/435 мс
  между прогонами той же конфигурации. Любое сравнение версий по p95 требует
  нескольких прогонов; одиночная цифра не считается регрессией или улучшением.

**Последствия:** в `docs/PRIORITIES.md` добавлен подраздел «Калибровка
2026-12-08» со ссылкой на это решение; в `metrics.yaml` — блок
`performance.c3_2026_12_08` со статусом `synthetic_slo_not_met`. Гейт P1 не
ослаблен: синтетический профиль помечен как диагностический, приёмочным
остаётся замер реального профиля.

## D072 — Live Direct: фикстурный `Client-Login` из legacy-подключений (2026-12-09)

**Контекст.** После включения `direct` в `MAIS_MCP_LIVE_SOURCES` live-чтение
demo-подключений стало падать с Direct-ошибкой `8800 «Объект не найден»`.
Причина: `account_ref` подключения Direct уходит в провайдер как заголовок
`Client-Login` (выбор аккаунта), а demo-строки мигрированы из fixture-файла
`auth/connections.json` со значениями `demo-direct-1` / `other-direct-1` —
это плейсхолдеры, а не логины Яндекса. Миграция legacy-JSON выполняется
однократно при пустой таблице `connections`, поэтому чистка файла сама по себе
уже мигрированные БД не исправляла.

**Проверено (evidence, 2026-12-09):**
- `Client-Login: demo-direct-1` → `8800`; без заголовка → OK; реальный логин
  `demo-account` → OK (2 живые кампании). `OBSERVED`, прямые вызовы Direct API.
- В коде нет молчаливого fallback на fixture: `call_provider` при ошибке
  провайдера поднимает предсказуемый `ToolError` (`INFERRED` чтением кода).

**Решение.**
1. Миграция **6** `clear-fabricated-direct-logins` (`storage/migrations.py`):
   `UPDATE connections SET account_ref='' WHERE source='direct' AND
   account_ref IN ('demo-direct-1','other-direct-1')`. Пустой `account_ref`
   означает «читать аккаунт токена» — это и есть аккаунт этих demo-подключений.
   `down` не определён: восстановление плейсхолдера вернуло бы 8800.
2. Источник тоже очищен: в `auth/connections.json` у direct-строк
   `account_ref: ""` (защита для новых БД, независимо от порядка миграций).
3. Логин, пришедший не из fixture (реальный OAuth/manual), остаётся в
   `Client-Login`; подделкой не считается и по-прежнему отправляется.
   Невалидный реальный логин даёт 8800 — громкую ошибку, а не подмену аккаунта.

**Альтернативы и почему нет.**
- *Retry без `Client-Login` при 8800:* для agency-токена молча читал бы
  аккаунт токена вместо выбранного клиента — подмена аккаунта (P0).
- *Отправлять `Client-Login` только при `oauth_client_id`:* сломало бы
  manual-подключения с осознанно указанным логином.
- *Правка только данных без миграции:* другие развёрнутые БД (preview/public)
  оставались бы с багом; миграция идёт по установленному schema-треку.

**Последствия:** версия схемы 6 — тесты с захардкоженными `[2,3,4,5]`
обновлены; `user_version` поднялся до 6 на всех средах при старте.

## D073 — Wordstat live через Yandex Search API v2 (2026-12-09)

**Контекст.** Wordstat в production отдавал fixture. Причины: источник не входил
в `MAIS_MCP_LIVE_SOURCES`; `folder_id` хранился только в зашифрованном
`.secrets/yandex-cloud-key.enc`, а код читал лишь env `YANDEX_FOLDER_ID`; Cloud
отвечал `403 PermissionDenied`, потому что к облаку не был привязан платёжный
аккаунт (роли `search-api.webSearch.user` у сервисного аккаунта
`mais-mcp-wordstat` уже были).

**Проверено 2026-12-09:**
- после привязки платёжного аккаунта (грант 4 000 ₽ / 60 дней) live-вызовы
  отвечают реальными данными: `GetRegionsTree` — дерево регионов,
  `GetRegionsDistribution` — частоты по регионам (например, «тротуарная плитка»:
  34 651 показ по региону 1), `GetDynamics` — 277 770 в январе 2025; `OBSERVED`,
  `live://yandex-api`, прямые вызовы `WordstatBackend` и MCP `execute_action`.
- `api.wordstat.yandex.net` (legacy OAuth-API с личной квотой 1000/сутки) закрыт
  Яндексом в 2026; официальный путь — только Search API v2 (`OBSERVED`, документация).

**Решение.**
1. `MAIS_MCP_LIVE_SOURCES=metrica,callibri,direct,wordstat` в production;
   `MAIS_MCP_LIVE_SOURCES` в `.env.example` дополнен так же.
2. `YANDEX_FOLDER_ID` прописан в `.env`; код (`providers/yandex/wordstat.py`)
   дополнительно читает `folder_id` из зашифрованного файла, если env пуст.
3. `403` от Cloud маппится в `provider_forbidden` с `provider: yandex-cloud` и
   remediation-текстом (роль/платёжный аккаунт), а не в сырой `forbidden`.
4. Wordstat остаётся безаккаунтным: `connection_id` не нужен, квоты владельца
   считает наш биллинг (`billing/units.py`).

**Цена и квоты (официальные, сняты 2026-12-09):** `GetTop` и `GetDynamics` —
20 ₽ за 1000 запросов, `GetRegionsDistribution` — 50 ₽ за 1000,
`GetRegionsTree` — бесплатно; единица тарификации — один HTTP-запрос к методу
(одна входная фраза), не слово. Квоты: 10 запросов/сек и 1 000 000 запросов/час;
до 20 ассоциаций в ответе. Ночных льгот для Wordstat нет.

**Риски.** Платный вызов на каждое действие: при массовой семантике расход растёт
линейно (1000 фраз ≈ 20 ₽). Контроль — существующие units/квоты владельца и
журнал `usage_events`; при исчерпании гранта запросы начнут тарифицироваться с
баланса облака.

**Дополнение (тот же день).** В контракт добавлено действие
`wordstat.top_requests.get` (GetTop): топ запросов за 30 дней и связанные
фразы. Раньше топ-запросы были доступны только через `wordstat.semantics.*`,
которые в live честно отвечают `provider_unsupported` — то есть главный
сценарий «популярные запросы» не работал. Живая проверка: «тротуарная плитка»,
регион 213 — 18 332 показа, топ `плитка тротуарная` (18 332), `купить
тротуарную плитку` (2 655), ассоциации `брусчатка` (28 515), `тротуар` (27 133);
`OBSERVED`, `live://yandex-api`. Цена — 0.02 ₽ за запрос, units 2.

**Последствия:** `docs/SCOPE.md` и `docs/live-readiness.md` получают раздел
«2026-12-09: Wordstat live»; исторические разделы 2026-12-05 не переписаны.

## D074 — Wordstat: тарификация по запросу, 5 rps и стратегия батчей (2026-12-09)

**Контекст.** Нужно точно знать, за что Search API списывает деньги и как
уложиться в квоты при массовой семантике.

**Проверено (2026-12-09, `OBSERVED`, отчёт
`reports/wordstat-cost-quota-2026-12-09.md`):**
- единица тарификации — один HTTP-запрос: `GetTop`/`GetDynamics` 0,02 ₽,
  `GetRegionsDistribution` 0,05 ₽, `GetRegionsTree` бесплатно;
- `num_phrases=2000` возвращает 2000 строк за те же 0,02 ₽; 12 месяцев
  динамики — один запрос; регионы — 873 строки за 0,05 ₽;
- биллинг: 0,18 ₽ → 2,03 ₽ после ~90 успешных запросов, что сходится с
  расчётом по числу вызовов, а не строк;
- квота 10 rps: 12 параллельно → 429; 8 rps иногда 429 на границе окна;
  **5 rps — 25/25 без ошибок**.

**Решение.**
1. Клиентский лимитер `_TokenBucket(rate=5, capacity=5)` один на процесс в
   `providers/yandex/wordstat.py` + один повтор на 429 (тело 429 не
   тарифицируется).
2. Низкочастотные фразы (`{"totalCount": "N"}` без `results`) — пустой
   результат, не ошибка.
3. Стратегия: топ — `wordstat.top_requests.get` с `num_phrases` до 2000 и
   ассоциациями в том же ответе; динамика — одно окно на запрос (daily ≤ 60
   завершённых дней); регионы — один `region=all` на фразу, дерево кэшировать.
4. Кэш идентичных запросов — кандидат на следующую волну (API берёт деньги за
   каждый вызов, включая повтор).

**Риски.** Лимитер процессный: при двух процессах на одном ключе суммарная
скорость может превысить 5 rps — на этот случай остаётся повтор на 429.
Повышение квот — только через поддержку Cloud. Грант 4 000 ₽ ≈ 200 000
запросов GetTop.

## ADR-01…ADR-11 (аудит 2026-12-16, финализировано)

> Зафиксировано по плану `docs/superpowers/plans/2026-12-16-audit-remediation-plan.md`. Детали/гейты — в плане.

| # | Решение | Статус |
|---|---|---|
| ADR-01 | Переход на официальный MCP Python SDK v2 (`MCPServer`), локальный пакет `mais_mcp/` → `mais_mcp/` | accepted (WP-2) |
| ADR-02 | Два процесса за nginx: Flask+Waitress (кабинет/OAuth/админка) и uvicorn+SDK (`/mcp`, stdio), общая SQLite WAL | accepted (WP-2) |
| ADR-03 | Streamable HTTP в stateless-режиме на старте; MCP Tasks — отдельной волной за флагом | accepted (WP-2) |
| ADR-04 | Write-контур staged rollout: W0 всё выключено; W1 после зелёных WP-1/WP-2 + 2 недели стабильного live-read (пилот `direct.campaigns.budget.set`, allowlist owner, dry-run default, read-back); W2 MAX send/edit; delete-класс в v1 никогда | accepted |
| ADR-05 | Биллинг — dormant-волна WP-B после запуска; сейчас флаг off, роуты disabled, молчаливые except в платежах логируются; reconciliation/копейки — перед `BILLING_ENABLED=true` | accepted |
| ADR-06 | XMLRiver dormant: адаптер/тесты остаются, backend скрыт из реестра/поиска/list_integrations при выключенном флаге; Wordstat = только Yandex Cloud; убрать из `.env.example`/onboarding docs | accepted (WP-0/2) |
| ADR-07 | Onboarding: owner-bound self-connect + scoped agent tokens (read-only default, обязательный срок, отзыв). Агентский Client-Login отложен | accepted (WP-5) |
| ADR-08 | Python 3.11 pinned, uv + lockfile, CI на 3.11 (3.12 informational) | accepted (WP-0) |
| ADR-09 | VK Ads — первая новая интеграция после WP-3, read-only (кампании/статистика), по integration-standard; запись не раньше W2 | accepted (WP-5) |
| ADR-10 | Репозиторий: история от текущего root, protected `main`, `feat/T-x.y-*`, PR на задачу, conventional commits, тег `v0.2.0` после WP-2. `.agents/skills` → отдельный репозиторий `mais-agent-skills`; артефакты из git; `connections.json` → `fixtures/`, сидинг только при `MAIS_MCP_DEV_FIXTURES=1` | accepted (WP-0) |
| ADR-11 | Ёмкость: полный 300-user gate переносится на pre-sales milestone; сейчас WP-4 lite (30 concurrent smoke, Litestream+restore-drill, watchdog/MemoryMax) | accepted (WP-4) |

## Mypy baseline (WP-0, 2026-12-17)

**Решение:** mypy в CI запускается в non-blocking режиме (`continue-on-error`) как baseline.
- Текущее состояние: 154 ошибки на legacy-коде (зафиксировано при PR #1).
- Правило: рост числа ошибок запрещён; burn-down планируется в WP-3.
- Новые модули/изменённые файлы должны проходить mypy без новых ошибок (целевое правило для ревью).
- После снижения до 0 mypy становится блокирующим.

## pip-audit (WP-0, 2026-12-17)

**Решение:** уязвимые пины поднимаются немедленно; allowlist допускается только с issue+expiry в DECISIONS.
- PR #1: `cryptography` поднят с `>=42,<45` до `>=46.0.6,<51` (lock: 50.0.2) из-за PYSEC-2026-2141/35/3552/3553/3554 и GHSA-537c-gmf6-5ccf.

## D1 evidence timestamp (T-1.1, 2026-12-17)

**Решение:** `mcp.evidence.make()` вычисляет `retrieved_at` в момент вызова (`_now()`), а не через модульную константу импорта. Явный `retrieved_at` по-прежнему уважается. `local_fixture/report_state/local_catalog` наследуют поведение `make()`.
**Evidence:** `tests/test_evidence_timestamp.py` (красный на parent, зелёный на head), grep по `providers/`/`mais_mcp/` — замороженных timestamp не найдено.

D4 закрыт CI clean-install + CI-канарейкой, отдельная канарейка избыточна.

## D5 owner-binding в manual-code OAuth (T-1.4, 2026-12-17)

**Решение:** введён единый choke point owner-binding (`storage.cabinet.enforce_oauth_owner_binding` + `OwnerBindingError`), вызываемый из `add_oauth_connection`/`update_oauth_tokens`; оба OAuth-потока (`/oauth/yandex-provider/callback` и `/oauth/yandex-provider/code`) разрешают login через `yandex_provider.login_for()` и отклоняют чужой/недоказуемый login (fail-closed, connection не создаётся).
**Остаточный риск:** token-paste источники без login-идентичности (callibri/max) не проходят этот OAuth-binding; митигация через confirmation UX/явное подтверждение владельца — отдельной задачей WP-5, не сейчас.

## A5 фикс утечки пула соединений (T-1.7, 2026-12-17)

**Решение:** `auth.users.upsert()` использует явный `try/finally: con.close()` вместо `with db.connect()` (sqlite3 context manager не возвращает соединение в пул). Grep-аудит `with db.connect(` по `app/` — кодовых misuse не осталось.
Legacy unknown connections: требуется аудит/re-connect в WP-5 T-5.1.

## T-4.2 / ADR-11 — Litestream репликация и restore-drill (2026-12-17)

**Контекст.** Нужен доказуемо восстанавливаемый SQLite-бэкап: WAL уже включён, но до задачи не было Litestream-конфига, systemd unit и автоматизированного restore-drill.

**Решение.**
1. `deploy/litestream.yml` — конфиг репликации для `MAIS_MCP_DB_PATH` (`sync-interval: 1s` для малого RPO). DSN/credentials только через env/secret store, не в репозитории.
2. `deploy/mais-mcp-litestream.service` — systemd unit (`litestream replicate`), `ExecStartPre` валидирует конфиг через `scripts/backup_restore_drill.py --check-config` (fail-fast, без секретов в unit).
3. `scripts/backup_restore_drill.py` — restore-drill: консистентная копия SQLite во временный путь (sqlite backup API) → `PRAGMA integrity_check` → проверка ключевых таблиц (`users`, `connections`, `usage_events`, `schema_migrations`) → контрольные счётчики. Любая ошибка = ненулевой exit (не silent success).
4. Флаг `MAIS_MCP_BACKUP_ENABLED`: по умолчанию включён в prod (`MAIS_MCP_ENV=prod|production`), в не-prod по умолчанию выключен. При включённом бэкапе отсутствие `LITESTREAM_REPLICA_URL` / требуемых s3-credentials (`LITESTREAM_ACCESS_KEY_ID`+`LITESTREAM_SECRET_ACCESS_KEY` или `AWS_*`) — явный fail-fast (и в prod, и при явном enable).
5. Runbook: RPO/RTO для малого VPS, порядок restore-drill и восстановления.

**Litestream version (pinned).** `v0.3.13` (benbjohnson/litestream). Причина pin: в 0.3.13 исправлен silent replication failure при смене generation/позиции реплики (ошибка могла оставлять репликацию «тихо» неработающей без явного фейла). Обновление только после повторного restore-drill на новой версии.

**Риски/остаток.** Реальный Litestream binary/реплика не поднимаются в CI (drill-логика тестируется на temp sqlite/mock). Перед prod-включением нужен restore-drill на реальной реплике и контроль свежести sync (фактический RPO). `file://` реплика допустима для локального контура, но не заменяет off-host backup.

## T-4.3 — Concurrency smoke + watchdog guidance (2026-12-17)

**Контекст.** WP-4 lite (ADR-11): нужен детерминированный smoke базовой конкурентной живости перед pre-sales; полный gate «300 concurrent» отложен.

**Решение.**
- Добавлен in-process smoke `app/scripts/load_smoke.py` (fixture backend, temp SQLite, без сети): по умолчанию 30 параллельных `tools/list` + 10 параллельных `execute_action` read (`direct.campaigns.list`). Отчёт JSON/CSV (p50/p95/max latency, error rate, разрез по видам ошибок); exit != 0 при любом 5xx/traceback/timeout (deadlock guard).
- Rate-limit (`quota_exceeded`, `window=second`) классифицируется как предсказуемый ответ, не 5xx; smoke по умолчанию поднимает in-process лимитер до 1000 rps для детерминизма burst-профиля.
- Systemd watchdog guidance задокументирован в runbook; в `deploy/mais-mcp.service` зафиксированы `Restart=on-failure`, `RestartSec=3`, `MemoryMax=512M` (консервативная граница, уточняется по профилю).
- Pre-sales gate «300 concurrent users» **отложен** (ADR-11) — отдельный milestone; текущий smoke покрывает только малый burst (30/10) и отсутствие 5xx/утечек/deadlock.

**Evidence.** `tests/test_concurrency_smoke.py` (красный на parent: script отсутствует; зелёный на head), локальный smoke report (JSON summary в PR).

## T-5.3 — Per-source status/SLO page (feat/T-5.3-status-page)

### Что сделано
- Добавлен агрегатор `app/storage/telemetry_health.py` (`source_statuses`/`overview`) для per-source статуса без owner/account_id/connection_id/секретов.
- `/status` показывает по каждому источнику: `backend_mode` (`live|fixture|disabled`), последний успешный read, класс последней ошибки, состояние OAuth/конфига (агрегат), состояние здоровья.
- `public_status.sources()/overview()` переведены на агрегатор; сохранена совместимость полей (`state`, `last_ok`, `last_error`, `credential`, `live`) для существующих потребителей.

### Метрики (что показываем)
- `backend_mode`: live / fixture / disabled (из `MAIS_MCP_PROVIDER_BACKEND` + `MAIS_MCP_LIVE_SOURCES`; незарегистрированный источник -> disabled).
- `last_successful_read_at`: время последнего успешного `audit_events.outcome='ok'` по `action_id LIKE '<source>.%'` в окне.
- `last_error_class`: последний `audit_events.outcome` из класса ошибок провайдера/выполнения в окне (только класс, без сообщения).
- `oauth_config_state`: агрегат без владельца (`not_required` / `not_configured` / `configured` / `oauth`); определяется по наличию connection/config, без account_id/connection_id.
- `health_state`: `not_checked` (нет данных в окне), `ok/operational` (есть успехи без ошибок), `degraded` (смешанное/ошибка после успеха), `error` (только ошибки), `blocked` (live без подтверждённой конфигурации), `disabled`.
- Дополнительно в UI/агрегате: счётчики окна (`total/ok/errors`) и окно наблюдения.

### Окно агрегации
- Текущее здоровье источника считается по `audit_events` за ограниченное окно: **24 часа** (`DEFAULT_WINDOW_HOURS=24`).
- История/полосы на странице остаются фактическими дневными событиями за 90 дней (существующий механизм `public_status.history()`), т.к. это SLO/история, а не текущее состояние.
- При отсутствии наблюдений в окне состояние = `not_checked/unknown` (не `ok`), чтобы не показывать ложнозелёный статус.

### Безопасность
- Публичная страница не публикует токены, `token_ref`, `account_ref`, `connection_id`, owner email/id.
- Тест фиксирует отсутствие секретов/идентификаторов и наличие только агрегированных полей.

### Совместимость/ограничения
- Существующий тест `tests/test_public_data.py::test_status_states` обновлён под новый контракт: fixture-источник с реальными успешными событиями в окне = `operational` (не `demo`), а `not_checked` применяется при отсутствии данных.
- `test_status_blocked_without_credential` сохранён по смыслу (metrica blocked без credential); общий level допускает `degraded`, если другой источник реально деградирован в том же окне.
- Не менялись OAuth-flow/billing/mcp/providers/intents/evidence бизнес-логика.

## T-4.1 — Единая HTTP retry/backoff политика провайдеров (2026-12-17)

**Контекст.** Исходящие вызовы провайдеров использовали разрозненные `urllib.request.urlopen` без единой политики таймаутов/ретраев/лимитов (Callibri имел ручной retry только для 429).

**Решение.** В `providers/yandex/common.py` добавлен единый слой (additive, без изменения redact/_REDACTIONS/requestState classification/map_http_error):
- httpx wrapper: `httpx_request`/`httpx_json` с `httpx.Client` + явные лимиты/таймауты: `connect=5s, read=30s, write=30s, pool=5s`, `max_connections=20`, `max_keepalive_connections=10`, `trust_env=False`.
- urllib-совместимый wrapper: `urllib_json_request` с той же retry-политикой (для совместимости с существующими urllib-mocked тестами/адаптерами).
- `request_json` (yandex/common) получил retry только для idempotent GET (data=None) по той же политике; POST/submit по умолчанию без ретрая.

**Retryable operations table (по умолчанию):**

| Операция / метод | Идемпотентность | Retry на connect/DNS | Retry на 429/502/503/504 | Retry на timeout | Примечание |
|---|---:|---:|---:|---:|---|
| GET/HEAD/OPTIONS (read) | да | да | да | нет | Callibri read, MAX read, yandex `request_json` GET |
| POST read-like (Direct/Yandex JSON get) | нет по умолчанию | нет | нет | нет | Можно включить явно `idempotent=True` при доказанной безопасности; массовая правка call-sites вне scope T-4.1 |
| POST/PUT/DELETE submit/mutation | нет | нет | нет | нет | Ровно 1 попытка; timeout/transport => `provider_unavailable`, `request_state=sent` (unknown) |

**Backoff params:** max_attempts=3 (только idempotent), exponential backoff `base=0.5s * 2^(attempt-1)`, cap `8s`, jitter `<=0.25s` (и `<=delay/4`), `Retry-After` (секунды/HTTP-date) имеет приоритет. Retryable statuses: 429,502,503,504. Retryable transport: connect/DNS (`httpx.ConnectError`, DNS/connection refused/reset/unreachable/no-route); timeout не ретраится (ambiguous sent state).

**Evidence:** `tests/test_http_client_retry.py` (red on parent: missing retry/wrapper; green on head), targeted contract tests green (`test_provider_errors`, `test_callibri*`, `test_max_live`, `test_live_transport`). Red log: `/tmp/t41-red-parent.log`.

**Риски/совместимость.** Существующие yandex POST-read call-sites (Direct/Metrica/Wordstat/Disk/Audience) остаются no-retry по умолчанию, чтобы не нарушить non-idempotent контракт; включение точечно — отдельным follow-up при явной маркировке. В провайдерах вне ownership (`xmlriver/live.py`, `yandex/disk.py`, `yandex/wordstat.py`) остаются прямые `urllib.request.urlopen` (pre-existing, не в ownership T-4.1).

## T-1.6a Login throttling / brute-force protection (2026-12-17)

**Решение:** `/login/password` защищён in-memory rate limit per `(IP, normalized_login)` (IP = `request.remote_addr`, XFF не доверяем — spoofable).
- Лимит: 5 попыток за скользящее окно 60 с (token-bucket/слiding-window эквивалент для этого контура); 6-я попытка в окне => `429 Too Many Requests` + `Retry-After` + `Cache-Control: no-store`.
- Backoff: экспоненциальный lockout при повторных overflow-нарушениях, `retry_after = min(60 * 2^(violations-1), 900)` секунд (60s, 120s, 240s, ... cap 15 min). Счётчик нарушений хранится в том же in-memory состоянии ключа.
- Считаются все POST-попытки на endpoint (включая успешные) — предотвращает probing/timing-различия.
- Аудит: при throttle пишется `audit_events` событие `login_throttled` (owner=normalized login, tool=`login_password`, outcome=`throttled`, `input_data` содержит ip+login для sha256-хэша; сырой пароль/секреты не логируются). Запись через `mcp.audit.log_event` (best-effort, не ломает ответ при ошибке аудита).

**CAPTCHA / email-уведомление:** не реализованы в T-1.6a (deferred). Причина: нет существующего CAPTCHA-провайдера/секретов в owned-контуре и нет email delivery контура в этом PR; минимальная защита (throttle+backoff+audit) закрывает brute-force риск для v1. Следующий шаг при необходимости: CAPTCHA после N lockout-нарушений или уведомление владельцу по email (отдельная задача, потребует секрет/инфра-решение).

**Риски/ограничения:** состояние in-memory (per-process) — сбрасывается при рестарте и не шарится между воркерами; приемлемо как baseline для single-process Waitress, для multi-worker нужен shared store (Redis/DB) отдельной задачей. `remote_addr` за reverse-proxy может быть адресом прокси — корректный per-client IP требует нормализации на proxy-слое.

## T-1.3 атомарное резервирование квоты/units/cost (2026-12-17)

**Решение:** добавлены `billing.service.reserve_usage(...)` и `billing.service.compensate_usage(...)`.
- Резерв атомарный, schema-aware: в одной `BEGIN IMMEDIATE` транзакции по каждому ограниченному окну (daily/weekly/monthly) выполняется `UPDATE usage_rollups SET units=units+?, calls=calls+1, cost_rub=cost_rub+? WHERE owner=? AND window=? AND bucket=? AND units+?<=limit`; `rowcount==1` — успех, `rowcount==0` — `quota_exceeded` с rollback всей транзакции. При отсутствии строки rollup выполняется ленивая инициализация из истории (как в существующем пути), затем условный UPDATE.
- Лимит берётся из тарифа/окна (в rollup нет колонок source/limit; сигнатура принимает `source` для совместимости).
- `mcp.handlers.execute_action` резервирует квоту ДО `call_provider`; успешный вызов записывает только `usage_event` (`increment_rollup=False`), т.к. rollup уже списан резервом.
- Политика failed calls: любая ошибка после резерва (provider/runtime/ToolError) компенсирует rollup (`units-=`, guard `units>=0`, calls/cost откатываются) и пишет событие с `units=0`, сохраняя реальный `outcome` для аудита. Ошибки до резерва (валидация/plan_required/quota_exceeded) не резервируют и не компенсируются.
- Инвариант: `usage_rollups.units == Σ usage_events.units` для окна (резерв+событие на успех; компенсированный резерв + событие 0 на сбой).

**Evidence:** `tests/test_billing_quota_reservation.py` (3 теста: параллельный резерв при остатке 1, сходимость rollup к сумме событий, компенсация после крэша между reserve и record) красный на origin/main, зелёный на head; billing regression `tests.test_billing_service tests.test_billing_limits tests.test_billing_mcp` зелёные. Существующий тест provider-failure обновлён под policy compensate-on-failure (units=0, outcome сохранён).

## D2/A7 атомарные intents + TTL (T-1.2a, 2026-12-17)

**Решение:** `intents.confirm()` выполняет один атомарный `UPDATE ... WHERE status='prepared' AND expires_at>? AND summary_hash=? AND owner=?` в `BEGIN IMMEDIATE`; `rowcount==0` → диагностический SELECT → типизированная ошибка (`intent_expired`/`conflict`/`invalid_state`/`intent_not_found`/`invalid_confirmation`). `mark_executed()` атомарно переводит только `confirmed -> executed`.
**TTL:** `MAIS_MCP_INTENT_TTL_SECONDS` (default 1800s); `prepare()` пишет `expires_at`, возвращает его клиенту.
**Миграция:** v7 (`intent-expires-at`) добавляет `intents.expires_at`; legacy `prepared/confirmed` backfill = `now` (fail-closed, stale).
**Retention:** удаляет expired `prepared/confirmed` (`expires_at < now`) и terminal intents старше `MAIS_MCP_RETENTION_INTENTS_DAYS` (default 90); связанные idempotency строки удаляются перед intents.

## A8 idempotency key reuse conflict (T-1.2b, 2026-12-17)

**Решение:** `prepare()` при повторе `idempotency_key` сравнивает `summary_hash` нового плана с существующим intent в той же `BEGIN IMMEDIATE` транзакции. Несовпадение (другой input/connection_id) → `ToolError conflict` ("idempotency key reused with different payload"), старый intent не возвращается. Совпадение → идемпотентный reuse (`created=False`) как раньше.
**Без миграции:** переиспользован существующий `intents.summary_hash` (покрывает action/connection/input).

## A13 observability + requestState accuracy (T-1.5, 2026-12-17)

**Решение:** `mcp.protocol.dispatch` логирует неожиданные исключения через `logger.exception` со stack + структурными полями (`source`, `action`, `request_id`, `outcome`, `latency_ms`, без секретов/аргументов); ответ клиенту остаётся `-32603 Internal error` без утечки деталей. `providers.yandex.common.redact()` маскирует credential query-параметры (`key`, `user`, `login`, `token`, `api_key`, `secret`, `password` и др.) в URL/ошибках. Классификация transport-ошибок: `gaierror`/`ECONNREFUSED` до отправки => `requestState=not_sent`; `timeout` (исход неоднозначен, после отправки) => `requestState=unknown`; прочие `URLError` сохраняют прежнюю классификацию (`sent`) как неоднозначные.
**Evidence:** `tests/test_observability.py`, `tests/test_redact_secrets.py` (красные на parent `origin/main`/d066e16, зелёные на head); полный unit suite зелёный.
**WP-2:** WP-2 перенесёт protocol-логирование в SDK middleware, providers redact/requestState сохраняется.

## T-5.4 VK Ads read-only integration (ADR-09, 2026-12-17)

**Решение:** добавлен первый новый источник `vk_ads` (VK Реклама) в read-only волне для доказательства архитектуры без правок business-логики `mais_mcp/handlers.py`.
- Скелет: `integrations/manifests/vk_ads.json` + 12 read-карточек `catalog/actions/vk_ads.*.json` + `providers/vk_ads/{live,mock}.py` + регистрация в `providers/registry.py` и `integrations/registry.py` (SOURCE_ORDER).
- Auth: manual connect (access token в SecretStore, `account_id` как identity). Токен получается через VK OAuth вне кабинета и вставляется вручную; OAuth-core Яндекса не расширялся (out of scope/ownership).
- Read-only policy: только `modes=["read"]`, только GET-методы в live-адаптере, явный отказ на write/delete action_id; негативные тесты фиксируют политику.
- Mock/fixture: карточки используют `provider.method=generic_read`, поэтому fixture-режим MCP работает через существующую авто-регистрацию в `providers.yandex.fixture` без правок handlers/fixture.
- Live: `providers.vk_ads.live.VkAdsBackend` (Bearer token из SecretStore, нормализация ошибок, без утечки секрета). Включение только флагом `MAIS_MCP_VK_ADS_ENABLED=1` (default `0`) до smoke.
- Owner isolation: `connection_id` проверяется существующей границей handlers/STORE до вызова провайдера (source_mismatch/connection_required); live-адаптер дополнительно не делает HTTP без token_ref.
- Live smoke: **confirmed_unavailable** в этой среде (нет тестового доступа/токена VK Ads). Адаптер и контракт покрыты мок-HTTP unit-тестами; включение после smoke по runbook `docs/vk-ads.md`.

## T-6.3 — Token policy + impersonation audit (2026-12-17)

### Token TTL / scope policy
- `agent_tokens.scope` добавлен (`read_only` | `read_write`). Миграция 7 проставляет существующим токенам `read_write` (не ломаем уже выданные интеграции); **новые** токены создаются с `read_only` по умолчанию.
- `expires_at` обязателен для новых токенов. Дефолт при создании: **30 дней** (`DEFAULT_TOKEN_TTL_DAYS=30`). Неограниченные токены через UI/API больше не создаются; legacy строки с `NULL expires_at` продолжают читаться как раньше.
- `verify()` сохраняет обратную совместимость (возвращает owner). Для enforcement добавлен `verify_info()` → `{owner, scope, token_id, source}`; HTTP MCP transport прокидывает `token_scope` в `ctx`.
- Enforcement (MCP `execute_action`): токен `read_only` запрещён для write-class операций. Блокируются mode=`prepare|execute`, а также любой не-read/status/reconcile режим для action с kind=`change|write|execute`. Ответ: `forbidden` (`reason=token_scope_read_only`). Read/status/reconcile/read-mode не блокируются.

### Impersonation audit + forbidden actions
- Аудит: start/end уже писались (`admin_impersonate_start` / `admin_impersonate_stop` в `audit_events`); сохранено. Добавлен явный UI banner "Вы действуете как X" в cabinet layout (`data-impersonation-banner`) на время impersonation.
- Опасные действия блокируются server-side при `is_impersonating()` (HTTP 403): создание/отзыв MCP токенов (`POST/DELETE /api/tokens*`), удаление интеграции (`DELETE /api/integrations/*`), удаление проекта (`DELETE /api/projects/*`), изменение security/settings (`POST /api/settings`). Rationale: impersonation — read/support режим; мутации секретов/доступа/настроек должен делать реальный владелец.

## D075 — D070 / T-5.5: Direct code-flow UX truthfulness (keep code-flow in v1) (2026-12-17)

**Контекст:** T-5.5 зафиксировал расхождение UX и фактического механизма Direct: в
интерфейсе/формулировках мог читаться browser OAuth, тогда как Direct уже подключается
через код подтверждения (D070). Это создавало ложное ожидание redirect/callback.

**Решение:** Direct в v1 остаётся на code-flow (поток «код подтверждения»), без
browser OAuth callback. Причина техническая и продуктовая: одобренное приложение
`yandex-direct-api` имеет тип «Для доступа к API», у него нет Web-callback/Redirect URI
на наш сайт (Redirect URI фиксирован `https://oauth.yandex.ru/verification_code`),
группа прав `login` недоступна; Яндекс требует одно приложение/одну одобренную заявку
на сервис. Поэтому callback-OAuth для Direct в v1 невозможен без смены типа/одобрения
приложения; code-flow — честный и поддерживаемый механизм.

**UX-правило (T-5.5):** UI Direct code-flow должен явно говорить «Получить код» /
«вставить код», давать deep-link на страницу выдачи кода Яндекса и напоминать о
post-submit проверке статуса в «Интеграции». Формулировка «Войти через Яндекс»
(browser OAuth) для code-flow режима не используется.

**Последствия:** обновлён `cabinet/direct_code.html` (инструкции/CTA/check),
добавлены регрессионные тесты `test_direct_code_flow.py` (no browser-OAuth wording,
foreign login refusal, provider error без утечки токена). Callback/core OAuth не
менялись; Web-callback источники (`metrica`/`disk`/`audience`) сохраняют browser OAuth.

## A14 observability: request_id + /metrics + alerts (T-6.4, 2026-12-17)

**Решение:** `mcp.protocol.dispatch` генерирует correlation `request_id` (uuid hex) на каждый входящий запрос (или принимает переданный), сохраняет в contextvar, добавляет в JSON-RPC ответ (`request_id`) и в structured JSON logs (`event= mcp.call`, `request_id`/`correlation_id`/`action`/`outcome`/`latency_ms`/`source`). Для совместимости с A13 лог содержит legacy-строку с `source=mcp.protocol ... latency_ms=...`.
**Metrics:** `/metrics` (Prometheus text, public, без секретов/PII) экспортирует `mcp_requests_total{tool,source,outcome}`, `mcp_request_latency_ms_sum/count{tool,source}`, `mcp_provider_errors_total{source,code}`, `mcp_auth_failures_total`, `mcp_rate_limited_total`, `mcp_db_busy_total`. Provider HTTP/transport ошибки фиксируются в `providers.yandex.common` (только logging/metrics hook, без изменения requestState/retry семантики).
**Alerts:** `docs/alerts.md` — 5xx/internal rate, auth failures spike, provider timeout/5xx spike, DB busy, backup stale.
**Ограничение:** audit/evidence storage schema не менялась (ownership); request_id прокинут в protocol logs/response и provider logs. Полная пропагация в audit_events/evidence metadata — follow-up при расширении ownership.
**Evidence:** `tests/test_metrics.py` (2 parallel requests => different request_id in logs/response; /metrics no secrets/PII; provider error increments metric) красный на parent, зелёный на head; `tests.test_observability tests.test_redact_secrets` зелёные.

## ADR-07 Self-connect onboarding + Direct code-flow remains in v1 (T-5.1, 2026-12-17)

**Решение (onboarding):** добавлен self-connect путь "Подключить за 5 минут" на странице интеграций и в `docs/connecting-agents.md`: создать токен → скопировать конфиг → вставить в клиент → вызвать `list_integrations`. Даны безопасные конфиги для Claude Desktop / Cursor / OpenCode с endpoint `/mcp` и заголовком `Authorization: Bearer <token>` (без реальных токенов/секретов) и troubleshooting.
**UX по типу потока:** в UI явно разделены источники: browser OAuth (web redirect, кнопка «Войти через Яндекс») vs code-flow (код подтверждения, «Подключить по коду») vs ручной токен. Для источников с `web_redirect=false` UI не показывает «Войти через Яндекс» как browser OAuth.
**Direct (ADR-07):** для Direct в v1 остаётся code-flow (код подтверждения), **без browser OAuth-переадресации** и без обещания browser OAuth. Рабочий путь — «Подключить по коду» или ручной токен. Это осознанное ограничение v1 (Direct API-приложение без web callback в текущем контуре).
**Проверка подключения:** для подключённых строк добавлена кнопка «Проверить подключение» (безопасный read-probe через существующий `/api/integrations/<id>/verify`); для отсутствующего connection_id API возвращает предсказуемую ошибку (400, не 500).
**Evidence:** `tests/test_self_connect.py` красный на origin/main (нет 5-min блока/лимитации/дока/лейбла проверки), зелёный на head; существующие `tests/test_connection_forms.py` зелёные.

## A2 каталог — единственный источник правды для action-dispatch (T-3.2, 2026-12-17)

**Решение:** `catalog/actions/*.json` — единственный источник правды для action cards и live-dispatch.
- **Схема + CI-gate:** `catalog/action.schema.json` (JSON Schema draft 2020-12) валидируется при загрузке в `catalog.loader` (`validate_action_card`, вызывается из `_load_from_disk`). Невалидная/неполная карточка (missing required field) или несовпадение `action_id` с именем файла ломают загрузку (fail-fast).
- **ACTION_METHOD генерируется из каталога (runtime):** `providers.registry.ACTION_METHOD` строится при импорте из `provider.live_method` карточек каталога (`_build_action_method`). Ручной dict удалён. Выбор **runtime** (а не build-time): нет build-шага/артефакта, который может разойтись; каталог уже читается в процессе; ошибка видна сразу в тестах/CI при импорте/загрузке. Значения сохранены для совместимости (Direct = сервис/группа из карточки, остальные live = `read`; xmlriver-действия не регистрируются в ACTION_METHOD и идут отдельным ветвлением по action_id/env).
- **Unified dispatch:** `mcp.handlers.call_provider` убирает source-hardcode (`source in (...)` / `impl = LIVE`). Live-путь: проверка `supports_live_action` (по каталогу) + `backend_for(source).read(action_id, args, context=context)` — единый контракт `Provider.read`. XMLRiver остаётся явным special-case по action_id+env (другой backend/credentials), но без source-ветвления по остальным источникам. Fixture-путь диспатчит по `provider.method`/action_id без source-веток.
- **Новая интеграция:** карточка каталога (+ `provider.live_method` для live) + adapter/backend + запись `_BACKENDS` в registry; **0 правок `mais_mcp/handlers.py`** (canary-тест фиксирует отсутствие source-hardcode).
- **Evidence:** `tests/test_catalog_source_of_truth.py` (schema missing-field fail, invalid load fail, ACTION_METHOD==catalog, canary no-handlers-source-hardcode, fixture new integration via catalog+adapter only, unified Provider.read dispatch for registered sources) красный на origin/main, зелёный на head; регрессии handlers/catalog/provider зелёные.

## T-1.6b billing dormant guard (2026-12-18)

**Решение:** при `MAIS_MCP_BILLING_ENABLED=false` (default) billing callback route (`POST /billing/callback/alfabank`) возвращает `503 {"status":"disabled"}` до любой верификации/записи в БД (no DB side effect). Это закрывает случайную активацию платежного контура, пока billing выключен.
**Ошибки не глотаются:** в `billing.service` silent `except Exception: pass` в rollback-компенсации и `except Exception` без логирования в activation/repair путях заменены на `log.exception(...)` с контекстом (`owner`, `external_id`), без изменения поведения (возвращаемый результат/rollback сохраняются).
**Тесты:** `tests/test_billing_dormant_guard.py` — callback POST возвращает 503 и не меняет payment/subscription при flag off; activation/repair failures логируются (assertLogs). Red на parent (origin/main): guard отсутствует (500/провал в verify вместо 503) и исключения не логируются. Green на head.
**Scope:** только dormant guard + logging; D6 reconciliation (`reconcile_payments`, state machine) отложена в T-B.1 до триггера `BILLING_ENABLED=true` (PR #23 закрыт как deferred).

## T-2.1 rename `mcp` package + two-process topology (2026-12-18)

**Решение:** внутренний пакет `app/mcp/` переименован в `app/mais_mcp/` (все импорты/тесты/доки обновлены). Это убирает shadowing внешнего SDK `mcp` (зависимость `mcp>=2,<3` остаётся), gate: `git grep -r "from mais_mcp" app/` finds new package only / no legacy `mcp` package imports remain. Модуль запуска: `python -m mais_mcp` (stdio/http).
**Топология (split):** добавлены `app/deploy/mais-mcp-http.service` (uvicorn, ASGI `mais_mcp.http:app`, unix-socket `/var/run/mais-mcp.sock`) и `app/deploy/mais-mcp-flask.service` (Waitress, `app:app`, `127.0.0.1:8080`). `app/deploy/nginx-mais-mcp.conf`: `/mcp` -> uvicorn socket, всё остальное -> Flask. Старый `mais-mcp.service`/socket оставлен для совместимости.
**Миграции CLI:** `python -m mais_mcp.storage.migrate` (idempotent, применяет pending migrations через `storage.db.connect()` / `MAIS_MCP_DB_PATH`). Оба новых unit-файла вызывают его в `ExecStartPre` до старта процесса.
**Инварианты:** `MAIS_MCP_WRITE_ENABLED=false` сохранён (default в коде + явный `Environment=MAIS_MCP_WRITE_ENABLED=false` в новых units). Поведение MCP/Flask не менялось, только упаковка/точка входа/деплой.
**Evidence:** unit tests 1141 passed (`MAIS_MCP_WRITE_ENABLED=false`, без `*live*`), ruff clean, mypy clean on new modules; red-on-parent: origin/main had 132 legacy `mcp`-package import matches in `app/` vs 0 on head.

## T-6.1 / A14 — CSP nonce + security headers (webapp)

- **Scope (owned only):** `app/webapp/__init__.py`, `app/webapp/templates/*` (nonce on inline scripts + remove inline handlers), `app/static/ui.js` (minimal handler wiring for modal/reload), `app/tests/test_webapp_security.py`, `DECISIONS.md`. No view business logic, providers, mcp, billing, oauth flow changes.
- **CSP:** per-request nonce stored on `flask.g` and exposed as `csp_nonce` template context. `Content-Security-Policy` set on every response.
  - `script-src`: strict mode (`MAIS_MCP_CSP_STRICT=1`) = `'self' 'nonce-<nonce>'` (no `unsafe-inline`). Transitional fallback (flag off, default) = `'self' 'unsafe-inline'` for staged rollout.
  - `style-src 'self' 'unsafe-inline'` kept temporarily (tech debt) — inline style attributes/tags not inventoried for nonce migration in this task; follow-up can move to nonces/hashes.
  - Also set: `default-src 'self'`, `img-src 'self' data: https:`, `font-src 'self' data:`, `connect-src 'self'`, `frame-ancestors 'none'`, `base-uri 'self'`, `form-action 'self'`, `object-src 'none'`.
- **Headers aligned:** `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` (consistent with `frame-ancestors 'none'`), `Referrer-Policy: strict-origin-when-cross-origin`, minimal `Permissions-Policy: geolocation=(), microphone=(), camera=()`.
- **Inline scripts:** all existing inline `<script>` blocks in templates carry `nonce="{{ csp_nonce }}"` (layouts theme bootstrap, `public/setup_yandex.html`, `admin/oauth_apps.html`).
- **Inline handlers removed:** `onclick` handlers in `public/login.html` and `cabinet/activity.html` replaced with `id`/`data-action` attributes; small delegated handlers added in `static/ui.js` (no business logic).
- **Rollout:** set `MAIS_MCP_CSP_STRICT=1` in env to enforce nonce-only script-src; default off keeps transitional script-src for safe staged rollout.
- **Evidence:** negative tests red on parent (origin/main) for missing nonce/CSP/unsafe-inline guard; green on head. See PR body for logs.

## T-1.2-retention-full / ADR-06-cleanup / T-0.2-hardening — debt cleanup (WP-1/WP-2)

- **Retention (T-1.2-retention-full):** `retention.prune()` now also cleans `oauth_codes` (TTL `MAIS_MCP_RETENTION_OAUTH_CODES_MINUTES`, default 15, by `created_at`) and `agent_tokens` that are revoked/expired long ago (TTL `MAIS_MCP_RETENTION_AGENT_TOKENS_DAYS`, default 90). `agent_tokens` deletion rule: `revoked_at < cutoff` OR `expires_at < cutoff` (grace window after revocation/expiry; active tokens with future/no expiry and no revocation are never touched). Both groups are included in dry-run/counts and covered by tests (red on parent: KeyError / not cleaned; green on head).
- **ADR-06 cleanup (xmlriver):** removed the XmlRiver block from `app/.env.example`. Discovery (`search_actions`) hides `wordstat.xmlriver.*` actions when `MAIS_MCP_WORDSTAT_BACKEND != "xmlriver"` (minimal guard consistent with existing invoke-time guard). Invoke behavior unchanged.
- **CI hardening (T-0.2):** mypy is blocking in CI for changed Python files (no `continue-on-error`); the workflow checks changed-file diff lines to avoid breaking on pre-existing baseline errors outside the PR diff. Ruff select expanded from `E9,F63,F7,F82` to `E7,E9,F` with `F401,F841` ignored; existing violations fixed mechanically (no behavior changes).
- **Safety:** `MAIS_MCP_WRITE_ENABLED=false` default preserved; no provider/runtime behavior changes beyond discovery filtering for off-flag xmlriver.

## T-2.2 / WP-2 — MCPServer from official MCP SDK v2

- **Scope (owned):** `app/mais_mcp/server.py` (new), `app/mais_mcp/http.py`, `app/mais_mcp/stdio.py`, `app/tests/test_mcp_sdk_server.py`, `DECISIONS.md`. No behavior changes to handlers/validators/billing/provider logic; legacy `protocol.dispatch` kept for compatibility (existing tests and callers).
- **SDK v2 server:** `mais_mcp.server.create_server()` builds `mcp.server.mcpserver.MCPServer` (official SDK v2, `mcp>=2,<3`) with 4 tools registered via `@mcp.tool()`: `list_integrations`, `search_actions`, `get_action_knowledge`, `execute_action`.
- **Pydantic inputs:** each tool uses Pydantic-typed parameters mirroring `TOOL_DEFINITIONS` (same names/constraints; `extra="forbid"` semantics preserved by explicit params/models for nested `confirmation`). Tool handlers delegate to existing `HANDLERS` + `validate_tool_input`, so structuredContent remains byte-compatible with the current contract.
- **Bearer auth (SDK mechanism):** `MaisTokenVerifier(TokenVerifier)` verifies bearer tokens against existing `auth.api_tokens.verify_api_token_info` (agent_tokens/api_tokens + env preview). Wired via `MCPServer(token_verifier=..., auth=AuthSettings(...))` (`validate_token_resource=False`; issuer/resource configurable by env, defaults to atlas-mcp.ru). HTTP wrapper also preserves the existing 401 JSON body for invalid/missing bearer.
- **Middleware:** `OriginCheckMiddleware` (SDK `ServerMiddleware` protocol) rejects cross-origin `Origin` headers not in allowlist (default allows localhost/127.0.0.1; prod via `MAIS_MCP_ALLOWED_ORIGINS`). `RateLimitMiddleware` applies existing per-owner `LIMITER` to `execute_action` on the SDK path. Transport security (`TransportSecuritySettings`, DNS rebinding protection) also enforces host/origin on HTTP.
- **HTTP transport:** `mais_mcp.http:app` remains the uvicorn ASGI entrypoint; it preserves extra_usage gate + audit log, then delegates to SDK `streamable_http_app(/mcp)`. Supports MCP streamable HTTP (Inspector/real HTTP clients).
- **Stdio transport:** `serve_stdio()` keeps env guard (`MAIS_MCP_API_TOKEN` + `MAIS_MCP_OWNER`) and runs SDK stdio transport (`mcp.run(transport="stdio")`).
- **Safety:** `MAIS_MCP_WRITE_ENABLED` default remains false (unchanged). No secret/token logging added.
- **Evidence (gates):** `test_contract_parity` green (22 tests) and `test_protocol` green (14 tests). New negative/positive SDK HTTP tests green (3): invalid bearer -> 401, `Origin: evil.com` -> 403 refusal, valid bearer initialize over streamable HTTP -> `mais-mcp` initialize result. Stdio smoke: initialize + tools/list over SDK stdio returns 4 tools. `test_billing_mcp` green (54). Red-on-parent: `app/mais_mcp/server.py` absent on origin/main.

## T-2.5/T-2.6 — Validator (jsonschema Draft 2020-12) + search_actions discovery

- **Validator:** `mais_mcp.validators.validate_schema` now validates via `jsonschema.Draft202012Validator` (Draft 2020-12) with deterministic error ordering; preserves `validate_schema`/`validate_tool_input` API and execute_action mode/field guards.
- **Depth limit:** nested depth > 50 (value or schema) is rejected as a validation violation (`nesting depth exceeds limit (50)`), preventing deep-nesting DoS.
- **Discovery/search:** `search_actions` matches and ranks deterministically over `action_id`, `title`, `summary`, `tags`, and `aliases` (alias query finds action). Stable cursor pagination preserved (offset over stable ranked list; tie-break by `action_id`).
- **xmlriver off-flag:** `wordstat.xmlriver.*` actions remain hidden from `search_actions` when `MAIS_MCP_WORDSTAT_BACKEND != "xmlriver"` (A3 guard preserved; no regression).
- **Safety:** `MAIS_MCP_WRITE_ENABLED` default remains false (unchanged).

## T-2.3/T-2.4 text summary + concurrent stdio dispatch (2026-12-18)

**Решение (text parity break, сознательный):** `protocol._text_result` и SDK tool results больше не кладут полный JSON payload в `content[].text`. Text = краткое резюме ≤500 символов (стабильные ключи/счётчики/код ошибки), полный payload остаётся только в `structuredContent` (MCP) / structured tool result. Это намеренный разрыв text-паритета ради ограничения размера text-ответа (gate: 100 connections → text ≤ лимита) и снижения шума для клиентов; structuredContent-совместимость сохранена.
**Stdio/конкурентность:** stdio остаётся на SDK v2 (`MCPServer.run(transport="stdio")`). Синхронные провайдеры/handlers выполняются через `asyncio.to_thread(...)`, чтобы не блокировать event loop SDK — ping отвечает во время долгого tool call.
**Семафор источника:** `handlers.call_provider` ограничивает параллелизм Direct reports (`direct:reports`) до 5 одновременных вызовов (`threading.Semaphore`, per-source key); слот освобождается в `finally`.
**Инварианты:** `MAIS_MCP_WRITE_ENABLED=false` default сохранён; structuredContent контракт/схемы не менялись; legacy `protocol.dispatch` контракт сохранён.

## Admin debug MCP tools (PR #25 rework, 2026-12-18)

**Контекст:** PR #25 (`feat/admin-debug-mcp-tools`) добавлял скрытые admin debug MCP tools (act-as target_owner). По решению ревью PR не мержится как есть; нужен безопасный rework.

**Решение:**
- Добавлены 3 скрытых read-only инструмента: `admin_list_accounts`, `admin_get_account(target_owner)`, `admin_list_integrations(target_owner, ...)`. Ответы только безопасные проекции (без `password_hash`, `token_ref`, секретов токенов/refresh).
- Видимость/вызов: только admin/owner (`auth.admins.is_admin`) И только при `MAIS_MCP_ADMIN_DEBUG=on`. По умолчанию `MAIS_MCP_ADMIN_DEBUG=off` (flag off) — инструменты скрыты и недоступны даже админу, прямой вызов даёт `tool_not_found` (no-leak).
- Act-as заблокирован во время impersonation (совместимость с T-6.3): при контексте impersonation (`impersonating`/`is_impersonating`/`impersonator`/`real_owner!=owner`) handler возвращает `forbidden` (`Admin debug act-as is blocked during impersonation`).
- Аудит: события `admin_list_accounts` / `admin_get_account` / `admin_list_integrations` с actor owner и target_owner (без секретов).

**Риски/ограничения:** surface read-only, но раскрывает метаданные чужих аккаунтов/интеграций админу; поэтому по умолчанию выключен флагом. Перед включением в prod — отдельное явное решение и review. PR требует ручного review, auto-merge запрещён.

## Manifest engine gaps — verification consumed + metadata account_meta mapping (2026-12-19)

**Контекст:** манифест объявлял поля, которые код молча игнорировал: `verification` (Callibri) был описан в `integrations/manifests/callibri.json`, но backend не читал его; `shared_account_id` был special-case по имени ключа в `storage/cabinet.py::add_connection` вместо общего правила манифеста.

**Решение:**
- `webapp/views/api.py`: `/api/callibri/verify` и `/api/callibri/connect` читают `verification` из манифеста (`registry.get("callibri").verification`) и используют `verification.action`/`verification.select`; неподдержанная/отсутствующая конфигурация даёт явную ошибку, а не молчаливый хардкод.
- `storage/cabinet.py`: special-case `shared_account_id` заменён на явный schema-driven allowlist `ACCOUNT_META_FIELD_KEYS` (реальные колонки `account_meta`) + generic mapping для non-secret/non-identity metadata-полей; поведение для Direct не меняется.
- `tests/test_integration_standard.py::ManifestConsumptionTest`: guard-тесты на то, что verify_then_select источник имеет `verification` и backend его читает, и что metadata-поля, мапящиеся в `account_meta`, входят в поддерживаемый набор колонок.
- `docs/integration-standard.md`: зафиксировано потребление `verification` и правило `ACCOUNT_META_FIELD_KEYS`.

**Инварианты:** `MAIS_MCP_WRITE_ENABLED` default остаётся `false`; поведение существующих источников (Direct/Callibri) не меняется; новый функционал не добавлен.

## Integration standard conformance — dispatch invariant + metrica identity + doc drift (2026-12-19)

**Контекст:** волна фикса соответствия integration standard. На origin/main live-dispatch уже унифицирован (`supports_live_action` + `backend_for(source)` + `Provider.read(...)`), поэтому описанный баг "disk/audience падают в LIVE" на origin/main не воспроизводился; воспроизводились дрейфы роли identity, stale docstring/доков и шум в units.

**Решение:**
- `integrations/manifests/metrica.json`: `counter_id` — это `auth.identity`, роль поля приведена к `identity` (было `metadata`), в одном смысле с descriptor/direct.
- `mais_mcp/handlers.py`: добавлен декларативный `READ_DISPATCH_SOURCES` (backended-источники кроме `wordstat` special-case) как явный инвариант для инспектора/будущего кода; generic live-dispatch не менялся.
- `integrations/descriptor.py`: убрано устаревшее описание `available` ("disk/audience только в OAuth-реестре, без действий") — теперь отражает реальность.
- `docs/integration-standard.md`: зафиксированы вариативность web/code-flow OAuth (`_WEB_REDIRECT_SOURCES`, `MAIS_MCP_OAUTH_WEB_REDIRECT`, Direct=code-flow по D070) и антипаттерн "вторая таблица live-диспетча".
- `billing/units.py`: удалены шумовые записи `*_units == DEFAULT_UNITS` (disk.download_url, audience.segments.list, audience.accounts.list, max.me.get, max.chats.get, max.chats.members); поведение `units_for` не меняется.
- Тесты-инспекторы: identity-поле обязано иметь `role=identity`; `READ_DISPATCH_SOURCES` обязан покрывать `_BACKENDS \ {wordstat}`. Регрессионный тест: live dispatch disk/audience идёт через `backend_for(source).read(...)`.

**Инварианты:** `MAIS_MCP_WRITE_ENABLED` default остаётся `false`; billing/runtime semantics не менялись (только удалён дублирующий DEFAULT_UNITS шум).

## P1a Integration plugin core contract + manager + runtime (2026-12-19)

**Контекст:** P1a плана `docs/superpowers/plans/2026-12-19-integration-plugin-architecture-plan.md` (spec `docs/superpowers/specs/2026-12-19-integration-plugin-architecture-design.md`). Цель — заложить ядро plugin-архитектуры интеграций без переключения потребителей.

**Решение:**
- `app/integrations/plugin.py`: `PluginInfo` (pydantic, frozen, extra=forbid; поля code/version/api_version/dependencies/requires/provides/manifest; без secret-полей), `Provider` Protocol (`read(action_id,args,*,context)`), `IntegrationPlugin` ABC (defaults: backend/units/oauth/initialize), `validate_manifest_dict` (wrapper над `IntegrationDescriptor.from_dict`, fail-closed с source) и `validate_plugin_info` (code/version согласование; version optional для back-compat).
- `app/integrations/manager.py`: `DiscoverySource`/`RepoConventionDiscovery`, `PluginManager.load()` (discover -> read/validate manifest data-first -> PluginInfo -> topo-sort deps через graphlib с детерминированным tie-break по public order -> register -> frozen `IntegrationRegistry`). Public order авторитетен; topo только для init/deps. Missing dep/cycle/mismatch/битый manifest = `ValueError` с путём/кодом. Meta-keys version/dependencies/requires/provides читаются из raw dict с type-validation (path/key-named ValueError); остальные неизвестные поля остаются fail-closed через `IntegrationDescriptor`.
- `app/integrations/runtime.py`: `init_registry/get_registry/reset_registry` (lazy singleton, explicit `RuntimeError` до init; default missing `integrations/plugins/` -> empty frozen registry, safe для P1a).
- Тесты: `tests/test_plugin_contract.py`, `tests/test_plugin_manager.py`, `tests/test_plugin_runtime.py`.

**Инварианты:** потребители (handlers/billing/oauth/providers/cabinet) не переключены; `MAIS_MCP_WRITE_ENABLED` default остаётся `false`; секретов в моделях/реестре нет; существующие manifests/descriptor-валидация не ослаблены.

## P1b Integration registry adapters + core isolation (2026-12-19)

**Контекст:** P1b плана plugin-архитектуры (после P1a). Нужно переключить потребителей на единый registry без изменения поведения, сохранив fail-closed.

**Решение:**
- `integrations/manager.py` + `integrations/runtime.py`: добавлен legacy `ManifestDirDiscovery` (data-first по `integrations/manifests/*.json`) и default init runtime из legacy manifests + `SOURCE_ORDER` (public order авторитетен) при отсутствии plugin-папок.
- `integrations/registry.py`, `providers/registry.py`, `billing/units.py`, `auth/oauth_apps.py`, `mais_mcp/handlers.py`: переведены на compat-shims/lazy чтение registry (INTEGRATIONS/ACCOUNTLESS_SOURCES/units/oauth_sources/backend_for/supports_live_action/method_for) с сохранением byte-compatible поведения; `ACTION_METHOD` строится лениво из каталога. `_BACKENDS`/`READ_DISPATCH_SOURCES` оставлены явными compat-константами до P3.
- `handlers` больше не содержит `WORDSTAT_EXPECTED_COST_RUB`; карта вынесена в `billing.units.EXPECTED_COST_RUB` (значения идентичны), guard-тест `tests/test_plugin_core_isolation.py`.
- Добавлен `tests/test_plugin_registry_compat.py`.

**Инварианты:** контракт MCP (4 tools), порядок `SOURCE_ORDER`, accountless/units/oauth/web_redirect semantics сохранены; `MAIS_MCP_WRITE_ENABLED` default `false`; fail-closed manifest validation сохранён.

## P2 Max pilot as self-contained integration plugin folder (2026-12-19)

**Контекст:** P2 плана plugin-архитектуры после P1a/P1b. Нужен эталон переносимой папки интеграции.

**Решение:**
- Добавлен pilot `app/integrations/plugins/max/` (manifest.json, plugin.py, backend.py, actions/*.json, units.json, __init__). `providers/max/live.py` оставлен compat-shim на canonical backend.
- `catalog.loader` агрегирует actions из plugin `actions/` + legacy `catalog/actions` (plugin-first, duplicate fail-closed). Max action cards перенесены в plugin folder.
- `runtime`/discovery мерджит plugin folders с legacy manifests (plugin wins по code), public order = `SOURCE_ORDER`.
- `billing.units` подмешивает plugin `units.json` (max units source of truth) с проверкой конфликтов.
- Добавлен `tests/test_plugin_portability.py` (валидация в изоляции, no /srv|/etc/mais literals, no cross-plugin imports).

**Инварианты:** поведение max/контракт не изменены; другие интеграции остаются на legacy manifests; `MAIS_MCP_WRITE_ENABLED` default `false`; секретов/DB-настроек в папке плагина нет.

## P3 Migrate integrations into plugin folders (2026-12-19)

**Контекст:** P3 плана plugin-архитектуры после P2 (max pilot). Нужно перенести остальные интеграции в самодостаточные папки.

**Решение:**
- Перенесены `disk,audience,callibri,metrica,direct,wordstat` в `app/integrations/plugins/<code>/` (manifest/plugin/backend/actions/units/__init__). `providers/*` оставлены compat-shim реэкспортами.
- Action cards перенесены в plugin actions (глобальный каталог очищен для мигрированных; vk_ads оставлен). Per-integration units перенесены в `units.json`.
- Runtime/loader/registry compat сохранены; plugin manifests имеют приоритет. Legacy `integrations/manifests/*` пока сохранены для manifest-compat полного набора (follow-up).
- Обновлены тесты/standard/portability checks.

**Инварианты:** контракт/порядок/поведение сохранены; xmlriver backend не затронут; `MAIS_MCP_WRITE_ENABLED` default `false`; секретов нет.

## P4 Integration settings + configurable oauth_flow (2026-12-19)

**Контекст:** P4 плана plugin-архитектуры. Тип подключения (web_redirect vs code_flow) был размазан по коду/env и не настраивался в админке.

**Решение:**
- Добавлена таблица `integration_settings` (per-key, non-secret) + сервис `app/integrations/settings.py` (allowlist ключей, JSON validation).
- `oauth_flow` настраивается per-integration: приоритет `MAIS_MCP_OAUTH_WEB_REDIRECT` env (deprecated compat, highest) > DB `integration_settings` > default (direct=code_flow, metrica/disk/audience=web_redirect).
- `auth/oauth_apps.web_redirect()` читает effective oauth_flow; admin OAuth apps UI показывает effective значение/источник и позволяет сохранить oauth_flow в DB.

**Инварианты:** секреты не хранятся в integration_settings; /admin/oauth-apps сохранён; существующие flows byte-compatible; `MAIS_MCP_WRITE_ENABLED` default `false`.

## P5 Plugin cleanup (vk_ads plugin + manifest compat) (2026-12-19)

**Контекст:** После P3 оставались legacy manifest-дубли и vk_ads не был мигрирован в plugin-папку.

**Решение:** `vk_ads` мигрирован в `app/integrations/plugins/vk_ads/*` (compat shim сохранён). Loader/manifest discovery сделан plugin-aware (plugin manifest приоритетный, legacy только для отсутствующих), дубли legacy manifests удалены; `SOURCE_ORDER` и fail-closed сохранены. XMLRiver не затронут.

**Инварианты:** секретов нет; `MAIS_MCP_WRITE_ENABLED` default `false`; VK Ads остаётся read-only и default-off.
