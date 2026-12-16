"""Jinja-компоненты: разметка, слоты, экранирование."""

from __future__ import annotations

import unittest

from jinja2 import Environment, FileSystemLoader, StrictUndefined


class ComponentsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = Environment(
            loader=FileSystemLoader("webapp/templates"),
            autoescape=True,
            undefined=StrictUndefined,
        )
        cls.env.globals["url_for"] = (
            lambda endpoint, **kw: "/static/" + kw["filename"]
            if endpoint == "static" else "/")
        cls.env.globals["csrf_token"] = lambda: "csrf-test"

    def render(self, source: str) -> str:
        return self.env.from_string(source).render()

    def test_page_header_with_actions(self):
        html = self.render(
            '{% from "components/ui.html" import page_header with context %}'
            '{% call page_header("Интеграции", "Лид", "Источники") %}'
            '<div class="page-actions">x</div>{% endcall %}')
        self.assertIn('class="page-header mais-main-header mais-page-header"', html)
        self.assertIn('class="eyebrow mais-eyebrow">Источники</p>', html)
        self.assertIn('<h1 class="mais-page-title">Интеграции</h1>', html)
        self.assertIn('class="page-lead mais-page-subtitle">Лид</p>', html)
        self.assertIn('class="mais-page-actions">', html)
        self.assertIn('<div class="page-actions">x</div>', html)

    def test_page_header_without_actions(self):
        html = self.render(
            '{% from "components/ui.html" import page_header with context %}'
            '{{ page_header("Проекты") }}')
        self.assertIn('<h1 class="mais-page-title">Проекты</h1>', html)
        self.assertNotIn('mais-page-actions', html)
        self.assertNotIn("eyebrow mais-eyebrow", html)

    def test_badge_escapes_text(self):
        html = self.render(
            '{% from "components/ui.html" import badge with context %}'
            '{{ badge("<b>x</b>", "warning") }}')
        self.assertIn('class="badge badge-warning mais-badge"', html)
        self.assertIn('data-tone="warning"', html)
        self.assertIn('data-status="warning"', html)
        self.assertIn('&lt;b&gt;x&lt;/b&gt;</span>', html)

    def test_empty_state_with_icon_and_action(self):
        html = self.render(
            '{% from "components/ui.html" import empty_state with context %}'
            '{% call empty_state("Пусто", "Описание", "icon-plug.svg") %}'
            '<button class="btn">Добавить</button>{% endcall %}')
        self.assertIn('class="empty-state mais-empty"', html)
        self.assertIn('<img src="/static/icon-plug.svg" alt="">', html)
        self.assertIn("<h2>Пусто</h2>", html)
        self.assertIn("<p>Описание</p>", html)
        self.assertIn('<button class="btn">Добавить</button>', html)

    def test_modal_with_size(self):
        html = self.render(
            '{% from "components/modals.html" import modal with context %}'
            '{% call modal("m", "Заголовок", "Лид", "lg") %}<p>body</p>{% endcall %}')
        self.assertIn('class="modal mais-modal" id="m" hidden', html)
        self.assertIn('class="modal-card modal-lg"', html)
        self.assertIn("<h2>Заголовок</h2>", html)
        self.assertIn('<p class="modal-lead">Лид</p>', html)
        self.assertIn("<p>body</p>", html)

    def test_field_attributes(self):
        html = self.render(
            '{% from "components/forms.html" import field with context %}'
            '{{ field("Email", "email", "email", required=true, hint="Подсказка", '
            'autocomplete="off", inputmode="email") }}')
        self.assertIn('class="form-label mais-label">Email</label>', html)
        self.assertIn('name="email" type="email"', html)
        self.assertIn(" required", html)
        self.assertIn('autocomplete="off"', html)
        self.assertIn('inputmode="email"', html)
        self.assertIn('class="form-hint mais-help">Подсказка</p>', html)

    def test_field_numeric_attributes(self):
        html = self.render(
            '{% from "components/forms.html" import field with context %}'
            '{{ field("Дней", "days", "number", id="days", min="1", max="3650", '
            'step="1", pattern="[0-9]+", disabled=true) }}')
        self.assertIn('name="days" type="number"', html)
        self.assertIn('id="days"', html)
        self.assertIn('for="days"', html)
        self.assertIn('min="1"', html)
        self.assertIn('max="3650"', html)
        self.assertIn('step="1"', html)
        self.assertIn('pattern="[0-9]+"', html)
        self.assertIn(" disabled", html)

    def test_field_autofocus(self):
        html = self.render(
            '{% from "components/forms.html" import field with context %}'
            '{{ field("Токен", "token", "password", required=true, autofocus=true) }}')
        self.assertIn(" autofocus", html)

    def test_button_disabled(self):
        html = self.render(
            '{% from "components/ui.html" import button with context %}'
            '{{ button("Сохранить", disabled=true) }}')
        self.assertIn('class="btn mais-btn"', html)
        self.assertIn('type="button" disabled>Сохранить</button>', html)

    def test_button_link_and_variant(self):
        html = self.render(
            '{% from "components/ui.html" import button with context %}'
            '{{ button("Документация", "ghost", href="/docs", id="docs-btn") }}')
        self.assertIn('class="btn btn-ghost mais-btn"', html)
        self.assertIn('href="/docs" id="docs-btn">Документация</a>', html)

    def test_checkbox(self):
        html = self.render(
            '{% from "components/forms.html" import checkbox with context %}'
            '{{ checkbox("Согласен", "agree", true, id="agree") }}')
        self.assertIn('<input type="checkbox" name="agree" id="agree" checked>', html)
        self.assertIn("Согласен", html)

    def test_field_value_is_escaped(self):
        html = self.render(
            '{% from "components/forms.html" import field with context %}'
            '{{ field("Имя", "name", value=\'"><script>alert(1)</script>\') }}')
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("<script>", html)

    def test_icon_uses_atlas(self):
        html = self.render(
            '{% from "components/ui.html" import icon with context %}'
            '{{ icon("service-direct", 40, "service-icon") }}')
        self.assertIn('class="icon service-icon"', html)
        self.assertIn('width="40"', html)
        self.assertIn('href="/static/icons/atlas.svg#service-direct"', html)

    def test_card_sizes_and_caller(self):
        html = self.render(
            '{% from "components/ui.html" import card with context %}'
            '{% call card("<Заголовок>", "Текст", "featured", "META") %}'
            '<div class="card-footer">x</div>{% endcall %}')
        self.assertIn('class="card mais-card"', html)
        self.assertIn('data-size="featured"', html)
        self.assertIn('&lt;Заголовок&gt;', html)
        self.assertNotIn('<Заголовок>', html)
        self.assertIn('class="card-meta mais-muted">META</p>', html)
        self.assertIn('<div class="card-footer">x</div>', html)

    def test_badge_tone_attribute(self):
        html = self.render(
            '{% from "components/ui.html" import badge with context %}'
            '{{ badge("ok", "success") }}')
        self.assertIn('class="badge badge-success mais-badge"', html)
        self.assertIn('data-tone="success"', html)
        self.assertIn('data-status="success"', html)

    def test_textarea_and_csrf(self):
        html = self.render(
            '{% from "components/forms.html" import textarea, csrf with context %}'
            '{{ textarea("Контекст", "context_md", rows=8, required=true, value="x") }}'
            '{{ csrf() }}')
        self.assertIn('class="form-textarea mais-textarea"', html)
        self.assertIn('name="context_md" rows="8" required>x</textarea>', html)
        self.assertIn('name="csrf_token" value="csrf-test"', html)


if __name__ == "__main__":
    unittest.main()
