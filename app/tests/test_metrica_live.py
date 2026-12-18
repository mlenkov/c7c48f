"""Metrica live: реестр, счётчики, цели и отчёты без сети.

`urllib.request.urlopen` подменяется фейковым ответом. Токен проверяется только
на факт передачи в OAuth-заголовке и на отсутствие в публичном ответе.
"""

from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from providers.base import ConnectionContext
from providers.registry import backend_for, method_for
from providers.yandex.common import ProviderError
from providers.yandex.metrica import MetricaBackend

DUMMY = "dummy-metrica-token-not-a-secret"


class FakeResponse:
    def __init__(self, payload: str = "", *, status: int = 200, headers: dict | None = None):
        self._payload = payload.encode("utf-8")
        self.status = status
        self.headers = headers or {}

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _json(payload: dict, **kwargs) -> FakeResponse:
    return FakeResponse(json.dumps(payload), **kwargs)


def _query(request) -> dict:
    return parse_qs(urlparse(request.full_url).query)


class RegistryTest(unittest.TestCase):
    def test_action_method_contains_metrica_reads(self):
        for action_id in (
            "metrica.counters.list",
            "metrica.goals.list",
            "metrica.reports.get",
        ):
            with self.subTest(action_id=action_id):
                self.assertEqual(method_for(action_id), "read")

    def test_backend_for_metrica_is_typed(self):
        self.assertIsInstance(backend_for("metrica"), MetricaBackend)


class CountersGoalsTest(unittest.TestCase):
    def test_zero_counters_is_explicit(self):
        with patch("urllib.request.urlopen", return_value=_json({"counters": []})):
            out = MetricaBackend(token=DUMMY).counters_list({})
        self.assertEqual(out["items"], [])
        self.assertTrue(any("0 счётчиков" in x for x in out["evidence"]["limitations"]))
        self.assertEqual(out["evidence"]["source"], "live://yandex-api")
        self.assertEqual(out["evidence"]["authority"], "observed-response")

    def test_counters_uses_management_endpoint_and_oauth(self):
        with patch(
            "urllib.request.urlopen",
            return_value=_json({"counters": [{"id": 123, "name": "site"}]}),
        ) as call:
            out = MetricaBackend(token=DUMMY).counters_list({})
        request = call.call_args.args[0]
        parsed = urlparse(request.full_url)
        self.assertEqual(parsed.path, "/management/v1/counters")
        self.assertEqual(request.get_header("Authorization"), "OAuth " + DUMMY)
        self.assertEqual(call.call_args.kwargs["timeout"], 30)
        self.assertEqual(out["items"], [{"id": 123, "name": "site"}])
        self.assertNotIn(DUMMY, json.dumps(out, ensure_ascii=False))

    def test_goals_requires_counter_id(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("network call")):
            with self.assertRaises(ProviderError) as caught:
                MetricaBackend(token=DUMMY).goals_list({})
        self.assertEqual(caught.exception.code, "invalid_input")
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(caught.exception.request_state, "not_sent")
        self.assertEqual(caught.exception.stage, "validation")

    def test_goals_uses_counter_endpoint(self):
        with patch(
            "urllib.request.urlopen",
            return_value=_json({"goals": [{"id": 7, "name": "lead"}]}),
        ) as call:
            out = MetricaBackend(token=DUMMY).goals_list({"counter_id": 123})
        request = call.call_args.args[0]
        self.assertEqual(urlparse(request.full_url).path, "/management/v1/counter/123/goals")
        self.assertEqual(out["items"], [{"id": 7, "name": "lead"}])
        self.assertEqual(out["evidence"]["locator"], "metrica.goals")


class ReportsTest(unittest.TestCase):
    def test_goal_resolution_by_name_then_stat_query(self):
        payload = {
            "data": [
                {"dimensions": [{"name": "2026-12-01"}], "metrics": [10, 2]},
                {"dimensions": [{"name": "2026-12-02"}], "metrics": [8, 1]},
            ]
        }
        with patch.object(
            MetricaBackend,
            "goals_list",
            return_value={"items": [{"id": 7, "name": "lead"}]},
        ) as goals, patch(
            "urllib.request.urlopen", return_value=_json(payload)
        ) as call:
            out = MetricaBackend(token=DUMMY).reports_get(
                {
                    "counter_id": 1,
                    "date_from": "2026-12-01",
                    "date_to": "2026-12-02",
                    "goal_name": "lead",
                }
            )
        goals.assert_called_once_with({"counter_id": 1})
        self.assertEqual(out["goal_id"], 7)
        self.assertEqual(out["goal_name"], "lead")
        request = call.call_args.args[0]
        self.assertEqual(urlparse(request.full_url).path, "/stat/v1/data")
        self.assertEqual(request.get_header("Authorization"), "OAuth " + DUMMY)
        query = _query(request)
        self.assertEqual(query["ids"], ["1"])
        self.assertEqual(query["metrics"], ["ym:s:visits,ym:s:goal7reaches"])
        self.assertEqual(query["dimensions"], ["ym:s:date"])
        self.assertEqual(query["date1"], ["2026-12-01"])
        self.assertEqual(query["date2"], ["2026-12-02"])
        self.assertEqual(query["limit"], ["10000"])
        self.assertEqual(
            out["rows"],
            [
                {"Date": "2026-12-01", "Visits": 10, "Goals": 2, "GoalName": "lead"},
                {"Date": "2026-12-02", "Visits": 8, "Goals": 1, "GoalName": "lead"},
            ],
        )
        self.assertEqual(out["evidence"]["source"], "live://yandex-api")
        self.assertEqual(out["evidence"]["locator"], "metrica.reports")
        self.assertNotIn(DUMMY, json.dumps(out, ensure_ascii=False))

    def test_goal_id_skips_name_lookup(self):
        payload = {"data": [{"dimensions": [{"name": "2026-12-01"}], "metrics": [3, 1]}]}
        with patch.object(
            MetricaBackend, "goals_list", side_effect=AssertionError("lookup")
        ), patch("urllib.request.urlopen", return_value=_json(payload)) as call:
            out = MetricaBackend(token=DUMMY).reports_get(
                {
                    "counter_id": 1,
                    "date_from": "2026-12-01",
                    "date_to": "2026-12-01",
                    "goal_id": 7,
                    "goal_name": "lead",
                }
            )
        self.assertEqual(out["goal_id"], 7)
        self.assertEqual(_query(call.call_args.args[0])["metrics"], [
            "ym:s:visits,ym:s:goal7reaches"
        ])
        self.assertEqual(out["rows"][0]["GoalName"], "lead")

    def test_unknown_goal_is_invalid_input_not_zero(self):
        with patch.object(
            MetricaBackend,
            "goals_list",
            return_value={"items": [{"id": 9, "name": "other"}]},
        ), patch("urllib.request.urlopen", side_effect=AssertionError("network call")):
            with self.assertRaises(ProviderError) as caught:
                MetricaBackend(token=DUMMY).reports_get(
                    {
                        "counter_id": 1,
                        "date_from": "2026-12-01",
                        "date_to": "2026-12-02",
                        "goal_name": "lead",
                    }
                )
        self.assertEqual(caught.exception.code, "invalid_input")
        self.assertIn("lead", caught.exception.message)
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(caught.exception.request_state, "not_sent")
        self.assertEqual(caught.exception.stage, "validation")

    def test_reports_requires_counter_id(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("network call")):
            with self.assertRaises(ProviderError) as caught:
                MetricaBackend(token=DUMMY).reports_get(
                    {"date_from": "2026-12-01", "date_to": "2026-12-02"}
                )
        self.assertEqual(caught.exception.code, "invalid_input")

    def test_reports_validates_dates(self):
        cases = (
            ("not-a-date", "2026-12-02", "ISO"),
            ("2026-13-01", "2026-12-02", "ISO"),
            ("2026-12-03", "2026-12-02", "date_from"),
            ("2024-01-01", "2025-01-02", "365"),
        )
        for date_from, date_to, marker in cases:
            with self.subTest(date_from=date_from, date_to=date_to):
                with patch("urllib.request.urlopen", side_effect=AssertionError("network call")):
                    with self.assertRaises(ProviderError) as caught:
                        MetricaBackend(token=DUMMY).reports_get(
                            {
                                "counter_id": 1,
                                "date_from": date_from,
                                "date_to": date_to,
                                "goal_id": 7,
                            }
                        )
                self.assertEqual(caught.exception.code, "invalid_input")
                self.assertIn(marker, caught.exception.message)

    def test_reports_missing_goal_metric_is_unknown_not_zero(self):
        # Нет метрики цели в ответе — значение неизвестно (null), а не 0.
        payload = {"data": [{"dimensions": [{"name": "2026-12-01"}], "metrics": [5]}]}
        with patch("urllib.request.urlopen", return_value=_json(payload)):
            out = MetricaBackend(token=DUMMY).reports_get(
                {
                    "counter_id": 1,
                    "date_from": "2026-12-01",
                    "date_to": "2026-12-01",
                    "goal_id": 7,
                    "goal_name": "lead",
                }
            )
        self.assertEqual(out["rows"][0]["Visits"], 5)
        self.assertIsNone(out["rows"][0]["Goals"])
        limitations = " ".join(out["evidence"]["limitations"])
        self.assertIn("ym:s:goal7reaches", limitations)
        self.assertIn("null", limitations)

    def test_reports_empty_metrics_are_unknown_for_both_metrics(self):
        payload = {"data": [{"dimensions": [{"name": "2026-12-01"}], "metrics": []}]}
        with patch("urllib.request.urlopen", return_value=_json(payload)):
            out = MetricaBackend(token=DUMMY).reports_get(
                {
                    "counter_id": 1,
                    "date_from": "2026-12-01",
                    "date_to": "2026-12-01",
                    "goal_id": 7,
                }
            )
        self.assertIsNone(out["rows"][0]["Visits"])
        self.assertIsNone(out["rows"][0]["Goals"])
        limitations = " ".join(out["evidence"]["limitations"])
        self.assertIn("ym:s:visits", limitations)
        self.assertIn("ym:s:goal7reaches", limitations)

    def test_token_is_resolved_from_live_context_when_absent(self):
        from providers.yandex.live import ACTIVE_TOKEN_REF

        mark = ACTIVE_TOKEN_REF.set("metrica-token-ref")
        try:
            with patch("providers.yandex.live._token", return_value=DUMMY):
                with patch(
                    "urllib.request.urlopen", return_value=_json({"counters": []})
                ) as call:
                    out = MetricaBackend().counters_list({})
            request = call.call_args.args[0]
            self.assertEqual(request.get_header("Authorization"), "OAuth " + DUMMY)
            self.assertNotIn(DUMMY, json.dumps(out, ensure_ascii=False))
        finally:
            ACTIVE_TOKEN_REF.reset(mark)


class ReadDispatchTest(unittest.TestCase):
    def test_read_dispatches_catalog_actions(self):
        expected = {"items": [], "evidence": {"source": "live://yandex-api"}}
        with patch.object(MetricaBackend, "counters_list", return_value=expected) as call:
            out = MetricaBackend(token=DUMMY).read("metrica.counters.list", {})
        call.assert_called_once_with({})
        self.assertEqual(out, expected)

    def test_read_unknown_action_raises_key_error(self):
        with self.assertRaises(KeyError):
            MetricaBackend(token=DUMMY).read("metrica.unknown.action", {})


class LiveHandlerRoutingTest(unittest.TestCase):
    # Аккаунтному источнику в live-режиме нужно подключение с token_ref:
    # токен по умолчанию без подключения не подставляется.
    CONNECTION = {"token_ref": "client-metrica-token-ref"}

    def _call(self, action: dict, arguments: dict | None = None, connection: dict | None = None):
        from mais_mcp.handlers import call_provider

        return call_provider(action, arguments or {}, connection)

    def test_live_metrica_routes_through_registry_read(self):
        action = {
            "source": "metrica",
            "action_id": "metrica.counters.list",
            "provider": {"method": "counters_list"},
        }
        expected = {"items": [{"id": 1}], "evidence": {"source": "live://yandex-api"}}
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live"}):
            with patch(
                "providers.yandex.metrica.MetricaBackend.read", return_value=expected
            ) as read:
                out = self._call(action, {}, self.CONNECTION)
        read.assert_called_once()
        args, kwargs = read.call_args
        self.assertEqual(args, ("metrica.counters.list", {}))
        context = kwargs["context"]
        self.assertIsInstance(context, ConnectionContext)
        self.assertEqual(context.source, "metrica")
        self.assertEqual(context.token_ref, "client-metrica-token-ref")
        self.assertEqual(out, expected)

    def test_live_metrica_uses_connection_token_ref(self):
        from providers.yandex.live import ACTIVE_TOKEN_REF

        action = {
            "source": "metrica",
            "action_id": "metrica.counters.list",
            "provider": {"method": "counters_list"},
        }
        connection = {"token_ref": "client-metrica-token-ref"}
        seen = {}

        def fake_read(action_id, arguments, context=None):
            seen["token_ref"] = ACTIVE_TOKEN_REF.get()
            seen["context_token_ref"] = context.token_ref
            return {"items": [], "evidence": {"source": "live://yandex-api"}}

        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live"}):
            with patch(
                "providers.yandex.metrica.MetricaBackend.read", side_effect=fake_read
            ):
                self._call(action, {}, connection)
        self.assertEqual(seen["token_ref"], "client-metrica-token-ref")
        self.assertEqual(seen["context_token_ref"], "client-metrica-token-ref")

    def test_live_metrica_unknown_action_is_typed_not_fixture(self):
        from mais_mcp.errors import ToolError

        action = {
            "source": "metrica",
            "action_id": "metrica.unknown.action",
            "provider": {"method": "generic_read"},
        }
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live"}):
            with self.assertRaises(ToolError) as caught:
                self._call(action, {}, self.CONNECTION)
        self.assertEqual(caught.exception.code, "provider_unavailable")
        self.assertEqual(caught.exception.details["action_id"], "metrica.unknown.action")

    def test_fixture_metrica_stays_on_fixture_backend(self):
        action = {
            "source": "metrica",
            "action_id": "metrica.counters.list",
            "provider": {"method": "counters_list"},
        }
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "fixture"}):
            out = self._call(action, {})
        self.assertEqual(out["evidence"]["authority"], "local-fixture")
        self.assertTrue(out["items"])


if __name__ == "__main__":
    unittest.main()
