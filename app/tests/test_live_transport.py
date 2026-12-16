"""Транспорт Direct API v5: JSON-эндпоинт, method/params, заголовки и ошибки."""

from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch

from providers.yandex.direct import DirectBackend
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


class DirectTransportTest(unittest.TestCase):
    def test_campaigns_uses_json_v5_endpoint_and_method_body(self):
        body = json.dumps({"result": {"Campaigns": []}})
        with patch("urllib.request.urlopen", return_value=FakeResponse(body)) as call:
            DirectBackend().get("campaigns", {"FieldNames": ["Id"]})
        req = call.call_args.args[0]
        self.assertEqual(req.full_url, "https://api.direct.yandex.com/json/v5/campaigns")
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(
            json.loads(req.data),
            {"method": "get", "params": {"FieldNames": ["Id"]}},
        )

    def test_reports_uses_params_body_without_method(self):
        tsv = "Date\tImpressions\n2026-12-05\t1\n"
        with patch("urllib.request.urlopen", return_value=FakeResponse(tsv)) as call:
            raw = DirectBackend().reports({"FieldNames": ["Date"]})
        req = call.call_args.args[0]
        self.assertEqual(req.full_url, "https://api.direct.yandex.com/json/v5/reports")
        self.assertEqual(json.loads(req.data), {"params": {"FieldNames": ["Date"]}})
        self.assertEqual(raw, tsv)

    def test_sandbox_base_override(self):
        sandbox = "https://api-sandbox.direct.yandex.com/json/v5/"
        with patch.dict(os.environ, {"MAIS_MCP_DIRECT_BASE": sandbox}):
            with patch(
                "urllib.request.urlopen",
                return_value=FakeResponse('{"result":{"Campaigns":[]}}'),
            ) as call:
                DirectBackend().get("campaigns", {})
        self.assertTrue(call.call_args.args[0].full_url.startswith(sandbox))

    def test_preserves_authorization_client_login_and_timeout(self):
        body = json.dumps({"result": {"Campaigns": []}})
        with patch("urllib.request.urlopen", return_value=FakeResponse(body)) as call:
            DirectBackend(token=DUMMY, client_login="agency-login").get("campaigns", {})
        req = call.call_args.args[0]
        self.assertEqual(req.get_header("Authorization"), "Bearer " + DUMMY)
        self.assertEqual(req.get_header("Accept-language"), "ru")
        self.assertEqual(req.get_header("Client-login"), "agency-login")
        self.assertEqual(call.call_args.kwargs["timeout"], 30)

    def test_direct_error_payload_raises_runtime_error(self):
        body = json.dumps(
            {"error": {"error_code": 58, "error_string": "Незавершенная регистрация"}}
        )
        with patch("urllib.request.urlopen", return_value=FakeResponse(body)):
            with self.assertRaises(RuntimeError) as caught:
                DirectBackend().get("campaigns", {})
        self.assertIn("58", str(caught.exception))

    def test_reports_error_payload_raises_runtime_error(self):
        body = json.dumps(
            {"errors": [{"error_code": 8000, "error_string": "Bad request"}]}
        )
        with patch("urllib.request.urlopen", return_value=FakeResponse(body)):
            with self.assertRaises(RuntimeError) as caught:
                DirectBackend().reports({})
        self.assertIn("8000", str(caught.exception))


class LiveDelegationTest(unittest.TestCase):
    def setUp(self):
        self.patcher = patch("providers.yandex.live._token", return_value=DUMMY)
        self.patcher.start()
        self.backend = LiveBackend()

    def tearDown(self):
        self.patcher.stop()

    def test_campaigns_list_passes_card_page_through(self):
        body = json.dumps({"result": {"Campaigns": [{"Id": 1}]}})
        args = {
            "FieldNames": ["Id", "Name"],
            "SelectionCriteria": {"Ids": [1]},
            "Page": {"Limit": 5, "Offset": 10},
        }
        with patch("urllib.request.urlopen", return_value=FakeResponse(body)) as call:
            out = self.backend.campaigns_list(args)
        params = json.loads(call.call_args.args[0].data)["params"]
        self.assertEqual(params["Page"], {"Limit": 5, "Offset": 10})
        self.assertEqual(params["SelectionCriteria"], {"Ids": [1]})
        self.assertEqual(params["FieldNames"], ["Id", "Name"])
        self.assertEqual(out["items"], [{"Id": 1}])

    def test_campaigns_list_keeps_default_page_for_legacy_limit(self):
        body = json.dumps({"result": {"Campaigns": []}})
        with patch("urllib.request.urlopen", return_value=FakeResponse(body)) as call:
            self.backend.campaigns_list({"limit": 10})
        params = json.loads(call.call_args.args[0].data)["params"]
        self.assertEqual(params["Page"], {"Limit": 10})

    def test_ads_list_passes_page_through_without_top_level_limit(self):
        body = json.dumps({"result": {"Ads": [{"Id": 1}]}})
        args = {"campaign_id": 1, "Page": {"Limit": 7, "Offset": 3}}
        with patch("urllib.request.urlopen", return_value=FakeResponse(body)) as call:
            out = self.backend.ads_list(args)
        params = json.loads(call.call_args.args[0].data)["params"]
        self.assertEqual(params["Page"], {"Limit": 7, "Offset": 3})
        self.assertNotIn("Limit", params)
        self.assertEqual(out["items"], [{"Id": 1}])

    def test_ads_list_maps_legacy_limit_to_page(self):
        body = json.dumps({"result": {"Ads": []}})
        with patch("urllib.request.urlopen", return_value=FakeResponse(body)) as call:
            self.backend.ads_list({"limit": 10})
        params = json.loads(call.call_args.args[0].data)["params"]
        self.assertEqual(params["Page"], {"Limit": 10})
        self.assertNotIn("Limit", params)

    def test_budgets_get_uses_page_limit_without_top_level_limit(self):
        body = json.dumps({"result": {"Campaigns": []}})
        with patch("urllib.request.urlopen", return_value=FakeResponse(body)) as call:
            self.backend.budgets_get({})
        params = json.loads(call.call_args.args[0].data)["params"]
        self.assertEqual(params["Page"], {"Limit": 1000})
        self.assertNotIn("Limit", params)

    def test_reports_get_uses_direct_reports_transport(self):
        tsv = "Date\tImpressions\n2026-12-05\t1\n"
        with patch("urllib.request.urlopen", return_value=FakeResponse(tsv)) as call:
            out = self.backend.reports_get(
                {"date_from": "2026-12-05", "date_to": "2026-12-05"}
            )
        req = call.call_args.args[0]
        self.assertEqual(req.full_url, "https://api.direct.yandex.com/json/v5/reports")
        body = json.loads(req.data)
        self.assertNotIn("method", body)
        self.assertEqual(out["rows"][0]["Impressions"], "1")


if __name__ == "__main__":
    unittest.main()
