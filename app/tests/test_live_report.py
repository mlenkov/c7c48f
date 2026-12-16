"""Недельный отчёт: live-Метрика + fixture-Директ и статус источников."""

from __future__ import annotations

import os
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from mcp.errors import ToolError
from reports import health, live_report

INTEGRATIONS = {"integrations": [
    {"integration_id": "direct", "title": "Direct", "connections": []},
    {"integration_id": "metrica", "title": "Metrica", "connections": []},
    {"integration_id": "wordstat", "title": "Wordstat", "connections": []},
    {"integration_id": "callibri", "title": "Callibri", "connections": []},
]}


class LiveReportTest(unittest.TestCase):
    def test_weekly_marks_direct_blocked_not_fixture(self):
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live"}):
            with patch.object(live_report, "_direct_connection", return_value=None), \
                 patch.object(live_report, "_metrica_connection", return_value=None), \
                 patch.object(live_report, "_callibri_connection", return_value=None):
                report = live_report.weekly("analytics.mais")
        self.assertEqual(report["direct"]["kind"], "blocked")
        self.assertIn("Direct", report["direct"]["reason"])

    def test_weekly_marks_unconfigured_sources_blocked(self):
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live"}):
            with patch.object(live_report, "_direct_connection", return_value=None), \
                 patch.object(live_report, "_metrica_connection", return_value=None), \
                 patch.object(live_report, "_callibri_connection", return_value=None):
                report = live_report.weekly("analytics.mais")
        self.assertEqual(report["metrica"]["kind"], "blocked")
        self.assertEqual(report["callibri"]["kind"], "blocked")

    def test_weekly_composes_live_and_fixture(self):
        responses = [
            {"result": {"rows": [{"Visits": 4, "Goals": 2}]}, "evidence": {"source": "live"}},
            {"result": {"report_id": "r1"}},
            {"result": {"rows": [{"Cost": 35000, "Clicks": 266}]}},
        ]
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "fixture",
                                     "MAIS_MCP_LIVE_SOURCES": "metrica"}), \
             patch.object(live_report, "_metrica_connection", return_value={"connection_id": "m1"}), \
             patch.object(live_report, "_direct_connection", return_value={"connection_id": "d1"}), \
             patch.object(live_report, "_callibri_connection", return_value=None), \
             patch.object(live_report, "_read", side_effect=responses):
            report = live_report.weekly("analytics.mais")
        self.assertEqual(report["metrica"]["kind"], "live")
        self.assertEqual(report["metrica"]["visits"], 4)
        self.assertEqual(report["metrica"]["leads"], 2)
        self.assertEqual(report["direct"]["kind"], "fixture")
        self.assertEqual(report["direct"]["cost"], 35000)

    def test_weekly_fixture_is_explicit_not_live(self):
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "fixture",
                                     "MAIS_MCP_LIVE_SOURCES": ""}), \
             patch.object(live_report, "_metrica_connection", return_value=None), \
             patch.object(live_report, "_direct_connection", return_value=None), \
             patch.object(live_report, "_callibri_connection", return_value=None):
            report = live_report.weekly("analytics.mais")
        for code in ("metrica", "direct", "callibri"):
            self.assertEqual(report[code]["kind"], "fixture")
            self.assertIn("не от провайдера", report[code]["reason"])

    def test_weekly_provider_error_is_error_not_fixture(self):
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live"}), \
             patch.object(live_report, "_metrica_connection", return_value={"connection_id": "m1"}), \
             patch.object(live_report, "_direct_connection", return_value=None), \
             patch.object(live_report, "_callibri_connection", return_value=None), \
             patch.object(live_report, "_read",
                          side_effect=ToolError("provider_error", "boom",
                                                details={"retryable": True})):
            report = live_report.weekly("analytics.mais")
        self.assertEqual(report["metrica"]["kind"], "error")
        self.assertEqual(report["metrica"]["code"], "provider_error")
        self.assertTrue(report["metrica"]["retryable"])

    def test_weekly_direct_external_blocker_is_blocked(self):
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live"}), \
             patch.object(live_report, "_metrica_connection", return_value=None), \
             patch.object(live_report, "_direct_connection", return_value={"connection_id": "d1"}), \
             patch.object(live_report, "_callibri_connection", return_value=None), \
             patch.object(live_report, "_read",
                          side_effect=ToolError("provider_unavailable",
                                                "Direct API error 58: Незавершенная регистрация")):
            report = live_report.weekly("analytics.mais")
        self.assertEqual(report["direct"]["kind"], "blocked")
        self.assertIn("Direct", report["direct"]["reason"])

    # ------------------------------------------------- пустые данные и суммы

    def test_total_handles_empty_rows_and_non_numeric_values(self):
        self.assertEqual(live_report._total([], "Cost"), 0)
        self.assertEqual(live_report._total([{"Cost": "100.5"}, {"Cost": 200}], "Cost"), 300.5)
        # Строки без нужного ключа суммировать нельзя.
        self.assertIsNone(live_report._total([{"Clicks": 3}], "Cost"))
        # Нечисловое или отсутствующее значение — сумма неизвестна, а не 0.
        self.assertIsNone(live_report._total([{"Cost": "n/a"}], "Cost"))
        self.assertIsNone(live_report._total([{"Visits": 5, "Goals": None}], "Goals"))
        self.assertIsNone(live_report._total([{"Cost": "3"}, {"Cost": ""}], "Cost"))

    def test_empty_rows_do_not_crash_report(self):
        # Раньше sum([]) давал int, у которого нет is_integer() в Python 3.11:
        # /reports отвечал 500 на пустой отчёт.
        responses = [
            {"result": {"rows": []}, "evidence": {"source": "live"}},
            {"result": {"report_id": "r1"}},
            {"result": {"rows": []}},
        ]

        def read(owner, action_id, connection_id, arguments):
            return responses.pop(0)

        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live"}), \
             patch.object(live_report, "_metrica_connection",
                          return_value={"connection_id": "m1", "account_ref": "123"}), \
             patch.object(live_report, "_direct_connection", return_value={"connection_id": "d1"}), \
             patch.object(live_report, "_callibri_connection", return_value=None), \
             patch.object(live_report, "_read", side_effect=read):
            report = live_report.weekly("analytics.mais")
        self.assertEqual(report["metrica"]["kind"], "live")
        self.assertEqual(report["metrica"]["visits"], 0)
        self.assertEqual(report["metrica"]["leads"], 0)
        self.assertEqual(report["direct"]["kind"], "live")
        self.assertEqual(report["direct"]["cost"], 0)
        self.assertEqual(report["direct"]["clicks"], 0)
        self.assertTrue(any("пуст" in x for x in report["direct"]["limitations"]))
        self.assertEqual(report["series"], [])

    def test_missing_metric_is_unknown_not_zero(self):
        responses = [
            # Один день без метрики цели: сумма лидов неизвестна.
            {"result": {"rows": [{"Date": "2026-11-23", "Visits": 4, "Goals": 2},
                                 {"Date": "2026-11-24", "Visits": 3, "Goals": None}]}},
        ]
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live"}), \
             patch.object(live_report, "_metrica_connection",
                          return_value={"connection_id": "m1", "account_ref": "123"}), \
             patch.object(live_report, "_direct_connection", return_value=None), \
             patch.object(live_report, "_callibri_connection", return_value=None), \
             patch.object(live_report, "_read", side_effect=responses):
            report = live_report.weekly("analytics.mais")
        self.assertEqual(report["metrica"]["visits"], 7)
        self.assertIsNone(report["metrica"]["leads"])
        self.assertTrue(any("Goals" in x for x in report["metrica"]["limitations"]))
        # День с неизвестным значением не попадает в ряд как ноль.
        self.assertEqual(
            [row["sources"]["metrica"] for row in report["series"]], [2]
        )

    # ------------------------------------------------------- отчёт Direct: pending

    def _direct_responses(self, submit: dict, got: dict) -> list[dict]:
        return [{"result": submit}, {"result": got}]

    def _weekly_direct(self, responses):
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live"}), \
             patch.object(live_report, "_metrica_connection", return_value=None), \
             patch.object(live_report, "_direct_connection", return_value={"connection_id": "d1"}), \
             patch.object(live_report, "_callibri_connection", return_value=None), \
             patch.object(live_report, "_read", side_effect=responses) as read:
            report = live_report.weekly("analytics.mais")
        return report, read

    def test_direct_report_running_is_pending_not_data(self):
        # Раньше status=running считался данными: расход 0 ₽ показывался как факт.
        report, _read = self._weekly_direct(self._direct_responses(
            {"report_id": "r1", "status": "running", "retry_after": 10},
            {"report_id": "r1", "status": "running", "retry_after": 15},
        ))
        direct = report["direct"]
        self.assertEqual(direct["kind"], "pending")
        self.assertEqual(direct["retry_after"], 15)
        self.assertEqual(direct["report_id"], "r1")
        self.assertNotIn("cost", direct)
        self.assertNotIn("rows", direct)
        self.assertTrue(report["pending"])
        self.assertIsNone(report["error"])
        self.assertTrue(direct["limitations"])

    def test_direct_report_queued_is_pending_without_retry_after(self):
        report, _read = self._weekly_direct(self._direct_responses(
            {"report_id": "r1", "status": "running"},
            {"report_id": "r1", "status": "queued", "retry_after": None},
        ))
        self.assertEqual(report["direct"]["kind"], "pending")
        self.assertIsNone(report["direct"]["retry_after"])
        self.assertIn("повторите", report["direct"]["reason"])

    def test_direct_report_ready_is_live(self):
        report, _read = self._weekly_direct(self._direct_responses(
            {"report_id": "r1", "status": "running", "retry_after": 10},
            {"report_id": "r1", "status": "ready",
             "rows": [{"Date": "2026-11-23", "Clicks": "2", "Cost": "100.5"}]},
        ))
        self.assertEqual(report["direct"]["kind"], "live")
        self.assertEqual(report["direct"]["cost"], 100.5)
        self.assertEqual(report["direct"]["clicks"], 2)
        self.assertFalse(report["pending"])

    def test_direct_report_without_status_keeps_legacy_rows_shape(self):
        # Fixture и старые ответы не несут status: строки есть — это данные.
        report, _read = self._weekly_direct(self._direct_responses(
            {"report_id": "r1"},
            {"rows": [{"Date": "2026-11-23", "Clicks": 2, "Cost": 35000}]},
        ))
        self.assertEqual(report["direct"]["kind"], "live")
        self.assertEqual(report["direct"]["cost"], 35000)

    def test_direct_report_unknown_status_is_error(self):
        report, _read = self._weekly_direct(self._direct_responses(
            {"report_id": "r1", "status": "running"},
            {"report_id": "r1", "status": "failed"},
        ))
        self.assertEqual(report["direct"]["kind"], "error")
        self.assertEqual(report["direct"]["code"], "provider_error")
        self.assertIn("failed", report["direct"]["reason"])

    def test_direct_report_result_without_rows_or_status_is_error(self):
        report, _read = self._weekly_direct(self._direct_responses(
            {"report_id": "r1"}, {"report_id": "r1"},
        ))
        self.assertEqual(report["direct"]["kind"], "error")

    def test_pending_report_is_not_cached_as_live(self):
        pending = {
            "period": {"from": "2026-11-23", "to": "2026-11-29"},
            "generated_at": "2026-12-06T10:00:00Z",
            "metrica": {"kind": "blocked", "label": "Яндекс Метрика",
                        "reason": "нет credential", "limitations": []},
            "direct": {"kind": "pending", "label": "Яндекс Директ", "retry_after": 15,
                       "reason": "готовится", "limitations": []},
            "callibri": {"kind": "blocked", "label": "Callibri",
                         "reason": "нет credential", "limitations": []},
            "pending": True, "series": [], "limitations": [],
        }
        live = {**pending, "direct": {"kind": "live", "label": "Яндекс Директ",
                                      "cost": 1, "clicks": 1, "rows": [], "limitations": []},
                "pending": False}
        with patch.dict(os.environ, {"MAIS_MCP_REPORT_CACHE_TTL": "60"}), \
             patch.object(live_report, "weekly", side_effect=[pending, live, live]) as weekly:
            live_report.clear_cache()
            try:
                self.assertEqual(live_report.weekly_cached("analytics.mais")["direct"]["kind"], "pending")
                # Pending не закэширован: следующий запрос снова спрашивает провайдера.
                self.assertEqual(live_report.weekly_cached("analytics.mais")["direct"]["kind"], "live")
                self.assertEqual(weekly.call_count, 2)
                # Live-результат кэшируется как обычно.
                self.assertEqual(live_report.weekly_cached("analytics.mais")["direct"]["kind"], "live")
                self.assertEqual(weekly.call_count, 2)
            finally:
                live_report.clear_cache()

    # ------------------------------------------------------------------ период

    def test_last_completed_week_is_previous_monday_to_sunday(self):
        utc = timezone.utc
        cases = {
            datetime(2026, 12, 5, 12, tzinfo=utc): ("2026-11-23", "2026-11-29"),  # суббота
            datetime(2026, 12, 6, 23, 59, tzinfo=utc): ("2026-11-23", "2026-11-29"),  # воскресенье
            datetime(2026, 12, 7, 0, 0, tzinfo=utc): ("2026-11-30", "2026-12-06"),  # понедельник
            datetime(2026, 12, 9, 12, tzinfo=utc): ("2026-11-30", "2026-12-06"),  # среда
        }
        for now, (start, end) in cases.items():
            with self.subTest(now=now):
                self.assertEqual(live_report.last_completed_week(now),
                                 {"from": start, "to": end})

    def test_weekly_uses_last_completed_week_by_default(self):
        seen = {}

        def read(owner, action_id, connection_id, arguments):
            seen[action_id] = arguments
            if action_id == "metrica.reports.get":
                return {"result": {"rows": []}}
            if action_id == "direct.reports.submit":
                return {"result": {"report_id": "r1"}}
            return {"result": {"rows": []}}

        fixed = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live"}), \
             patch.object(live_report, "_metrica_connection",
                          return_value={"connection_id": "m1", "account_ref": "123"}), \
             patch.object(live_report, "_direct_connection", return_value={"connection_id": "d1"}), \
             patch.object(live_report, "_callibri_connection", return_value=None), \
             patch.object(live_report, "_read", side_effect=read), \
             patch.object(live_report, "last_completed_week",
                          return_value=live_report.last_completed_week(fixed)) as derived:
            report = live_report.weekly("analytics.mais")
        # Без явного period неделя выводится от текущего момента.
        derived.assert_called_once_with()
        self.assertEqual(report["period"], {"from": "2026-11-30", "to": "2026-12-06"})
        self.assertEqual(report["period_label"], live_report.PERIOD_LABEL)
        self.assertEqual(seen["metrica.reports.get"]["date_from"], "2026-11-30")
        self.assertEqual(seen["metrica.reports.get"]["date_to"], "2026-12-06")
        self.assertEqual(seen["direct.reports.submit"]["SelectionCriteria"],
                         {"DateFrom": "2026-11-30", "DateTo": "2026-12-06"})

    def test_weekly_accepts_explicit_period(self):
        seen = {}

        def read(owner, action_id, connection_id, arguments):
            seen[action_id] = arguments
            if action_id == "direct.reports.submit":
                return {"result": {"report_id": "r1"}}
            return {"result": {"rows": []}}

        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live"}), \
             patch.object(live_report, "_metrica_connection",
                          return_value={"connection_id": "m1", "account_ref": "123"}), \
             patch.object(live_report, "_direct_connection", return_value={"connection_id": "d1"}), \
             patch.object(live_report, "_callibri_connection",
                          return_value={"connection_id": "c1"}), \
             patch.object(live_report, "_read", side_effect=read):
            report = live_report.weekly("analytics.mais",
                                        period={"from": "2026-10-05", "to": "2026-10-11"})
        self.assertEqual(report["period"], {"from": "2026-10-05", "to": "2026-10-11"})
        for action_id in ("metrica.reports.get", "direct.reports.submit",
                          "callibri.calls.list", "callibri.leads.list"):
            with self.subTest(action_id=action_id):
                self.assertIn("2026-10-05", str(seen[action_id]))
                self.assertIn("2026-10-11", str(seen[action_id]))

    def test_cache_is_keyed_by_period(self):
        reports = []

        def fake_weekly(owner, period=None):
            reports.append(period)
            return {"period": period or live_report.last_completed_week(),
                    "generated_at": "x", "metrica": {}, "direct": {}, "callibri": {},
                    "series": [], "limitations": []}

        first = {"from": "2026-10-05", "to": "2026-10-11"}
        second = {"from": "2026-10-12", "to": "2026-10-18"}
        with patch.dict(os.environ, {"MAIS_MCP_REPORT_CACHE_TTL": "60"}), \
             patch.object(live_report, "weekly", side_effect=fake_weekly):
            live_report.clear_cache()
            try:
                live_report.weekly_cached("analytics.mais", period=first)
                live_report.weekly_cached("analytics.mais", period=second)
                live_report.weekly_cached("analytics.mais", period=first)
                live_report.weekly_cached("analytics.mais", period=second)
            finally:
                live_report.clear_cache()
        self.assertEqual(len(reports), 2)

    # ------------------------------------------------------------- лиды Callibri

    def test_callibri_leads_come_from_leads_list_not_filtered_calls(self):
        # После фильтра Task 8 calls.list содержит только звонки: лиды-заявки
        # оттуда пропадали, и KPI лидов занижался.
        actions = []

        def read(owner, action_id, connection_id, arguments):
            actions.append(action_id)
            if action_id == "callibri.calls.list":
                return {"result": {"items": [
                    {"id": 1, "date": "2026-11-23", "kind": "calls", "is_lid": True},
                    {"id": 2, "date": "2026-11-24", "kind": "calls", "is_lid": False},
                ], "total": 2}, "evidence": {"source": "live://callibri-api"},
                    "content_trust": "untrusted"}
            self.assertEqual(action_id, "callibri.leads.list")
            return {"result": {"items": [
                {"id": 1, "date": "2026-11-23", "kind": "calls", "is_lid": True},
                {"id": 5, "date": "2026-11-24", "kind": "feedbacks", "is_lid": True},
            ], "total": 3}, "evidence": {"source": "live://callibri-api"},
                "content_trust": "untrusted"}

        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live"}), \
             patch.object(live_report, "_metrica_connection", return_value=None), \
             patch.object(live_report, "_direct_connection", return_value=None), \
             patch.object(live_report, "_callibri_connection",
                          return_value={"connection_id": "c1"}), \
             patch.object(live_report, "_read", side_effect=read):
            report = live_report.weekly("analytics.mais")
        self.assertEqual(actions, ["callibri.calls.list", "callibri.leads.list"])
        callibri = report["callibri"]
        self.assertEqual(callibri["kind"], "live")
        self.assertEqual(callibri["total"], 2)
        # Итог лидов — от callibri.leads.list (total провайдера), не от calls.list.
        self.assertEqual(callibri["leads"], 3)
        self.assertEqual(len(callibri["lead_items"]), 2)
        by_day = {row["date"]: row["sources"]["callibri"] for row in report["series"]}
        self.assertEqual(by_day, {"2026-11-23": 1, "2026-11-24": 1})

    def test_callibri_leads_failure_is_error_for_source(self):
        def read(owner, action_id, connection_id, arguments):
            if action_id == "callibri.calls.list":
                return {"result": {"items": [], "total": 0}}
            raise ToolError("provider_unavailable", "Callibri network error")

        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live"}), \
             patch.object(live_report, "_metrica_connection", return_value=None), \
             patch.object(live_report, "_direct_connection", return_value=None), \
             patch.object(live_report, "_callibri_connection",
                          return_value={"connection_id": "c1"}), \
             patch.object(live_report, "_read", side_effect=read):
            report = live_report.weekly("analytics.mais")
        self.assertEqual(report["callibri"]["kind"], "error")

    def test_callibri_partial_leads_are_reported(self):
        def read(owner, action_id, connection_id, arguments):
            if action_id == "callibri.calls.list":
                return {"result": {"items": [], "total": 0, "partial": False}}
            return {"result": {"items": [{"date": "2026-11-23", "is_lid": True}],
                               "total": 9, "partial": True}}

        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live"}), \
             patch.object(live_report, "_metrica_connection", return_value=None), \
             patch.object(live_report, "_direct_connection", return_value=None), \
             patch.object(live_report, "_callibri_connection",
                          return_value={"connection_id": "c1"}), \
             patch.object(live_report, "_read", side_effect=read):
            report = live_report.weekly("analytics.mais")
        self.assertEqual(report["callibri"]["leads"], 9)
        self.assertTrue(any("не полностью" in x for x in report["callibri"]["limitations"]))

    # --------------------------------------------------------------- блокеры

    def test_validation_error_is_not_mistaken_for_blocked_access(self):
        # «is required» в ошибке валидации — не блокер доступа.
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live"}), \
             patch.object(live_report, "_metrica_connection",
                          return_value={"connection_id": "m1", "account_ref": "123"}), \
             patch.object(live_report, "_direct_connection", return_value=None), \
             patch.object(live_report, "_callibri_connection", return_value=None), \
             patch.object(live_report, "_read",
                          side_effect=ToolError("invalid_input",
                                                "counter_id is required for metrica.reports.get")):
            report = live_report.weekly("analytics.mais")
        self.assertEqual(report["metrica"]["kind"], "error")
        self.assertEqual(report["metrica"]["code"], "invalid_input")
        self.assertFalse(report["metrica"]["retryable"])

    def test_provider_validation_message_is_not_blocked_access(self):
        # Сообщение провайдера «... is required» — ошибка запроса, не отсутствие доступа.
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live"}), \
             patch.object(live_report, "_metrica_connection",
                          return_value={"connection_id": "m1", "account_ref": "123"}), \
             patch.object(live_report, "_direct_connection", return_value=None), \
             patch.object(live_report, "_callibri_connection", return_value=None), \
             patch.object(live_report, "_read",
                          side_effect=ToolError("provider_error",
                                                "FieldNames is required")):
            report = live_report.weekly("analytics.mais")
        self.assertEqual(report["metrica"]["kind"], "error")
        self.assertEqual(report["metrica"]["code"], "provider_error")

    def test_missing_provider_credentials_are_still_blocked(self):
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live"}), \
             patch.object(live_report, "_metrica_connection",
                          return_value={"connection_id": "m1", "account_ref": "123"}), \
             patch.object(live_report, "_direct_connection", return_value=None), \
             patch.object(live_report, "_callibri_connection", return_value=None), \
             patch.object(live_report, "_read",
                          side_effect=ToolError("provider_unavailable",
                                                "Provider token 'x' is not configured")):
            report = live_report.weekly("analytics.mais")
        self.assertEqual(report["metrica"]["kind"], "blocked")

    def test_health_marks_live_sources(self):
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

        def connections(owner, code):
            return [{"token_ref": "secret-ref"}] if code == "metrica" else []

        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "fixture",
                                     "MAIS_MCP_LIVE_SOURCES": "metrica"}), \
             patch.object(health, "handler_integrations", return_value=INTEGRATIONS), \
             patch.object(health.STORE, "connections_for", side_effect=connections), \
             patch.object(health, "_last", return_value=(now, None)):
            rows = {r["code"]: r for r in health.sources("analytics.mais")}
        self.assertEqual(rows["metrica"]["kind"], "live")
        self.assertEqual(rows["direct"]["kind"], "fixture")

    def test_health_blocks_live_without_credential(self):
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live",
                                     "MAIS_MCP_LIVE_SOURCES": ""}), \
             patch.object(health, "handler_integrations", return_value=INTEGRATIONS), \
             patch.object(health.STORE, "connections_for", return_value=[]), \
             patch.object(health, "_last", return_value=(None, None)):
            rows = {r["code"]: r for r in health.sources("analytics.mais")}
        for code in ("direct", "metrica", "callibri"):
            self.assertEqual(rows[code]["kind"], "blocked")


if __name__ == "__main__":
    unittest.main()
