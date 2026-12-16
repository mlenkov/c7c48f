# Шаблоны и дизайн-система

Веб-слой — Flask + Jinja2. HTML страниц живёт в `webapp/templates/`; Python-виды
передают контекст. Исключения: `webapp/markdown.py` (Markdown → HTML для `/docs`),
`webapp/charts.py` (SVG и подписи осей), динамический цвет легенды в `admin/data.html`.

## Структура

```
webapp/templates/
  layouts/
    base_public.html     # публичные страницы: header/footer, контент
    auth.html            # вход: без сайтового header/footer
    cabinet.html         # кабинет: topbar, sidebar, onboarding, контент
    status.html          # страница статуса: свой header/footer
  partials/
    public_header.html, public_footer.html
    cabinet_topbar.html, cabinet_sidebar.html
    status_header.html, status_footer.html
    theme_toggle.html, onboarding.html, flash.html
  components/
    ui.html              # page_header, badge, empty_state, button, card
    forms.html           # csrf, field, textarea, checkbox
    modals.html          # modal
  public/                # landing, login, token_login, docs, legal, error, status
  cabinet/               # integrations, projects, agent, catalog, activity, feedback, settings
  admin/                 # data, users, system, logs
```

Страница начинается с `{% extends "layouts/..." %}`. Контент — в блоке:

- `base_public.html`: `title`, `meta`, `content`
- `auth.html`: `title`, `content`
- `cabinet.html`: `body`
- `status.html`: `title`, `content`

## Компоненты

Импорт с контекстом:

```jinja
{% from "components/ui.html" import page_header, badge, empty_state, button with context %}
{% from "components/forms.html" import csrf, field, textarea with context %}
{% from "components/modals.html" import modal with context %}
```

### ui.html

```jinja
page_header(title, lead='', eyebrow='')   {# caller — действия справа #}
badge(text, tone='neutral')               {# tone: success, warning, error, neutral #}
empty_state(title, text='', icon='')      {# caller — кнопка действия #}
button(label, variant='', href='', type='button', id='', disabled=false)
card(title, text='', size='default', meta='')   {# size: compact, default, featured; caller — футер #}
```

`page_header` не оборачивает действия в `.page-actions` — если нужен этот контейнер,
добавьте его в caller, чтобы сохранить разметку страницы.

### forms.html

```jinja
csrf()
field(label, name, type='text', value='', required=false, placeholder='',
      hint='', autocomplete='', inputmode='', autofocus=false,
      id='', min='', max='', step='', pattern='', disabled=false)
textarea(label, name, rows=4, value='', required=false, hint='', placeholder='')
checkbox(label, name, checked=false)
```

### modals.html

```jinja
{% call modal("add-token", "Создайте токен", "Лид", "lg") %}
  ...тело модалки...
{% endcall %}
```

`modal` создаёт `.modal` + `.modal-card`; `size='lg'` добавляет `modal-lg`.
Кнопки и `.modal-actions` остаются в caller.

## Контекст страниц

`webapp/navigation.py`:

- `build_nav(owner, active)` — пункты меню; «Данные» только админам.
- `page_context(owner, active)` — `nav`, `active`, `user_name`, `onboarding`,
  `onboarding_prompts`.

`cabinet()` в `webapp/views/cabinet.py` добавляет `title` и рендерит шаблон.
Глобальные `site_name` и `current_year` приходят из context processor в
`webapp/__init__.py`.

## Дизайн-система

Визуальный язык выровнен по OpenCode (opencode.ai / `@opencode/ui`, MIT):
нейтральная шкала `--grey-50…1200`, семантические `--bg/--card/--border/--text`,
типографика Inter + JetBrains Mono, body 15px, mono-подписи 12–13px,
радиусы 3/5/8px, тонкие границы, светлая/тёмная темы.

- Шрифты: `static/fonts/InterVariable.woff2`, `JetBrainsMono-Regular.woff2`
  (OFL, лицензии рядом).
- Тема: `system` / `light` / `dark`, хранится в `localStorage.mais-theme`,
  переключатель циклический; CSS — `light-dark()` + `data-theme`.
- Лендинг: `.oc-page` (левый индекс + контент), `.oc-section`, `.oc-*`.
- Документация: `.docs-page` (левое содержание + prose), id заголовков
  генерируются `webapp/markdown.py`; `md_render()` отдаёт HTML и TOC за один проход.
- Карточки: `.card` + `data-size="compact|default|featured"`; макрос `ui.card`.
- Демо всех компонентов: `/design` (`public/design.html`, `pages/design.css`),
  включая data- и status-паттерны: KPI-карточки, stacked bar chart,
  meter-таблицы, календарь, live-статус, 90-дневные полосы, инциденты, FAQ.
- Графики: `charts.svg_stacked(rows, labels, colors, mode)` — `area` (дни),
  `bars` (недели), `share` (100%); `charts.axis_labels(..., totals=True)`.
  Интерактив в `static/ui.js`: `.chart-cards` + `[data-chart-card]` двусторонне
  подсвечивают ряд; невыбранные сегменты — grayscale; hover столбца —
  фон и затемнение остальных столбцов, hover сегмента — только сегмент; `.chart-tooltip` — hover-легенда
  (цветные метки, серый текст у невыбранных), `.chart-cursor` — движущаяся
  подпись оси.
- Кабинет/данные/статус используют те же токены и компоненты.

Не копировать логотип/wordmark OpenCode и их брендовые ассеты; MAIS-бренд
остаётся своим. Значения токенов — MIT, атрибуция в D055.

## Иконки

Один SVG-спрайт: `static/icons/atlas.svg`. В шаблоне:

```jinja
{% from "components/ui.html" import icon with context %}
{{ icon("service-direct", 32) }}
```

Сервисы: `service-direct`, `service-metrica`, `service-wordstat`,
`service-callibri`, `service-yandex-id`.
UI: `ui-activity`, `ui-folder`, `ui-key`, `ui-plug`, `ui-check`, `ui-arrow-right`.

Полный атлас — `/icons`; спрайт — `/static/icons/atlas.svg`.
Metrica/Callibri — из `atlas-mcp.ru/source-icons`; Direct/Wordstat/Yandex ID —
векторные марки по официальным логотипам.

## CSS

Исходники — `static/css/`:

```
tokens.css        # :root и [data-theme="light"]
base.css          # reset, типографика, auth, theme toggle
components.css    # кнопки, формы, бейджи, таблицы, модалки, пустые состояния
pages/landing.css
pages/docs.css
pages/design.css
pages/cabinet.css
pages/status.css
pages/data.css
```

`static/theme.css` — собранный файл, руками не править.

```bash
.venv/bin/python scripts/build_css.py        # пересобрать
.venv/bin/python scripts/build_css.py --check
./scripts/lint_css.sh                        # stylelint
```

Порядок сборки: tokens → base → components → landing → cabinet → status → data.
Новые общие правила — в `components.css`, страничные — в `pages/*`.

## Правила

1. HTML не генерировать в Python — только Jinja-шаблоны.
2. Повторяющиеся элементы — через макросы, не копировать разметку.
3. Инлайновые `style="..."` запрещены; исключение — цвет сегментов легенды
   в `admin/data.html` (по одному `style` на источник).
4. JS-хуки — через `data-*` и id; классы оформления не использовать как селекторы логики.
5. Новые страницы — в `public/`, `cabinet/` или `admin/`, с layout и контекстом.
6. Тексты — русские, идентификаторы/поля — английские.

## Как добавить страницу

1. Создать шаблон в нужной папке, унаследовать layout.
2. Добавить view, вернуть `cabinet(owner, active, title, template, **context)`
   для кабинета или `render_template` для публичной страницы.
3. Добавить маршрут в тест `tests/test_templates.py` (StrictUndefined).
4. Если нужен новый компонент — макрос в `components/` + тест в `tests/test_components.py`.
5. CSS — в `components.css` или `pages/*`, затем `build_css.py` и `lint_css.sh`.

## Проверки

```bash
.venv/bin/python -m unittest discover -s tests
.venv/bin/python scripts/build_css.py --check
./scripts/lint_css.sh
```

- `tests/test_templates.py` — все страницы рендерятся с `StrictUndefined`,
  нет инлайновых стилей.
- `tests/test_components.py` — макросы, слоты, экранирование.
- `tests/test_css_build.py` — `theme.css` соответствует исходникам.
- `tests/test_markdown.py` — заголовки, TOC и code fences.
- `tests/test_components.py` — макросы, атрибуты, экранирование.
