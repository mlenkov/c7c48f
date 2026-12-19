"""Yandex Market Partner API live read backend (no network).

`urllib.request.urlopen` is mocked. Token is checked only for OAuth header
presence and absence from public outputs.
"""

from __future__ import annotations

import io
import json
import unittest
import urllib.error
from unittest.mock import patch

from providers.yandex.common import ProviderError
from integrations.plugins.market.backend import MarketBackend

DUMMY = "dummy-market-token-not-a-secret"
BASE = "https://api.partner.market.yandex.ru"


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


class CampaignsListTest(unittest.TestCase):
    def test_campaigns_list_oauth_evidence_and_no_token_leak(self):
        payload = {
            "campaigns": [
                {"id": 1001, "domain": "shop.example", "business": {"id": 77, "name": "Shop"}},
            ]
        }
        with patch("urllib.request.urlopen", return_value=_json(payload)) as call:
            out = MarketBackend(token=DUMMY).read("market.campaigns.list", {})

        request = call.call_args.args[0]
        self.assertEqual(request.full_url, BASE + "/campaigns")
        self.assertEqual(request.get_header("Authorization"), "OAuth " + DUMMY)
        self.assertIsNone(request.data)  # GET
        self.assertEqual(out["items"][0]["id"], 1001)
        self.assertEqual(out["evidence"]["source"], "live://yandex-market")
        self.assertEqual(out["evidence"]["locator"], "market:market.campaigns.list")
        self.assertEqual(out["evidence"]["authority"], "observed-response")
        self.assertNotIn(DUMMY, json.dumps(out, ensure_ascii=False))

    def test_campaigns_list_empty(self):
        with patch("urllib.request.urlopen", return_value=_json({"campaigns": []})):
            out = MarketBackend(token=DUMMY).read("market.campaigns.list", {})
        self.assertEqual(out["items"], [])
        self.assertTrue(any("0 кампаний" in item for item in out["evidence"]["limitations"]))


class CampaignGetTest(unittest.TestCase):
    def test_campaign_get(self):
        payload = {"campaign": {"id": 1001, "domain": "shop.example"}}
        with patch("urllib.request.urlopen", return_value=_json(payload)) as call:
            out = MarketBackend(token=DUMMY).read("market.campaign.get", {"campaign_id": 1001})

        request = call.call_args.args[0]
        self.assertEqual(request.full_url, BASE + "/campaigns/1001")
        self.assertEqual(request.get_header("Authorization"), "OAuth " + DUMMY)
        self.assertIsNone(request.data)
        self.assertEqual(out["campaign"]["id"], 1001)
        self.assertEqual(out["campaign_id"], 1001)
        self.assertEqual(out["evidence"]["locator"], "market:market.campaign.get")
        self.assertNotIn(DUMMY, json.dumps(out, ensure_ascii=False))

    def test_campaign_get_requires_campaign_id(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("network call")):
            with self.assertRaises(ProviderError) as caught:
                MarketBackend(token=DUMMY).read("market.campaign.get", {})
        self.assertEqual(caught.exception.code, "invalid_input")
        self.assertEqual(caught.exception.request_state, "not_sent")


class OffersListTest(unittest.TestCase):
    def test_offers_list_posts_body_and_returns_items(self):
        payload = {
            "status": "OK",
            "result": {
                "offerMappingEntries": [
                    {"offer": {"shopSku": "sku-1"}, "mapping": None},
                ],
                "paging": {"nextPageToken": "next"},
            },
        }
        with patch("urllib.request.urlopen", return_value=_json(payload)) as call:
            out = MarketBackend(token=DUMMY).read(
                "market.offers.list",
                {"campaign_id": 1001, "limit": 10, "offset": 20, "shop_sku": "sku-1"},
            )

        request = call.call_args.args[0]
        self.assertEqual(request.full_url, BASE + "/campaigns/1001/offer-mapping-entries")
        self.assertEqual(request.get_header("Authorization"), "OAuth " + DUMMY)
        body = json.loads(request.data.decode("utf-8"))
        self.assertEqual(body, {"limit": 10, "offset": 20, "shopSkus": ["sku-1"]})
        self.assertEqual(out["items"][0]["offer"]["shopSku"], "sku-1")
        self.assertEqual(out["campaign_id"], 1001)
        self.assertEqual(out["paging"]["nextPageToken"], "next")
        self.assertEqual(out["next_page_token"], "next")
        self.assertEqual(out["evidence"]["locator"], "market:market.offers.list")
        self.assertNotIn(DUMMY, json.dumps(out, ensure_ascii=False))

    def test_offers_list_defaults(self):
        payload = {"result": {"offerMappingEntries": []}}
        with patch("urllib.request.urlopen", return_value=_json(payload)) as call:
            out = MarketBackend(token=DUMMY).read("market.offers.list", {"campaign_id": 55})
        body = json.loads(call.call_args.args[0].data.decode("utf-8"))
        self.assertEqual(body, {"limit": 50, "offset": 0})
        self.assertEqual(out["limit"], 50)
        self.assertEqual(out["offset"], 0)
        self.assertTrue(any("0 офферов" in item for item in out["evidence"]["limitations"]))

    def test_offers_list_invalid_campaign_id(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("network call")):
            with self.assertRaises(ProviderError) as caught:
                MarketBackend(token=DUMMY).read("market.offers.list", {"campaign_id": 0})
        self.assertEqual(caught.exception.code, "invalid_input")

    def test_offers_list_invalid_limit(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("network call")):
            with self.assertRaises(ProviderError) as caught:
                MarketBackend(token=DUMMY).read(
                    "market.offers.list", {"campaign_id": 1, "limit": 201}
                )
        self.assertEqual(caught.exception.code, "invalid_input")


class DispatchTest(unittest.TestCase):
    def test_read_dispatches_actions(self):
        with patch.object(MarketBackend, "campaigns_list", return_value={"items": []}) as a, \
             patch.object(MarketBackend, "campaign_get", return_value={"campaign": {}}) as b, \
             patch.object(MarketBackend, "offers_list", return_value={"items": []}) as c:
            backend = MarketBackend(token=DUMMY)
            self.assertEqual(backend.read("market.campaigns.list", {}), {"items": []})
            self.assertEqual(backend.read("market.campaign.get", {"campaign_id": 1}), {"campaign": {}})
            self.assertEqual(backend.read("market.offers.list", {"campaign_id": 1}), {"items": []})
        a.assert_called_once_with({}, context=None)
        b.assert_called_once_with({"campaign_id": 1}, context=None)
        c.assert_called_once_with({"campaign_id": 1}, context=None)

    def test_read_unknown_action_is_key_error(self):
        with self.assertRaises(KeyError):
            MarketBackend(token=DUMMY).read("market.unknown", {})


class ErrorMappingTest(unittest.TestCase):
    def test_http_401_maps_to_reauth_required(self):
        error = urllib.error.HTTPError(
            BASE + "/campaigns",
            401,
            "unauthorized",
            {},
            io.BytesIO(b'{"message":"bad token"}'),
        )
        with patch("urllib.request.urlopen", side_effect=error):
            with self.assertRaises(ProviderError) as caught:
                MarketBackend(token=DUMMY).read("market.campaigns.list", {})
        self.assertEqual(caught.exception.code, "reauth_required")
        self.assertFalse(caught.exception.retryable)
        self.assertNotIn(DUMMY, str(caught.exception.message))
