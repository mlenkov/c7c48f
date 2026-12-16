# First search — готовые решения до написания коннекторов

**Дата:** 2026-11-30. Правило: перед написанием каждого Яндекс-коннектора сначала
ищем готовый MCP/клиент и решаем, можно ли его взять. Результат — этот файл.

## Поисковые запросы

| # | Запрос | Найденное | Решение |
| --- | --- | --- | --- |
| Q1 | `github Yandex Direct MCP server existing implementation 2026` | `askads/mcp-yandex-direct`, `gmen1057/yandex-direct-mcp` (80 tools), `theYahia/yandex-direct` (30 tools), Ruby-сервер из topic `yandex-direct` | Не берём как ядро: открывают прямой доступ к токену иоткрывают 30–80 инструментов, нет 4-инструментного фасада и подтверждения |
| Q2 | `github Yandex Metrica MCP server Wordstat MCP server existing 2026 API` | `theYahia/yandex-metrika-mcp` (15 tools), `artgas1/yandex-metrika-mcp` (108 методов), `askads/mcp-yandex-metrica`, `altrr2/yandex-tools-mcp` (`yandex-wordstat-mcp`) | Не берём как ядро по тем же причинам; используем как справочник полей API |
| Q3 | `Yandex Search API Wordstat endpoint region phrase requests` | Официальная справка Wordstat в Yandex Search API (Cloud), `wordstat-getregionsdistribution`; `baltic-tea/yandex-wordstat-mcp` с `getRegionsTree` | Официальный API — источник полей; готовый MCP — только справочник формата `by_id`/`by_name` |

## Обоснование отказа от готовых MCP

1. **Контракт.** Наш публичный фасад — ровно 4 инструмента. У найденных серверов
   15–108 инструментов; подключение любого из них как ядра сделало бы `tools/list`
   несовместимым с Atlas.
2. **Секреты.** Готовые серверы принимают OAuth/API-токен через env или аргументы
   и часто допускают передачу credential-полей. Наш контракт требует зашифрованного
   хранилища и запрета токенов в `input`, ответах и логах.
3. **Подтверждение.** Ни у одного из найденных серверов нет фазы `prepare` →
   `summary_hash` → `execute` → `status` с отдельным согласием в чате.
4. **Граница аккаунта.** У них нет owner-scoped `connection_id`, выдаваемого только
   `list_integrations`, и проверки владельца до запроса к провайдеру.

## Что берём

- **Только дисциплину/поля:** названия endpoint'ов и параметры (`SelectionCriteria`,
  `FieldNames`, `ReportType`, `DateRangeType`, `counter_id`, `date_from/date_to`,
  region tree `by_id`/`by_name`).
- **Только из локальных скиллов:** последовательность аудита Директа и Wordstat-справку
  без копирования кода (см. `AGENTS.md` экосистемы, правило «код не копируй»).

## Итог

Ни один внешний MCP не интегрируется в MVP. Каждый коннектор в `providers/yandex/`
пишется под наш фасад и проходит общий слой авторизации/evidence.

## Не удалось определить

- Лицензии найденных репозиториев не проверены — код не копируется, поэтому риска нет.
- Актуальность версий и совместимость с API 2026 года не проверены; поля помечены
  как источник третьей стороны, а не официальная справка.
- Официальный базовый URL Direct API v5 не снят однозначно — см. `yandex-apis.md`.
