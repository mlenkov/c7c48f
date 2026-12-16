"""Живые адаптеры проверены на mock-ответах без сети и без реальных токенов."""

from __future__ import annotations

import json
import unittest
from unittest.mock import MagicMock, patch

from providers.yandex.live import LiveBackend

DUMMY = "dummy-token-not-a-secret"


class FakeResponse:
    def __init__(self, payload: str):
        self._payload = payload.encode("utf-8")

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class LiveAdapterTest(unittest.TestCase):
    def setUp(self):
        self.patcher = patch("providers.yandex.live._token", return_value=DUMMY)
        self.patcher.start()
        self.backend = LiveBackend()

    def tearDown(self):
        self.patcher.stop()

    def test_campaigns_list_uses_bearer_and_parses_json(self):
        body = json.dumps({"result": {"Campaigns": [{"Id": 1, "Name": "C"}]}})
        with patch("urllib.request.urlopen", return_value=FakeResponse(body)) as call:
            out = self.backend.campaigns_list({"limit": 10})
        req = call.call_args.args[0]
        self.assertEqual(req.get_header("Authorization"), "Bearer " + DUMMY)
        self.assertEqual(out["items"][0]["Id"], 1)
        self.assertNotIn(DUMMY, json.dumps(out, ensure_ascii=False))

    def test_campaigns_list_raises_on_direct_api_error(self):
        body = json.dumps({"error": {"error_code": 58, "error_string": "Незавершенная регистрация"}})
        with patch("urllib.request.urlopen", return_value=FakeResponse(body)):
            with self.assertRaises(RuntimeError) as caught:
                self.backend.campaigns_list({})
        self.assertIn("58", str(caught.exception))

    def test_client_account_routes_token_and_login(self):
        from providers.yandex.live import ACTIVE_CLIENT_LOGIN, ACTIVE_TOKEN_REF

        token_mark = ACTIVE_TOKEN_REF.set("client-token-ref")
        login_mark = ACTIVE_CLIENT_LOGIN.set("client-login")
        body = json.dumps({"result": {"Campaigns": []}})
        try:
            with patch("urllib.request.urlopen", return_value=FakeResponse(body)) as call:
                self.backend.campaigns_list({})
            req = call.call_args.args[0]
            self.assertEqual(req.get_header("Authorization"), "Bearer " + DUMMY)
            self.assertEqual(req.get_header("Client-login"), "client-login")
        finally:
            ACTIVE_TOKEN_REF.reset(token_mark)
            ACTIVE_CLIENT_LOGIN.reset(login_mark)

    def test_metrica_uses_oauth_header(self):
        body = json.dumps({"counters": [{"id": 123}]})
        with patch("urllib.request.urlopen", return_value=FakeResponse(body)) as call:
            out = self.backend.counters_list({})
        req = call.call_args.args[0]
        self.assertEqual(req.get_header("Authorization"), "OAuth " + DUMMY)
        self.assertEqual(out["items"][0]["id"], 123)

    def test_reports_parses_tsv(self):
        tsv = "Date\tImpressions\tClicks\tCost\n2026-11-23\t10\t2\t100.5\n"
        with patch("urllib.request.urlopen", return_value=FakeResponse(tsv)):
            out = self.backend.reports_get({"date_from": "2026-11-23", "date_to": "2026-11-23"})
        self.assertEqual(out["rows"][0]["Clicks"], "2")
        self.assertEqual(out["period"]["from"], "2026-11-23")

    def test_budgets_exposes_remaining_unknown(self):
        body = json.dumps({"result": {"Campaigns": [{"Id": 1, "DailyBudget": 5000}]}})
        with patch("urllib.request.urlopen", return_value=FakeResponse(body)):
            out = self.backend.budgets_get({})
        self.assertIsNone(out["items"][0]["Remaining"])
        self.assertTrue(any("Remaining=null" in x for x in out["evidence"]["limitations"]))

    def test_simulated_write_never_calls_network(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("network call")):
            out = self.backend.simulated_write({"campaign_id": 1, "daily_limit": 6000})
        self.assertFalse(out["artifact"]["provider_call"])


if __name__ == "__main__":
    unittest.main()
