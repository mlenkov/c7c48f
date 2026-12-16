# Дизайн: стандарт интеграций для mais-mcp (2026-12-09)

## Намерение и почему

Требования к интеграциям сейчас живут только в коде (`integrations/descriptor.py`,
`integrations/registry.py`, `providers/registry.py`, `catalog/actions/`) и в ADR.
Когда агент создаёт или правит источник, он не имеет документа «от чего нельзя
отходить» и может разойтись с выработанным стандартом. Нужен один источник
истины + механическая защита от отклонений.

## Цели

- Зафиксировать: что **обязательно** для любой интеграции (инварианты),
  что **варьируется** между источниками и чем именно (точки вариативности),
  и что нужно сделать **вне манифеста** при добавлении/правке.
- Агент, читающий `AGENTS.md`, гарантированно попадает на этот документ.
- Отклонения, которые можно проверить кодом, ловит suite, а не ревью.

## Не-цели (anti-goals)

- Не менять публичный контракт 4 MCP-инструментов, схему БД, поведение фасада.
- Не превращать документ в JSON-схему с новым валидатором поверх существующего
  `IntegrationDescriptor` (строгая валидация уже есть и покрыта тестами).
- Не дублировать в инспекторе проверки, уже покрытые `tests/test_integration_registry.py`
  (парсинг, `SOURCE_ORDER`==файлы, `identity`-ссылка на поле, `secret`→`password`).

## Подходы (рассмотрены)

- **A** — только документ `docs/integration-standard.md`. Дёшево, но ничто не
  молчит при отклонении.
- **B (выбран)** — A + строка-указатель в `AGENTS.md` + инспектор-тест.
- **C** — только правила в `AGENTS.md`. AGENTS.md раздуется, детали не удержать.

## Решённые части

1. **Документ `docs/integration-standard.md`** (русский, идентификаторы — английский):
   - инварианты: ровно 4 инструмента; `connection_id` — граница аккаунта;
     evidence в каждом ответе; секреты только `.env`/`.secrets`; подтверждение
     `prepare→execute`; fixture только по явному флагу (`MAIS_MCP_LIVE_SOURCES`);
     молчаливый fallback на fixture запрещён; «один файл — один владелец» для
     схемы БД; гейты P0–P4 из `docs/PRIORITIES.md`;
   - обязательный скелет манифеста (поля `IntegrationDescriptor`) и таблица
     точек вариативности: `auth.kind`, `auth.connect_flow`, состав/роли
     `fields[]`, `verification`, `oauth`+`default_scopes`, `available`,
     `default_units`, `cabinet_summary`/`summary`;
   - эталоны: `direct` (oauth_or_manual), `callibri` (verify_then_select),
     `wordstat` (accountless), `max` (manual + identity `chat_id`);
   - чеклист добавления источника — все точки правки вне манифеста:
     `providers/registry.py` (`ACTION_METHOD`, `_BACKENDS`), `SOURCE_ORDER`,
     `catalog/actions/*.json`, `billing/units.py`, live-флаги `.env`,
     `oauth_apps` для OAuth-источников, тесты;
   - антипаттерны из реальных инцидентов: фикстурный `account_ref` в
     `Client-Login` (D072), дублирование формулы выбора backend, TSV-парсинг
     без учёта строки-заголовка Direct;
   - ссылки: `docs/contract.md`, `docs/DECISIONS.md` (D064–D072),
     `docs/PRIORITIES.md`, `docs/superpowers/specs/`.
2. **`AGENTS.md`** — короткий блок (5–8 строк): правишь/добавляешь интеграцию →
   сначала `docs/integration-standard.md`; не отходить от стандартных полей.
3. **`tests/test_integration_standard.py`** — инспектор только
   cross-файловых требований, которых нет в `test_integration_registry.py`:
   - у каждого манифеста `code` есть в `providers/registry._BACKENDS`;
   - у каждого `available: true` источника ≥1 действие в `catalog/actions`,
     и у каждого каталога действия `source` указывает на существующий манифест;
   - `requires_connection: false` ⇒ `auth.kind == "accountless"`,
     `auth.fields == []`, `oauth: false`;
   - `oauth: true` ⇒ `default_scopes` непустой; `oauth: false` ⇒ пустой;
   - в `fields[]` роли только из разрешённого набора (`identity`, `metadata`,
     … — как задокументировано в `descriptor.py`).

## Остаётся исполнителю

- Написать документ, блок в `AGENTS.md`, инспектор; прогнать полный suite
  (baseline 1260) и процитировать вывод.
- Субъективные требования (качественный `summary`, корректность scopes) —
  только текстом, в документе.
