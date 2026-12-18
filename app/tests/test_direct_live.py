"""Direct live: реестр провайдеров и core-чтения через Direct API v5.

Сеть не используется: urllib.request.urlopen подменяется фейковым ответом.
Токен проверяется только на факт передачи в заголовке и отсутствие в ответе.
"""

from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch

from mais_mcp import protocol
from mais_mcp.errors import ToolError
from providers.base import ConnectionContext
from providers.registry import backend_for, method_for
from providers.yandex.direct import DirectBackend
from tests.db_isolation import TemporaryDatabaseTest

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


def _json(payload: dict) -> FakeResponse:
    return FakeResponse(json.dumps(payload))


class RegistryTest(unittest.TestCase):
    def test_method_for_core_actions(self):
        expected = {
            "direct.campaigns.list": "campaigns",
            "direct.adgroups.list": "adgroups",
            "direct.ads.list": "ads",
            "direct.keywords.list": "keywords",
            "direct.bids.get": "bids",
            "direct.budgets.get": "budgets",
            "direct.clients.get": "clients",
            "direct.agency_clients.list": "agencyclients",
        }
        for action_id, method in expected.items():
            self.assertEqual(method_for(action_id), method)

    def test_method_for_unknown_raises(self):
        with self.assertRaises(KeyError):
            method_for("direct.unknown.action")

    def test_backend_for_direct_is_lazy_and_typed(self):
        self.assertIsInstance(backend_for("direct"), DirectBackend)

    def test_backend_for_unknown_source_raises(self):
        with self.assertRaises(KeyError):
            backend_for("unknown")


class DirectReadTest(unittest.TestCase):
    """Каждое действие обязано отдать items и observed evidence без сети."""

    def _call(self, action_id: str, args: dict, payload: dict, *, assert_body=None):
        with patch("urllib.request.urlopen", return_value=_json(payload)) as call:
            out = DirectBackend(token=DUMMY).read(action_id, args)
        req = call.call_args.args[0]
        self.assertEqual(req.get_header("Authorization"), "Bearer " + DUMMY)
        self.assertNotIn(DUMMY, json.dumps(out, ensure_ascii=False))
        self.assertEqual(out["evidence"]["source"], "live://yandex-direct")
        self.assertEqual(out["evidence"]["authority"], "observed-response")
        self.assertTrue(out["evidence"]["locator"])
        if assert_body is not None:
            assert_body(json.loads(req.data.decode("utf-8")))
        return out

    def test_campaigns_passes_supported_params_and_drops_operator_units(self):
        def check(body):
            self.assertEqual(body["method"], "get")
            self.assertEqual(
                body["params"],
                {
                    "SelectionCriteria": {"Types": ["TEXT_CAMPAIGN"]},
                    "FieldNames": ["Id", "Name"],
                    "Page": {"Limit": 10},
                },
            )

        out = self._call(
            "direct.campaigns.list",
            {
                "SelectionCriteria": {"Types": ["TEXT_CAMPAIGN"]},
                "FieldNames": ["Id", "Name"],
                "Page": {"Limit": 10},
                "use_operator_units": True,
            },
            {"result": {"Campaigns": [{"Id": 1, "Name": "C"}]}},
            assert_body=check,
        )
        self.assertEqual(out["items"], [{"Id": 1, "Name": "C"}])

    def test_adgroups_shortcuts_map_to_selection_criteria_and_page(self):
        def check(body):
            self.assertEqual(
                body["params"],
                {
                    "SelectionCriteria": {"CampaignIds": [10], "Ids": [20]},
                    "FieldNames": ["Id", "Name"],
                    "Page": {"Limit": 5, "Offset": 2},
                },
            )

        out = self._call(
            "direct.adgroups.list",
            {
                "campaign_ids": [10],
                "ids": [20],
                "limit": 5,
                "offset": 2,
                "FieldNames": ["Id", "Name"],
            },
            {"result": {"AdGroups": [{"Id": 20}]}},
            assert_body=check,
        )
        self.assertEqual(out["items"], [{"Id": 20}])

    def test_explicit_selection_criteria_and_page_are_preserved(self):
        def check(body):
            self.assertEqual(
                body["params"]["SelectionCriteria"],
                {"CampaignIds": [10], "Types": ["TEXT_AD_GROUP"]},
            )
            self.assertEqual(body["params"]["Page"], {"Limit": 7, "Offset": 0})

        self._call(
            "direct.adgroups.list",
            {
                "campaign_ids": [10],
                "SelectionCriteria": {"Types": ["TEXT_AD_GROUP"], "CampaignIds": [99]},
                "Page": {"Limit": 7, "Offset": 0},
                "FieldNames": ["Id"],
            },
            {"result": {"AdGroups": []}},
            assert_body=check,
        )

    def test_ads_shortcuts_map_and_content_is_untrusted(self):
        def check(body):
            self.assertEqual(
                body["params"]["SelectionCriteria"],
                {"CampaignIds": [10], "AdGroupIds": [20], "Ids": [30]},
            )
            self.assertEqual(body["params"]["Page"], {"Limit": 50, "Offset": 0})

        out = self._call(
            "direct.ads.list",
            {
                "campaign_ids": [10],
                "ad_group_ids": [20],
                "ids": [30],
                "limit": 50,
                "offset": 0,
                "FieldNames": ["Id", "Text"],
            },
            {"result": {"Ads": [{"Id": 30, "Text": "buy"}]}},
            assert_body=check,
        )
        self.assertEqual(out["content_trust"], "untrusted")
        self.assertTrue(any("недоверен" in x for x in out["evidence"]["limitations"]))

    def test_keywords_shortcuts_map_like_ads(self):
        def check(body):
            self.assertEqual(
                body["params"]["SelectionCriteria"],
                {"CampaignIds": [10], "AdGroupIds": [20], "Ids": [30]},
            )
            self.assertEqual(body["params"]["Page"], {"Limit": 50})

        out = self._call(
            "direct.keywords.list",
            {
                "campaign_ids": [10],
                "ad_group_ids": [20],
                "ids": [30],
                "limit": 50,
                "FieldNames": ["Id", "Keyword"],
            },
            {"result": {"Keywords": [{"Id": 30}]}},
            assert_body=check,
        )
        self.assertEqual(out["items"], [{"Id": 30}])
        self.assertEqual(out["content_trust"], "untrusted")

    def test_shortcut_only_input_gets_default_field_names_and_page_limit(self):
        cases = (
            (
                "direct.adgroups.list",
                {"campaign_ids": [10]},
                "AdGroups",
                ["Id", "Name", "CampaignId", "Status", "Type"],
            ),
            (
                "direct.ads.list",
                {"ad_group_ids": [20]},
                "Ads",
                ["Id", "CampaignId", "AdGroupId", "State", "Status", "Type"],
            ),
            (
                "direct.keywords.list",
                {"ids": [30]},
                "Keywords",
                ["Id", "Keyword", "AdGroupId", "CampaignId", "State", "Status"],
            ),
        )
        for action_id, args, collection, expected_fields in cases:
            with self.subTest(action_id=action_id):
                def check(body):
                    self.assertEqual(body["params"]["FieldNames"], expected_fields)
                    self.assertEqual(body["params"]["Page"], {"Limit": 100})

                self._call(
                    action_id,
                    args,
                    {"result": {collection: []}},
                    assert_body=check,
                )

    def test_offset_without_limit_gets_default_page_limit(self):
        def check(body):
            self.assertEqual(body["params"]["Page"], {"Offset": 10, "Limit": 100})
            self.assertEqual(body["params"]["FieldNames"][0], "Id")

        self._call(
            "direct.ads.list",
            {"campaign_ids": [10], "offset": 10},
            {"result": {"Ads": []}},
            assert_body=check,
        )

    def test_bids_passes_serving_statuses(self):
        def check(body):
            self.assertEqual(
                body["params"],
                {
                    "SelectionCriteria": {"CampaignIds": [10]},
                    "FieldNames": ["KeywordId", "Bid"],
                    "Page": {"Limit": 100},
                    "ServingStatuses": ["ELIGIBLE"],
                },
            )

        out = self._call(
            "direct.bids.get",
            {
                "SelectionCriteria": {"CampaignIds": [10]},
                "FieldNames": ["KeywordId", "Bid"],
                "Page": {"Limit": 100},
                "ServingStatuses": ["ELIGIBLE"],
            },
            {"result": {"Bids": [{"KeywordId": 1, "Bid": 5}]}},
            assert_body=check,
        )
        self.assertEqual(out["items"], [{"KeywordId": 1, "Bid": 5}])

    def test_budgets_maps_campaigns_response(self):
        def check(body):
            self.assertEqual(body["method"], "get")
            self.assertEqual(
                body["params"],
                {
                    "FieldNames": ["Id", "Name", "DailyBudget", "DailyBudgetMode"],
                    "Page": {"Limit": 1000},
                },
            )

        out = self._call(
            "direct.budgets.get",
            {},
            {"result": {"Campaigns": [{"Id": 1, "DailyBudget": 5000}]}},
            assert_body=check,
        )
        self.assertEqual(
            out["items"],
            [{"CampaignId": 1, "DailyLimit": 5000, "Remaining": None}],
        )
        self.assertTrue(any("Remaining=null" in x for x in out["evidence"]["limitations"]))

    def test_clients_get_passes_args(self):
        def check(body):
            self.assertEqual(body["params"], {"FieldNames": ["Login", "ClientId"]})

        out = self._call(
            "direct.clients.get",
            {"FieldNames": ["Login", "ClientId"], "use_operator_units": True},
            {"result": {"Clients": [{"Login": "client"}]}},
            assert_body=check,
        )
        self.assertEqual(out["items"], [{"Login": "client"}])

    def test_agency_clients_list_uses_agencyclients_service(self):
        def check(body):
            self.assertEqual(body["params"]["FieldNames"], ["Login"])
            self.assertEqual(body["params"]["Page"], {"Limit": 100})

        out = self._call(
            "direct.agency_clients.list",
            {"FieldNames": ["Login"], "Page": {"Limit": 100}},
            {"result": {"AgencyClients": [{"Login": "sub"}]}},
            assert_body=check,
        )
        self.assertEqual(out["items"], [{"Login": "sub"}])

    def test_unknown_action_raises_key_error(self):
        with self.assertRaises(KeyError):
            DirectBackend(token=DUMMY).read("direct.unknown.action", {})

    def test_token_is_resolved_from_live_context_when_absent(self):
        from providers.yandex.live import ACTIVE_CLIENT_LOGIN, ACTIVE_TOKEN_REF

        token_mark = ACTIVE_TOKEN_REF.set("client-token-ref")
        login_mark = ACTIVE_CLIENT_LOGIN.set("client-login")
        try:
            with patch("providers.yandex.live._token", return_value=DUMMY):
                with patch(
                    "urllib.request.urlopen",
                    return_value=_json({"result": {"Campaigns": []}}),
                ) as call:
                    out = DirectBackend().read(
                        "direct.campaigns.list",
                        {"FieldNames": ["Id"]},
                    )
            req = call.call_args.args[0]
            self.assertEqual(req.get_header("Authorization"), "Bearer " + DUMMY)
            self.assertEqual(req.get_header("Client-login"), "client-login")
            self.assertNotIn(DUMMY, json.dumps(out, ensure_ascii=False))
        finally:
            ACTIVE_TOKEN_REF.reset(token_mark)
            ACTIVE_CLIENT_LOGIN.reset(login_mark)


class LiveHandlerRoutingTest(unittest.TestCase):
    # Аккаунтному источнику в live-режиме нужно подключение с token_ref:
    # токен по умолчанию без подключения не подставляется.
    CONNECTION = {"token_ref": "client-token-ref", "account_ref": "client-login"}

    def _call(self, action: dict, arguments: dict | None = None, connection: dict | None = None):
        from mais_mcp.handlers import call_provider

        return call_provider(action, arguments or {}, connection)

    def test_live_direct_routes_through_registry_read(self):
        action = {
            "source": "direct",
            "action_id": "direct.campaigns.list",
            "provider": {"method": "campaigns_list"},
        }
        expected = {"items": [{"Id": 1}], "evidence": {"source": "live://yandex-direct"}}
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live"}):
            with patch(
                "providers.yandex.direct.DirectBackend.read", return_value=expected
            ) as read:
                out = self._call(action, {"FieldNames": ["Id"]}, self.CONNECTION)
        read.assert_called_once()
        args, kwargs = read.call_args
        self.assertEqual(args, ("direct.campaigns.list", {"FieldNames": ["Id"]}))
        context = kwargs["context"]
        self.assertIsInstance(context, ConnectionContext)
        self.assertEqual(context.source, "direct")
        self.assertEqual(context.token_ref, "client-token-ref")
        self.assertEqual(context.account_ref, "client-login")
        self.assertEqual(out, expected)

    def test_live_direct_uses_connection_token_and_login(self):
        action = {
            "source": "direct",
            "action_id": "direct.campaigns.list",
            "provider": {"method": "campaigns_list"},
        }
        connection = {"token_ref": "client-token-ref", "account_ref": "client-login"}
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live"}):
            with patch("providers.yandex.live._token", return_value=DUMMY):
                with patch(
                    "urllib.request.urlopen",
                    return_value=_json({"result": {"Campaigns": [{"Id": 1}]}}),
                ) as call:
                    out = self._call(action, {"FieldNames": ["Id"]}, connection)
        req = call.call_args.args[0]
        self.assertEqual(req.get_header("Authorization"), "Bearer " + DUMMY)
        self.assertEqual(req.get_header("Client-login"), "client-login")
        self.assertEqual(out["items"], [{"Id": 1}])
        self.assertNotIn(DUMMY, json.dumps(out, ensure_ascii=False))

    def test_live_direct_unsupported_action_is_typed_not_fixture(self):
        action = {
            "source": "direct",
            "action_id": "direct.capabilities.list",
            "provider": {"method": "generic_read"},
        }
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live"}):
            with self.assertRaises(ToolError) as caught:
                self._call(action, {}, self.CONNECTION)
        self.assertEqual(caught.exception.code, "provider_unsupported")
        self.assertEqual(caught.exception.details["action_id"], "direct.capabilities.list")


class ExecuteActionLiveTest(TemporaryDatabaseTest, unittest.TestCase):
    """Сквозной путь: валидация → handler → registry → DirectBackend.read."""

    ACTION_ID = "direct.adgroups.list"
    CONNECTION_ID = "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071"

    @staticmethod
    def call(name: str, arguments: dict) -> dict:
        response = protocol.dispatch(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        return response["result"]["structuredContent"]

    def test_adgroups_shortcut_only_reaches_direct_with_defaults(self):
        from auth.store import STORE

        STORE._knowledge.clear()
        try:
            with patch.dict(
                os.environ,
                {
                    "MAIS_MCP_OWNER": "demo-owner",
                    "MAIS_MCP_PROVIDER_BACKEND": "live",
                },
            ):
                self.call("get_action_knowledge", {"action_id": self.ACTION_ID})
                with patch("providers.yandex.live._token", return_value=DUMMY):
                    with patch(
                        "urllib.request.urlopen",
                        return_value=_json(
                            {"result": {"AdGroups": [{"Id": 1, "Name": "G"}]}}
                        ),
                    ) as http:
                        payload = self.call(
                            "execute_action",
                            {
                                "action_id": self.ACTION_ID,
                                "connection_id": self.CONNECTION_ID,
                                "mode": "read",
                                "input": {"campaign_ids": [10]},
                            },
                        )
        finally:
            STORE._knowledge.clear()

        self.assertNotIn("error", payload)
        self.assertEqual(payload["result"]["items"], [{"Id": 1, "Name": "G"}])
        self.assertEqual(payload["evidence"]["source"], "live://yandex-direct")
        body = json.loads(http.call_args.args[0].data.decode("utf-8"))
        self.assertEqual(body["method"], "get")
        self.assertEqual(body["params"]["SelectionCriteria"], {"CampaignIds": [10]})
        self.assertEqual(
            body["params"]["FieldNames"],
            ["Id", "Name", "CampaignId", "Status", "Type"],
        )
        self.assertEqual(body["params"]["Page"], {"Limit": 100})
        self.assertNotIn(DUMMY, json.dumps(payload, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
