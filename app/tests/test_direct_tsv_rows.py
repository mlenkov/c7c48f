"""TSV-отчёты Direct: строка-заголовок отчёта не должна становиться шапкой.

Direct Reports v5 в формате TSV начинает выдачу со строки с названием
отчёта (без табуляции), затем идёт шапка колонок, затем данные. Если принять
первую строку за шапку, `dict(zip(headers, values))` оставляет только первую
колонку — Impressions/Clicks/Cost теряются, и отчёт не сверяется с Мастером
отчётов.
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from providers.yandex.direct import _tsv_rows
from providers.yandex.live import LiveBackend

TSV_WITH_TITLE = (
    '"mais-check (2026-12-01 - 2026-12-07)"\n'
    "Date\tImpressions\tClicks\tCost\n"
    "2026-12-01\t224\t47\t1620100000\n"
    "2026-12-02\t17\t0\t0\n"
)
TSV_HEADER_FIRST = "Date\tImpressions\n2026-12-05\t1\n"


class FakeResponse:
    def __init__(self, payload: str):
        self._payload = payload.encode("utf-8")

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TsvRowsTest(unittest.TestCase):
    def test_title_line_is_skipped_and_columns_survive(self):
        rows = _tsv_rows(TSV_WITH_TITLE)
        self.assertEqual(len(rows), 2)
        self.assertEqual(
            rows[0],
            {"Date": "2026-12-01", "Impressions": "224",
             "Clicks": "47", "Cost": "1620100000"},
        )
        self.assertEqual(rows[1]["Impressions"], "17")

    def test_header_first_tsv_still_parses(self):
        rows = _tsv_rows(TSV_HEADER_FIRST)
        self.assertEqual(rows, [{"Date": "2026-12-05", "Impressions": "1"}])

    def test_empty_report_has_no_rows(self):
        self.assertEqual(_tsv_rows(""), [])
        self.assertEqual(_tsv_rows("\n \n"), [])


class LiveReportsGetTest(unittest.TestCase):
    def test_live_adapter_keeps_all_columns(self):
        with patch("providers.yandex.live._token", return_value="dummy"), \
                patch("urllib.request.urlopen",
                      return_value=FakeResponse(TSV_WITH_TITLE)):
            out = LiveBackend().reports_get(
                {"date_from": "2026-12-01", "date_to": "2026-12-07"}
            )
        rows = out["rows"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["Impressions"], "224")
        self.assertEqual(rows[0]["Cost"], "1620100000")


if __name__ == "__main__":
    unittest.main()
