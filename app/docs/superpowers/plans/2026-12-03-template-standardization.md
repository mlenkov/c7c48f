# Стандартизация шаблонов MAIS MCP — план

> **Статус:** выполнен 2026-12-03. Актуальные детали — `docs/templates.md`,
> ход выполнения — `2026-12-03-template-standardization.progress.md`.

> **Для исполнителя:** работать по шагам, после каждого блока запускать тесты.
> План предполагает нативную реализацию в текущей сессии.

**Цель:** превратить `webapp/templates/` в предсказуемую дизайн-систему:
удалить мёртвые шаблоны, вынести компоненты в Jinja-макросы, зафиксировать
контракт контекста, разложить CSS на слои и добавить проверки.

**Архитектура:** Flask + Jinja2. Шаблоны уже отделены от Python; виды передают
контекст. Добавляем `components/` (макросы), `partials/` (фрагменты layout),
`static/css/` (исходники) + сборку в `static/theme.css`. Внешний вид и маршруты
не меняются.

**Стек:** Flask 3.1, Jinja2 3.1, Waitress, pytest/unittest, Node 24 (stylelint).

**Спецификация:** это решение пользователя от 2026-12-03: чистка + компоненты +
единый контекст + StrictUndefined + CSS-слои + stylelint + шаблонный гид.

## Глобальные ограничения

- Публичный контракт MCP (4 инструмента) и маршруты не меняются.
- Внешний вид страниц не меняется; допустимы только структурные улучшения без
  изменения CSS-классов и текста.
- HTML в Python не добавлять.
- Все проверки — под `.venv/bin/python`; Node-инструменты — через `npx`.
- Секреты и `runs/` не коммитить; в шаблонах не выводить токены.

## Структура файлов

```
webapp/templates/
  layouts/{base_public,auth,cabinet}.html
  partials/{theme_toggle,onboarding,flash}.html
  components/{ui,forms,modals}.html
  public/{landing,login,token_login,docs,legal,error,status}.html
  cabinet/{integrations,projects,agent,catalog,activity,feedback,settings}.html
  admin/{data,users,system,logs}.html
static/
  css/{tokens,base,components}.css
  css/pages/{landing,cabinet,status,data}.css
  theme.css                  # генерируется
scripts/build_css.py
scripts/lint_css.sh
.stylelintrc.json
package.json
docs/templates.md
```

## Задачи

### Task 1: Базовая линия и удаление мёртвых шаблонов

**Файлы:**
- Удалить: `webapp/templates/{base_public,cabinet,login,token_login,legal,docs,error}.html`
- Создать: `tests/test_templates.py`
- Изменить: `webapp/__init__.py` (только тестовый флаг StrictUndefined)

**Интерфейсы:**
- Produces: `create_app()` без изменений; тесты выставляют
  `app.jinja_env.undefined = StrictUndefined`.

- [x] Шаг 1: Сохранить эталон `static/theme.css` и вывод тестов.
- [x] Шаг 2: Удалить 7 неиспользуемых шаблонов; `grep` подтверждает отсутствие ссылок.
- [x] Шаг 3: Написать тест, который рендерит все GET-страницы (public, cabinet,
  admin) с `StrictUndefined` и проверяет 200/ключевые блоки.
- [x] Шаг 4: Запустить тест, убедиться, что он падает на отсутствующих переменных.
- [x] Шаг 5: Исправить контекст (передать недостающие переменные/`|default`).
- [x] Шаг 6: `unittest discover` — зелёный.

### Task 2: Компоненты кабинета и админки

**Файлы:**
- Создать: `webapp/templates/components/{ui,forms,modals}.html`
- Изменить: `cabinet/*.html`, `admin/*.html`, `layouts/cabinet.html`

**Интерфейсы:**
- `ui.page_header(title, lead='', eyebrow='')` — слот `caller` для действий.
- `ui.badge(text, tone='neutral')`, `ui.empty_state(title, text='', icon='')` — слот `caller` для действия.
- `forms.field(label, name, type='text', value='', required=False, hint='')`.
- `modals.modal(id, title, lead='', size='')` — слот `caller` для тела.
- Классы и разметка сохраняются 1:1.

- [x] Шаг 1: Тест макросов (рендер с аргументами, проверка классов/экранирования).
- [x] Шаг 2: Реализовать макросы.
- [x] Шаг 3: Перевести `integrations`, `agent`, `projects`, `catalog`, `activity`,
  `feedback`, `settings`, `admin/*` на макросы.
- [x] Шаг 4: Тесты страниц + сравнение ключевых фрагментов HTML.
- [x] Шаг 5: `unittest discover` — зелёный.

### Task 3: Публичные страницы и layout-фрагменты

**Файлы:**
- Создать: `partials/flash.html`, `partials/public_header.html`, `partials/cabinet_sidebar.html`.
- Изменить: `public/*.html`, `layouts/*.html`.

- [x] Шаг 1: Вынести header/sidebar/flash в partials без изменения разметки.
- [x] Шаг 2: Перевести кнопки/бейджи/пустые состояния публичных страниц на макросы.
- [x] Шаг 3: Тесты публичных страниц и StrictUndefined.
- [x] Шаг 4: Визуальная проверка `/`, `/status`, `/login`, `/docs`.

### Task 4: Единый контекст страниц

**Файлы:**
- Создать: `webapp/navigation.py`
- Изменить: `webapp/views/cabinet.py`, `webapp/views/admin.py`, `webapp/__init__.py`

**Интерфейсы:**
- `navigation.build(owner, active)` → список пунктов (текущий формат).
- Context processor: `site_name`, `current_year`, `nav`, `active`, `user_name`.
- `cabinet()` сохраняет сигнатуру для обратной совместимости.

- [x] Шаг 1: Тест: навигация админа содержит «Данные», у пользователя — нет.
- [x] Шаг 2: Вынести построение nav в `navigation.py`.
- [x] Шаг 3: Контекст-процессор + удаление дублирования.
- [x] Шаг 4: Тесты навигации и StrictUndefined.

### Task 5: CSS-слои и сборка

**Файлы:**
- Создать: `static/css/tokens.css`, `base.css`, `components.css`,
  `static/css/pages/{landing,cabinet,status,data}.css`,
  `scripts/build_css.py`.
- Изменить: `static/theme.css` (генерируемый).

- [x] Шаг 1: Разрезать текущий `theme.css` по секциям на источники.
- [x] Шаг 2: `scripts/build_css.py` конкатенирует в фиксированном порядке.
- [x] Шаг 3: Собрать и сравнить SHA-256 с эталоном — должен совпасть.
- [x] Шаг 4: Вынести общие компоненты (кнопки, формы, бейджи, модалки, таблицы)
  в `components.css`, сохранив каскад; проверить визуально.
- [x] Шаг 5: Тест: `build_css.py --check` падает при расхождении.

### Task 6: Inline-стили и stylelint

**Файлы:**
- Изменить: `admin/system.html`, `public/token_login.html`, `cabinet/integrations.html`,
  `cabinet/agent.html`, `admin/data.html`, CSS.
- Создать: `.stylelintrc.json`, `package.json`, `scripts/lint_css.sh`.

- [x] Шаг 1: Заменить `style="..."` на классы (`modal-actions-start`, `btn-block`, `inline-form`, `panel-narrow`, `api-login-sep`).
- [x] Шаг 2: Добавить stylelint-конфиг (корректность, без форматирования).
- [x] Шаг 3: `npx stylelint "static/css/**/*.css"` — без ошибок.
- [x] Шаг 4: Тесты + визуальная проверка.

### Task 7: Гид, ADR и финальная проверка

**Файлы:**
- Создать: `docs/templates.md`, запись D054 в `docs/DECISIONS.md`.

- [x] Шаг 1: Описать структуру, макросы, контекст, CSS-слои, как добавить страницу.
- [x] Шаг 2: `unittest discover` — все тесты.
- [x] Шаг 3: `build_css.py --check`, `stylelint`.
- [x] Шаг 4: Проверить публичные URL и скриншоты ключевых страниц.

## Проверка

```
.venv/bin/python -m unittest discover -s tests
.venv/bin/python scripts/build_css.py --check
npx stylelint "static/css/**/*.css"
```

## Риски

- CSS-каскад: перестановка правил может изменить вид → сборка обязана быть
  байт-идентичной на первом этапе; общие компоненты выносить только с визуальной
  проверкой.
- StrictUndefined вскроет необъявленные переменные → исправлять контекст, не
  отключать строгость.
- Дубли шаблонов: удалять только после `grep` по `render_template`.
