"""Markdown → HTML: заголовки с id и TOC для страницы документации."""

from __future__ import annotations

import unittest

from webapp.markdown import md_render, md_to_html, md_toc


class MarkdownTest(unittest.TestCase):
    def test_toc_and_heading_ids(self):
        text = "# Документ\n\n## Первый раздел\n\n### Подраздел\n\n## Второй раздел\n"
        toc = md_toc(text)
        self.assertEqual([item["id"] for item in toc], ["section-1", "section-2", "section-3"])
        self.assertEqual([item["title"] for item in toc],
                         ["Первый раздел", "Подраздел", "Второй раздел"])
        html = md_to_html(text)
        self.assertIn('<h2 id="section-1">Первый раздел</h2>', html)
        self.assertIn('<h3 id="section-2">Подраздел</h3>', html)
        self.assertIn('<h2 id="section-3">Второй раздел</h2>', html)

    def test_toc_skips_code_fences(self):
        text = "## Первый\n\n```\n## не заголовок\n```\n\n## Второй\n"
        toc = md_toc(text)
        self.assertEqual([item["title"] for item in toc], ["Первый", "Второй"])
        html = md_to_html(text)
        self.assertIn('<h2 id="section-1">Первый</h2>', html)
        self.assertIn('<h2 id="section-2">Второй</h2>', html)
        self.assertIn("## не заголовок", html)

    def test_md_render_returns_html_and_toc_in_one_pass(self):
        text = "## Первый\n\nТекст.\n\n## Второй\n"
        html, toc = md_render(text)
        self.assertEqual([item["title"] for item in toc], ["Первый", "Второй"])
        self.assertIn('<h2 id="section-1">Первый</h2>', html)
        self.assertEqual(html, md_to_html(text))

    def test_inline_markup_in_heading(self):
        html = md_to_html("## `code` и **жирный**\n")
        self.assertIn('id="section-1"', html)
        self.assertIn("<code>code</code>", html)
        self.assertIn("<strong>жирный</strong>", html)


if __name__ == "__main__":
    unittest.main()
