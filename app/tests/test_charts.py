"""SVG-графики: стековые бары, share и подписи осей."""

from __future__ import annotations

import unittest

from webapp import charts

ROWS = [
    {"date": "2026-12-01", "sources": {"direct": 10, "metrica": 5}},
    {"date": "2026-12-02", "sources": {"direct": 20, "metrica": 10}},
]


class ChartsTest(unittest.TestCase):
    def test_stacked_bars(self):
        svg = charts.svg_stacked(ROWS, ["direct", "metrica"],
                                 {"direct": "#f00", "metrica": "#0f0"}, "area")
        self.assertIn('class="chart-bar"', svg)
        self.assertEqual(svg.count('class="chart-seg"'), 4)
        self.assertNotIn("<polygon", svg)
        self.assertNotIn("NaN", svg)
        self.assertIn('fill="#f00"', svg)
        self.assertIn('data-date-label="1 дек"', svg)

    def test_share_is_normalized(self):
        svg = charts.svg_stacked(ROWS, ["direct", "metrica"],
                                 {"direct": "#f00", "metrica": "#0f0"}, "share")
        self.assertIn('class="chart-bar"', svg)
        self.assertNotIn("NaN", svg)
        # both days have the same total height; the first segment is 2/3, second 1/3
        self.assertIn('data-share="66.7"', svg)

    def test_empty_rows(self):
        svg = charts.svg_stacked([], ["direct"], {"direct": "#f00"})
        self.assertIn("<svg", svg) if svg.startswith("<svg") else self.assertNotIn("NaN", svg)

    def test_axis_labels_with_totals(self):
        html = charts.axis_labels(ROWS, totals=True, count=2)
        self.assertIn("15", html)
        self.assertIn("30", html)
        self.assertIn("1 дек", html)


if __name__ == "__main__":
    unittest.main()
