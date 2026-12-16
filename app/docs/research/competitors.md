# Конкуренты и аналоги MAIS MCP (исследование)

Дата: 2026-12-14  
Статус: рабочий research-артефакт (для PRD/roadmap)  
Автор: OpenCode (Iceman Contributor Free)

## 1. Контекст и метод

**MAIS MCP (наш продукт):** self-hosted MCP-сервер/кабинет для маркетинговых данных Яндекса + Callibri + MAX. Публичный фасад — 4 MCP-инструмента (`list_integrations`, `search_actions`, `get_action_knowledge`, `execute_action`), 7 источников в scope (`direct`, `metrica`, `wordstat`, `callibri`, `disk`, `audience`, `max`), 77 action-определений в каталоге (`app/catalog/actions/*.json`), Flask+Waitress, SQLite, кабинет/админка, биллинг (выключен по умолчанию), DB-backed secrets, OAuth per-source. Контракт ориентирован на Atlas MCP.

**Цель исследования:** понять конкурентное поле, зафиксировать различия по продуктовой модели/функциям/рискам и выделить выводы для ТЗ и roadmap.

**Метод (быстрое desk research):**
- просмотр публичных страниц/документации Atlas MCP и Lidfly;
- просмотр README/репозиториев GitHub-конкурентов (звёзды/описание/возможности по состоянию на 2026-12-14);
- сопоставление с фактическим состоянием MAIS MCP по коду/README в репозитории.

> Ограничение: часть SaaS-деталей (внутренние лимиты/полная tool-схема) не раскрыта полностью публично; где данных нет — пометка `н/д`/`по публичным материалам`.

## 2. Карта рынка (кто конкурирует с нами)

### Прямые конкуренты (тот же JTBD: «подключить ИИ к рекламным/аналитическим данным РФ»)
1. **Lidfly** (SaaS, RU) — сильный коммерческий конкурент: ИИ-маркетинг платформа + MCP endpoint для внешних ИИ-клиентов.
2. **Atlas MCP** (SaaS, RU) — ближайший продуктовый аналог/референс по модели «MCP + кабинет интеграций».
3. **Yurich-ru/yandex-ads-mcp** (open-source, self-hosted) — широкий охват Direct+Metrica+Audience+Wordstat.
4. **stufently/yandex-mcp** (open-source, self-hosted) — монорепо MCP по Yandex API (TS).
5. **seyka-ai/yandex-tools-mcp** (open-source, self-hosted) — npm-пакеты по сервисам Яндекса.
6. **georgy-agaev/yandex-direct-metrica-mcp** (open-source + PRO) — Direct/Metrica/Wordstat/Audience + BI/дашборды.
7. **askads/mcp-yandex-direct** (hosted read-only + local full) — сильный UX для Direct, фокус на одном источнике.
8. Узкие open-source серверы (Metrica-only и т.п., напр. BoxLab/yandex-metrica-mcp) — частичные альтернативы.

### Смежные альтернативы (не прямой 1:1 конкурент)
- Универсальные MCP-коннекторы к Ads/Analytics (Windsor.ai, Adzviser, Supermetrics-подобные MCP-шлюзы, Zapier MCP и др.) — обычно сильны в Google/Meta/междунар. стеке, слабее в глубине Яндекс/РФ-специфики.
- Ручные выгрузки/BI/скрипты/собственные агенты без MCP-контракта.
- BI/дашборд-платформы (без agentic execution через MCP).

## 3. Короткие профили конкурентов

### 3.1 Lidfly (lidfly.ru) — коммерческий SaaS-конкурент (широкая платформа)
- **Позиционирование:** «ИИ-маркетолог для бизнеса»; ИИ для рекламы, сайта, соцсетей, продаж; свой чат + подключение внешних ИИ (ChatGPT/Claude/Codex/Cursor и др.).
- **Модель:** облачный SaaS (кабинет, тарифы, агенты, встроенный чат) + MCP-сервер для внешних клиентов.
- **MCP/подключение (по docs):** MCP endpoint `https://lidfly.ru/mcp/v3` (OAuth по email или API-ключ аккаунта), также legacy/спец endpoints (`/mcp`, `/mcp/lite`, `/mcp/vk`, `/mcp/workspace`, `/mcp/accounting` и др.). Есть инструкции для Claude/Codex/ChatGPT/Cursor/OpenCode/VS Code и др.
- **Охват (по публичным материалам):** Яндекс Директ, Метрика, Wordstat, Вебмастер, Аудитории, AppMetrica, Яндекс Товары/Еда; VK Реклама, ВКонтакте, Telegram, MAX, Авито/Авито Реклама; сайты/магазины/агенты; бухгалтерия (отдельный endpoint). Для Директа/Метрики заявлено **156 инструментов** (77 чтение / 79 действий).
- **UX/фичи:** встроенный ИИ-чат, готовые сценарии, агент-продавец/автозадачи, проекты/клиенты, тарифы, подтверждение изменений перед записью, поддержка.
- **Цены (публично):** Рекламодатель 990 ₽/30 дней, Агентство 4 990 ₽/30 дней, Агенты 1 190 ₽/30 дней, сайты отдельно; 7 дней бесплатно (без карты, по сайту).
- **Сильные стороны:** очень сильная продуктовая упаковка (не только MCP), широкий RU-охват, быстрый onboarding, встроенный чат+агенты, понятный GTM.
- **Слабые/рисковые зоны (для клиента):** SaaS-зависимость и закрытая реализация, риски vendor lock-in, широта продукта может усложнять контроль/прозрачность; для self-hosted/кастомного контура менее гибок.

### 3.2 Atlas MCP (atlas-mcp.ru) — продуктовый ориентир по MCP-кабинету
- **Позиционирование:** «подключите ИИ-агента к рекламе, аналитике и CRM»; ChatGPT/Claude/Codex/Cursor и др.
- **Модель:** облачный SaaS + веб-кабинет (интеграции, проекты, подписки/лимиты), подключение через MCP.
- **Охват (по публичным материалам):** 30+ сервисов (Яндекс Директ/Метрика/Вебмастер/Wordstat/Audience, Bitrix24, amoCRM, RetailCRM, Calltouch, Callibri, UIS/CoMagic, Mango, Novofon, Roistat, Tilda, Avito, Ozon, Wildberries, Google и др.).
- **UX/фичи:** проекты/контекст бизнеса, кейсы, документация по источникам, подключение агентов, чат поддержки в Telegram, упор на безопасность (по умолчанию чтение).
- **Сильные стороны:** breadth интеграций, продуктовая упаковка (кабинет+проекты+контекст), low-friction onboarding, документация.
- **Слабые/рисковые зоны:** SaaS-зависимость, закрытый код/инфраструктура, стоимость/лимиты (детали н/д публично).

### 3.3 Yurich-ru/yandex-ads-mcp
- **Ссылки:** https://github.com/Yurich-ru/yandex-ads-mcp (≈58★ на момент проверки)
- **Охват:** Direct (86 tools), Metrica (43), Audience (23), Wordstat (5) — всего 152 инструмента.
- **Модель:** self-hosted Python MCP server (stdio), конфиг через env/Claude config.
- **Сильные стороны:** очень широкий функционал (CRUD), мульти-аккаунт, safety-флаги (`YD_READONLY`, `YD_CONFIRM`, allowed logins), retry/backoff, sandbox, partial-success.
- **Слабые стороны:** нет веб-кабинета/биллинга/мульти-тенант SaaS-слоя; «толстый» tool surface (152 инструмента); секреты/env-практика; нет продуктового onboarding как у SaaS.

### 3.4 stufently/yandex-mcp
- **Ссылки:** https://github.com/stufently/yandex-mcp (≈24★)
- **Охват:** 5 пакетов (Search, Wordstat, Webmaster, Metrika, Direct), 94 tools.
- **Модель:** open-source монорепо (TS/Node), Claude Code plugin.
- **Сильные стороны:** модульность по пакетам, покрытие Webmaster/Search, удобство для разработчиков.
- **Слабые стороны:** нет единого продуктового кабинета/биллинга; распределённая настройка пакетов; не SaaS.

### 3.5 seyka-ai/yandex-tools-mcp
- **Ссылки:** https://github.com/seyka-ai/yandex-tools-mcp (≈75★)
- **Охват:** npm-пакеты Wordstat, Search, Webmaster, Metrika, Direct.
- **Модель:** self-hosted dev-инструменты (npm), акцент на SEO/PPC research.
- **Сильные стороны:** простая установка через npm, хороший SEO/keyword angle.
- **Слабые стороны:** не «кабинет + MCP-платформа»; меньше операционных функций (аудит, роли, биллинг, managed OAuth UX).

### 3.6 georgy-agaev/yandex-direct-metrica-mcp
- **Ссылки:** https://github.com/georgy-agaev/yandex-direct-metrica-mcp (≈9★)
- **Охват:** Direct + Metrica + Wordstat + Audience (+ Search SERP), raw+HF слои, дашборды.
- **Модель:** Docker MCP (stdio), public read-only + PRO (приватный плагин/BI option 2), accounts.json/.env.
- **Сильные стороны:** сильная аналитическая подача (dashboard HTML+JSON), BI sync концепция, multi-account registry, явный read-only контракт public-режима.
- **Слабые стороны:** сложнее операционно (Docker/env/accounts), нет веб-кабинета/мульти-тенант управления как продукта; PRO закрыт.

### 3.7 askads/mcp-yandex-direct
- **Ссылки:** https://github.com/askads/mcp-yandex-direct (≈15★), hosted endpoint https://mcp.askads.ru/yandex
- **Охват:** только Yandex Direct (46 инструментов local full; hosted URL — read-only).
- **Модель:** гибрид: hosted read-only MCP по URL + локальный npx (полный доступ).
- **Сильные стороны:** очень низкий порог входа (URL, OAuth-поток), хороший UX промптов, агентские/мульти-аккаунт сценарии.
- **Слабые стороны:** узкий охват (Direct only), hosted-зависимость для простого сценария, закрытая часть сервиса.

### 3.8 Узкие/нишевые (пример)
- **BoxLab-Ltd/yandex-metrica-mcp** (≈17★) — только Metrica, простой read-only use case. Конкурирует точечно.

## 4. Сравнительная таблица (главное)

| Критерий | **MAIS MCP (наш)** | **Lidfly** | **Atlas MCP** | **Yurich-ru/yandex-ads-mcp** | **stufently/yandex-mcp** | **seyka-ai/yandex-tools-mcp** | **georgy-agaev/yandex-direct-metrica-mcp** | **askads/mcp-yandex-direct** |
|---|---|---|---|---|---|---|---|---|
| Тип продукта | Self-hosted продукт (MCP + web cabinet) | SaaS AI-платформа + MCP endpoint | SaaS + кабинет + MCP | OSS MCP server | OSS MCP monorepo | OSS MCP packages | OSS/PRO MCP server | Hybrid (hosted URL + OSS local) |
| Целевая ниша | Яндекс + Callibri + MAX, RU маркетинг | Бизнес/агентства: реклама+сайт+соцсети+агенты | Маркетинг/CRM/ecom RU+ | Яндекс реклама/аналитика | Yandex APIs для dev/аналитики | Yandex APIs для SEO/PPC | Direct/Metrica analytics + BI | Только Direct |
| Источники (покрытие) | 7 (direct,metrica,wordstat,callibri,disk,audience,max) | Широкий RU-набор (Direct/Metrica/Wordstat/Webmaster/Audience/AppMetrica, VK/Avito/TG/MAX, сайты и др.) | 30+ (по сайту) | 4 (Direct,Metrica,Audience,Wordstat) | 5 (Search,Wordstat,Webmaster,Metrica,Direct) | 5 (Search,Wordstat,Webmaster,Metrika,Direct) | 4 + Search SERP (Direct/Metrica/Wordstat/Audience) | 1 (Direct) |
| MCP фасад / поверхность | 4 инструмента, action-catalog (77 actions) | MCP v3 + legacy endpoints; Direct/Metrica заявлено 156 tools | MCP-платформа (детали tool-surface н/д публично) | 152 инструмента (tool-per-operation) | 94 инструмента | Набор по пакетам (точно н/д в одном числе) | Raw + HF + dashboard tools (public/pro) | 46 инструментов (local) |
| Discovery/контрактность | Сильная (search/get_knowledge/execute, schema) | Есть meta-tools/search_tools/skills (по docs v3) | Продуктовая оболочка, контекст проектов | Слабее (большой список tools) | Средне (по пакетам) | Средне (по пакетам) | Средне/сильно (HF+raw слои) | Средне (tool list) |
| Режимы read/write safety | Контрактные режимы; write ограничен политикой | Подтверждение перед изменениями (по продукту/доке) | Чтение по умолчанию, изменения с согласием | CRUD + safety env (`YD_READONLY`,`YD_CONFIRM`) | Зависит от пакета | Зависит от пакета | Public read-only; Pro writes с флагами | Hosted read-only; local full write |
| Веб-кабинет / onboarding | Есть (Flask/Jinja, интеграции, админка, billing UI) | Есть (сильный SaaS UX, чат, сценарии, тарифы) | Есть (сильный SaaS UX: проекты/подписки/инструкции) | Нет | Нет | Нет | Нет (CLI/Docker/setup script) | Частично (внешний кабинет Ask Ads для hosted) |
| Мульти-тенант / пользователи | Есть (пользователи, сессии, admin impersonation) | Есть (проекты/клиенты/агентства) | Есть (SaaS аккаунты/проекты) | Нет продуктового multi-tenant | Нет | Нет | Multi-account registry, но не SaaS users | Multi-account/agency use cases |
| OAuth/секреты | Per-source OAuth apps в админке, секреты в БД (Fernet), env bootstrap | OAuth/API-key модель, токены в платформе | OAuth/управляемое подключение (детали н/д) | Токены/env | Токены/env | Токены/env | .env/accounts.json; auth helper | Hosted OAuth / local token |
| Биллинг/лимиты | Есть модель тарифов/usage/лимитов (флаг выкл.) | Есть тарифы/лимиты/баланс (публично) | Есть подписки/лимиты (коммерч.) | Нет | Нет | Нет | Нет (PRO licensing отдельно) | Freemium/hosted модель (детали н/д) |
| Наблюдаемость/аудит | audit/usage events, admin pages, jobs/retention | Продуктовые логи/статусы (детали н/д публично) | Продуктовая аналитика (н/д публично) | Логи/guardrails | н/д | н/д | traceable outputs/дашборды | н/д |
| Установка/порог входа | Средний (self-host + env + БД) | Низкий (SaaS) | Низкий (SaaS) | Средний (Python+env) | Средний (Node/npm) | Низкий/средний (npm pkgs) | Средний/высокий (Docker+.env) | Очень низкий для hosted URL |
| Расширяемость | Средняя (каталог actions + provider adapters) | Высокая продуктово (закрытая) | Высокая продуктово (закрытая) | Высокая в коде, но tool-surface растёт | Хорошая модульность пакетов | Хорошая модульность пакетов | Средняя (ядро+HF) | Низкая (Direct-only) |
| Лицензия/контроль | Внутренний/контролируемый контур | Проприетарный SaaS | Проприетарный SaaS | OSS (см. repo) | OSS (см. repo) | OSS (см. repo) | OSS public + PRO private | OSS + hosted service |
| Риски | Нужно довести live/продуктовую зрелость, breadth меньше SaaS | Lock-in, закрытая реализация, широкий scope вне MCP | Lock-in/цена | Сложность и безопасность self-host | Фрагментация пакетов | Фрагментация пакетов | Операционная сложность | Узкий scope |

## 5. Наблюдения (что важно для MAIS MCP)

1. **Прямые коммерческие референсы теперь два: Lidfly и Atlas MCP.** Lidfly сильнее как «всё-в-одном AI-маркетинг платформа» (чат, агенты, сайты, соцсети, тарифы), Atlas — ближе как «MCP-коннектор/кабинет интеграций».
2. **Наше уникальное позиционирование:** self-hosted/контролируемый продуктовый контур (кабинет + пользователи + админка + OAuth apps + биллинг-модель + audit/usage) с компактным 4-tool MCP-фасадом и каталогом действий.
3. **OSS-конкуренты давят количеством операций.** Yurich-ru (152 tools) и stufently (94) дают быстрое покрытие, но перегружают tool-surface. Наш action-catalog + discovery — сильный архитектурный плюс.
4. **Lidfly подтверждает рыночный спрос на MCP+подтверждения+простой onboarding.** У них уже есть MCP endpoint, OAuth/API-key, инструкции по клиентам и safety-модель подтверждений.
5. **Ниша MAIS уже шире «только Direct/Metrica/Wordstat»** за счёт Callibri/Disk/Audience/MAX. Это важно удерживать как дифференциатор в RU-стеке.
6. **Слабое место сейчас — не архитектура, а product readiness:** live credentials/smoke proof, понятный onboarding, сценарии, документация по подключению, завершённость кабинета/биллинга, доверие (безопасность/аудит).

## 6. Выводы для ТЗ / Roadmap (предварительно)

### Что обязательно сохранить (наши сильные стороны)
- 4-tool публичный контракт и discovery-модель.
- Явные режимы/политики безопасности (read-only по умолчанию, подтверждения на write).
- DB-backed secrets + audit + нормальная админка.
- Каталог действий как единый источник правды.
- Self-hosted контроль и предсказуемая архитектура.

### Что нужно догнать/сделать лучше конкурентов
- **Продуктовая готовность live-контура:** стабильные OAuth flows, smoke/evidence, понятные статусы ошибок/re-auth.
- **Onboarding:** «подключи за 5 минут» (инструкции для ChatGPT/Claude/Cursor/Codex/OpenCode, готовые URL/токены/проверка).
- **Сценарные пакеты (playbooks):** готовые маркетинговые сценарии/промпты/шаблоны отчётов.
- **Проектный контекст:** бизнес-контекст/KPI на уровень владельца/проекта.
- **Надёжность и прозрачность:** статус интеграций, health, понятные лимиты/квоты, логи без секретов.
- **UX кабинета:** довести до уровня, где бизнес-пользователь понимает «что подключено / что сломано / что делать дальше».

### Что не делать сейчас (во избежание распыления)
- Не превращать продукт в «всё-в-одном» (сайты/генерация креативов/SMM-автопостинг) до закрытия ядра MCP.
- Не гнаться за 30+ интеграциями Atlas/Lidfly ценой качества.
- Не раздувать MCP-фасад до 100+ инструментов.
- Не включать биллинг/платежи в прод до подтверждённого live-контура и требований 54-ФЗ.

## 7. Предлагаемые разделы для следующего документа (ТЗ/PRD)

1. Цель продукта и ICP (кто пользователь: маркетолог/агентство/владелец бизнеса/аналитик).
2. Core use cases (5–10) + критерии успеха.
3. Границы MVP/Release (in/out, по источникам и режимам).
4. Архитектура (MCP фасад, каталог actions, providers, auth/secrets, cabinet).
5. Безопасность и комплаенс (секреты, PII, аудит, права, write-политика).
6. UX кабинета (интеграции, подключение агента, проекты/контекст, статус/ошибки).
7. Наблюдаемость и эксплуатация (логи, метрики, алерты, retention, backup).
8. План релизов (Roadmap) с DoD и метриками.

## 8. Источники (публичные)

- Lidfly: https://lidfly.ru/ , https://lidfly.ru/tarif/ , https://lidfly.ru/docs/quickstart , https://lidfly.ru/docs/yandex-direct
- Atlas MCP: https://atlas-mcp.ru/ , https://atlas-mcp.ru/docs , https://atlas-mcp.ru/docs/mcp
- Yurich-ru/yandex-ads-mcp: https://github.com/Yurich-ru/yandex-ads-mcp
- stufently/yandex-mcp: https://github.com/stufently/yandex-mcp
- seyka-ai/yandex-tools-mcp: https://github.com/seyka-ai/yandex-tools-mcp
- georgy-agaev/yandex-direct-metrica-mcp: https://github.com/georgy-agaev/yandex-direct-metrica-mcp
- askads/mcp-yandex-direct: https://github.com/askads/mcp-yandex-direct
- BoxLab-Ltd/yandex-metrica-mcp: https://github.com/BoxLab-Ltd/yandex-metrica-mcp
- Локальный контекст продукта: `README.md`, `project.yaml`, `app/catalog/actions/*`
