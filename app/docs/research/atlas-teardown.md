# Глубокий разбор продукта Atlas MCP

**Дата:** 2026-11-30. **Метод:** живой MCP-фасад с реальным токеном, Inspector CLI,
`tools/list --strict`, `tools/call`, сравнение со справкой. Источники — `evidence.json`
(EV-25…EV-28). Всё, что ниже, — `OBSERVED`; выводы помечены `INFERRED`.

## 1. Фасад и режимы

`tools/list` возвращает ровно 4 инструмента. `execute_action` содержит `$defs.request`
с `oneOf` из **5 ветвей** — по каждой ветви режима:

| Режим | required | допустимые поля |
| --- | --- | --- |
| `read` | `action_id`, `mode` | + `connection_id`, `correlation_id`, `input`, `idempotency_key` |
| `prepare` | `action_id`, `mode`, `input`, `idempotency_key` | + `connection_id`, `correlation_id` |
| `execute` | `action_id`, `mode`, `intent_id`, `confirmation` | + `connection_id`, `correlation_id` |
| `status` | `action_id`, `mode`, `intent_id` | + `connection_id`, `correlation_id` |
| `reconcile` | `action_id`, `mode`, `intent_id` | + `connection_id`, `correlation_id` |

`connection_id` — UUID v4 с жёстким regex; `idempotency_key`/`intent_id` — UUID
(version 1–8) с regex; `confirmation` — `const: agent_chat_confirmed`, `confirmed: true`,
`summary_hash` = 64 hex. `outputSchema` у `execute_action` — `{type: object}` без деталей.

Наш фасад совпадает по всем fünf ветвям и regex-форматам.

## 2. Карточка знания (полный конtract)

`get_action_knowledge` возвращает **22 обязательных поля**:
`action_id, version, integration_id, title, summary, aliases, tags, description,
when_to_use, when_not_to_use, constraints, limitations, limits, risk,
requires_full_access, examples, errors, permissions, usage_rules, confirmation_rules,
input_schema, output_schema`.

Ключевые семантики:

- `usage_rules.mode`: `none` / `tool_call` / `audit_only`, `applies_only_to_execute: true`.
  `audit_only` означает платную/read-j-unit операцию, которую нельзя «просто повторить».
- `confirmation_rules`: `required_for_execute` + `mode` (`none` для чтения).
- `permissions`: `scope` (`user`), `access_mode` (`bootstrap`/`standard`),
  `connection_required_for_execute`, `knowledge_grants_access: false`
  (знание **не** даёт доступ само по себе).
- `errors[]`: `{code, summary, retryable}`. У Wordstat: `invalid_input`,
  `quota_exceeded`, `conflict` (retryable), `provider_error` (retryable, оплата возвращена).
- `constraints` отделены от `limitations` (ограничения входа vs продуктовые границы).
- `limits` содержат **денежные квоты** (0.02/0.05 ₽ за unit, 20 бесплатных единиц
  за московские сутки) и границы ответа (500 точек / 2 MiB).

Входные схемы Wordstat:
- `wordstat.dynamics.get`: `phrase`, `period` (monthly/weekly/daily), `from_date`,
  `to_date|null`, `regions` (≤100), `direct_region_ids` (≤100), `devices` (≤3).
- `wordstat.regions.distribution.get`: `phrase`, `region` (all/cities/regions), `devices`.
- `wordstat.regions.tree.get`: `{refresh?: boolean}`.
- `wordstat.glossary.get`: `kind` (operation/field/enum/object_type), `limit` ≤2000, `offset` ≤100000.
- `wordstat.semantics.submit`: `phrases` (1..500, ≤2000 chars), `num_phrases` ≤2000,
  `regions`, `devices`, `page_offset` ≤10000000, `include_top_requests`,
  `include_associations`, `max_inline_rows` ≤5000.

## 3. Каталог, видимый пользователю

`search_actions` с `query="a"` вернул **19 действий**: 11 `wordstat.*` и 8
`project_context.*` (внутренний source `atlas`). `direct.*` и `metrica.*` **не видны**,
пока пользователь не подключил соответствующие источники (у нас подключений нет).
Типовая ошибка при запросе отсутствующего действия: `Resource not found`.

С.fields ответа `search_actions`: `action_id, integration_id, version, title, summary,
tags, access_mode, kind, risk, requires_full_access, source_account_kind`, плюс
`next_cursor`. `access_mode` = `bootstrap` для контекстных действий и `standard`
для Wordstat.

## 4. Таксономия ошибок (наблюдаемая + документальная)

| Код | Где | Примечание |
| --- | --- | --- |
| `tool_not_found` | tools/call с неизвестным именем | «Tool 'x' not found on server» |
| `error` | неизвестный action / режим / лишние поля | message содержит список допустимых полей |
| `not_found` | действие не найдено на этапе prepare | `requestState: not_sent`, `stage: prepare` |
| `unauthenticated` | POST /mcp без токена | HTTP 401 |
| `invalid_input` | карточки Wordstat | schema/bounds |
| `forbidden` | чужой connection_id | docs/safety |
| `provider_error` / `quota_exceeded` / `conflict` | карточки Wordstat | `retryable` указан в карточке |
| `reauth_required` | docs/sources | OAuth устарел |

`requestState: not_sent` и `stage` — важные поля: клиент видил, что запрос к провайдеру
**не отправлялся**. Наш ответ ошибки должен нести тот же смысл.

## 5. Пагинация и$$ partial coverage

`list_integrations`: `limit` ≤100, `cursor`, `connection_offset`, `next_cursor`,
`next_connection_offset` внутри integration. `search_actions`: `limit` ≤50, `cursor`,
`next_cursor`. `wordstat.glossary.get`: `limit` ≤2000, `offset` ≤100000.
Это ровно тот паттерн, который требует `rea-tool-design`: optional per-call границы,
сохранение unpaged-поведения при отсутствии параметров и явный `partial` при усечении.

## 6. Что переносим в наш продукт

1. `usage_rules`, `confirmation_rules`, `permissions`, `output_schema` в карточке знания.
2. `context` в `outputSchema` `list_integrations`; `next_connection_offset` при усечении.
3. `tool_not_found` как отдельный код ошибки (вместо общего `invalid_input`).
4. `requestState: not_sent` + `stage` в structuredContent ошибок валидации/доступа.
5. Явные `retryable` в `errors[]` карточек и `content_trust: untrusted` для внешних текстов.
6. Набор из 10 eval-вопросов (4-я фаза `mcp-builder`).
EOF
python3 - <<'PY'
p='docs/research/atlas-teardown.md'; t=open(p,encoding='utf-8').read()
t=t.replace('по всем fünf ветвям','по всем пяти ветвям').replace('полный конtract','полный контракт').replace('клиент видил','клиент видит')
t=t.replace('и$$ partial coverage','и partial coverage')
open(p,'w',encoding='utf-8').write(t)
PY