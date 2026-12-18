"""Direct live: отчёты, справочники и остальные чтения.

Сеть не используется: `urllib.request.urlopen` подменяется фейковым ответом.
Reports проверяются на 200/201/202 и на отсутствие выдуманного report_id.
"""

from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch

from mais_mcp.errors import ToolError
from providers.registry import ACTION_METHOD, method_for
from providers.yandex.common import ProviderError
from providers.yandex.direct import READ_SERVICES, UNSUPPORTED_READS, DirectBackend
from tests.db_isolation import TemporaryDatabaseTest

DUMMY = "dummy-token-not-a-secret"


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


class ReportsTest(unittest.TestCase):
    def test_reports_submit_returns_report_id(self):
        body = json.dumps({"result": {"report_id": "r1"}})
        with patch("urllib.request.urlopen", return_value=FakeResponse(body)):
            out = DirectBackend(token=DUMMY).reports_submit({"ReportName": "x"})
        self.assertEqual(out["report_id"], "r1")
        self.assertIn(out["status"], ("queued", "running", "pending"))

    def test_reports_submit_201_is_running_and_keeps_retry_after(self):
        with patch(
            "urllib.request.urlopen",
            return_value=FakeResponse("", status=201, headers={"retryIn": "7"}),
        ):
            out = DirectBackend(token=DUMMY).reports_submit({"ReportName": "x"})
        self.assertEqual(out["status"], "running")
        self.assertEqual(out["retry_after"], 7)
        self.assertIsNone(out["provider_report_id"])
        # Локальный маркер повторного запроса, а не выдуманный provider id.
        self.assertTrue(out["report_id"])
        self.assertNotIn(DUMMY, json.dumps(out, ensure_ascii=False))

    def test_reports_submit_202_is_running_with_retry_after_header(self):
        with patch(
            "urllib.request.urlopen",
            return_value=FakeResponse("", status=202, headers={"Retry-After": "3"}),
        ):
            out = DirectBackend(token=DUMMY).reports_submit({"ReportName": "x"})
        self.assertEqual(out["status"], "running")
        self.assertEqual(out["retry_after"], 3)

    def test_reports_submit_posts_params_without_method(self):
        body = json.dumps({"result": {"report_id": "r1"}})
        with patch("urllib.request.urlopen", return_value=FakeResponse(body)) as call:
            DirectBackend(token=DUMMY).reports_submit({"ReportName": "x", "Format": "TSV"})
        req = call.call_args.args[0]
        self.assertTrue(req.full_url.endswith("/reports"))
        sent = json.loads(req.data.decode("utf-8"))
        self.assertNotIn("method", sent)
        self.assertEqual(sent["params"], {"ReportName": "x", "Format": "TSV"})

    def test_reports_get_parses_tsv_after_submit(self):
        with patch(
            "urllib.request.urlopen",
            return_value=FakeResponse("", status=201, headers={"retryIn": "1"}),
        ):
            submitted = DirectBackend(token=DUMMY).reports_submit({"ReportName": "x"})
        tsv = "Date\tClicks\tCost\n2026-12-01\t2\t100.5\n2026-12-02\t3\t200\n"
        with patch("urllib.request.urlopen", return_value=FakeResponse(tsv)) as call:
            out = DirectBackend(token=DUMMY).reports_get({"report_id": submitted["report_id"]})
        self.assertEqual(out["status"], "ready")
        self.assertEqual(out["rows"][0]["Clicks"], "2")
        self.assertEqual(out["rows"][1]["Cost"], "200")
        body = json.loads(call.call_args.args[0].data.decode("utf-8"))
        self.assertEqual(body["params"], {"ReportName": "x"})

    def test_reports_get_202_is_running_not_fake_rows(self):
        with patch(
            "urllib.request.urlopen",
            return_value=FakeResponse("", status=201, headers={"retryIn": "1"}),
        ):
            submitted = DirectBackend(token=DUMMY).reports_submit({"ReportName": "x"})
        with patch(
            "urllib.request.urlopen",
            return_value=FakeResponse("", status=202, headers={"retryIn": "9"}),
        ):
            out = DirectBackend(token=DUMMY).reports_get({"report_id": submitted["report_id"]})
        self.assertEqual(out["status"], "running")
        self.assertEqual(out["retry_after"], 9)
        self.assertNotIn("rows", out)

    def test_reports_get_unknown_id_is_typed_not_found(self):
        with self.assertRaises(ProviderError) as caught:
            DirectBackend(token=DUMMY).reports_get(
                {"report_id": "00000000-0000-4000-8000-000000000009"}
            )
        self.assertEqual(caught.exception.code, "not_found")
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(caught.exception.request_state, "not_sent")
        self.assertEqual(caught.exception.stage, "validation")

    def test_reports_resolve_auth_from_live_context(self):
        from providers.yandex.live import ACTIVE_CLIENT_LOGIN, ACTIVE_TOKEN_REF

        token_mark = ACTIVE_TOKEN_REF.set("client-token-ref")
        login_mark = ACTIVE_CLIENT_LOGIN.set("client-login")
        try:
            with patch("providers.yandex.live._token", return_value=DUMMY):
                with patch(
                    "urllib.request.urlopen",
                    return_value=FakeResponse("", status=201, headers={"retryIn": "1"}),
                ) as call:
                    out = DirectBackend().reports_submit({"ReportName": "x"})
            req = call.call_args.args[0]
            self.assertEqual(req.get_header("Authorization"), "Bearer " + DUMMY)
            self.assertEqual(req.get_header("Client-login"), "client-login")
            self.assertNotIn(DUMMY, json.dumps(out, ensure_ascii=False))
        finally:
            ACTIVE_TOKEN_REF.reset(token_mark)
            ACTIVE_CLIENT_LOGIN.reset(login_mark)


class RemainingReadsTest(unittest.TestCase):
    def _call(self, action_id: str, args: dict, payload: dict, *, assert_body=None):
        with patch("urllib.request.urlopen", return_value=_json(payload)) as call:
            out = DirectBackend(token=DUMMY).read(action_id, args)
        req = call.call_args.args[0]
        self.assertEqual(req.get_header("Authorization"), "Bearer " + DUMMY)
        self.assertEqual(out["evidence"]["source"], "live://yandex-direct")
        self.assertEqual(out["evidence"]["authority"], "observed-response")
        if assert_body is not None:
            assert_body(json.loads(req.data.decode("utf-8")))
        return out

    def test_ad_images_uses_adimages_get(self):
        def check(body):
            self.assertEqual(body["method"], "get")
            self.assertEqual(body["params"]["FieldNames"], ["AdImageHash"])
            self.assertEqual(body["params"]["Page"], {"Limit": 10})

        out = self._call(
            "direct.ad_images.list",
            {"FieldNames": ["AdImageHash"], "Page": {"Limit": 10}, "use_operator_units": True},
            {"result": {"AdImages": [{"AdImageHash": "abc"}]}},
            assert_body=check,
        )
        self.assertEqual(out["items"], [{"AdImageHash": "abc"}])

    def test_geo_regions_uses_dictionaries_get_geo_regions_method(self):
        def check(body):
            self.assertEqual(body["method"], "getGeoRegions")
            self.assertEqual(body["params"]["SelectionCriteria"], {"RegionIds": [213]})
            self.assertEqual(body["params"]["FieldNames"][0], "GeoRegionId")

        out = self._call(
            "direct.geo_regions.get",
            {
                "SelectionCriteria": {"RegionIds": [213]},
                "FieldNames": ["GeoRegionId", "GeoRegionName"],
                "use_operator_units": True,
            },
            {"result": {"GeoRegions": [{"GeoRegionId": 213}]}},
            assert_body=check,
        )
        self.assertEqual(out["items"], [{"GeoRegionId": 213}])

    def test_keyword_bids_uses_keywordbids_service(self):
        def check(body):
            self.assertEqual(body["method"], "get")
            self.assertEqual(body["params"]["ServingStatuses"], ["ELIGIBLE"])

        out = self._call(
            "direct.keyword_bids.get",
            {
                "SelectionCriteria": {"CampaignIds": [10]},
                "FieldNames": ["KeywordId"],
                "ServingStatuses": ["ELIGIBLE"],
            },
            {"result": {"KeywordBids": [{"KeywordId": 5}]}},
            assert_body=check,
        )
        self.assertEqual(out["items"], [{"KeywordId": 5}])

    def test_sitelinks_collection_name_is_sitelinkssets(self):
        out = self._call(
            "direct.sitelinks.get",
            {"SelectionCriteria": {"Ids": [1]}, "FieldNames": ["Id"]},
            {"result": {"SitelinksSets": [{"Id": 1}]}},
        )
        self.assertEqual(out["items"], [{"Id": 1}])

    def test_changes_check_campaigns_uses_checkcampaigns_method(self):
        def check(body):
            self.assertEqual(body["method"], "checkCampaigns")
            self.assertEqual(body["params"], {"Timestamp": "2026-12-01T00:00:00Z"})

        out = self._call(
            "direct.changes.check_campaigns",
            {"Timestamp": "2026-12-01T00:00:00Z"},
            {
                "result": {
                    "Campaigns": [{"CampaignId": 1, "ChangesIn": ["SELF"]}],
                    "Timestamp": "2026-12-02T00:00:00Z",
                }
            },
            assert_body=check,
        )
        self.assertEqual(out["items"], [{"CampaignId": 1, "ChangesIn": ["SELF"]}])
        self.assertEqual(out["timestamp"], "2026-12-02T00:00:00Z")

    def test_changes_check_flattens_modified_and_not_found(self):
        out = self._call(
            "direct.changes.check",
            {"Timestamp": "2026-12-01T00:00:00Z", "FieldNames": ["CampaignIds"]},
            {
                "result": {
                    "Modified": {"CampaignIds": [1]},
                    "NotFound": {"CampaignIds": [2]},
                    "Unprocessed": {"CampaignIds": []},
                }
            },
        )
        self.assertEqual([i["Id"] for i in out["items"]], [1, 2])
        self.assertEqual([i["Status"] for i in out["items"]], ["Modified", "NotFound"])

    def test_dictionaries_get_returns_named_dictionaries(self):
        out = self._call(
            "direct.dictionaries.get",
            {"DictionaryNames": ["Currencies"]},
            {"result": {"Currencies": [{"Name": "RUB"}]}},
        )
        self.assertEqual(out["dictionaries"]["Currencies"], [{"Name": "RUB"}])
        self.assertEqual(out["items"][0]["DictionaryName"], "Currencies")

    def test_keywords_research_has_search_volume_method(self):
        def check(body):
            self.assertEqual(body["method"], "hasSearchVolume")
            self.assertEqual(body["params"]["SelectionCriteria"]["Keywords"], ["диван"])

        out = self._call(
            "direct.keywords_research.has_search_volume",
            {"SelectionCriteria": {"Keywords": ["диван"], "RegionIds": [213]}},
            {"result": {"HasSearchVolumeResults": [{"Keyword": "диван"}]}},
            assert_body=check,
        )
        self.assertEqual(out["items"], [{"Keyword": "диван"}])

    def test_changes_check_dictionaries_preserves_official_keys(self):
        result = {
            "TimeZonesChanged": "YES",
            "RegionsChanged": "NO",
            "InterestsChanged": "NO",
            "Timestamp": "2026-12-02T00:00:00Z",
        }
        out = self._call(
            "direct.changes.check_dictionaries",
            {"Timestamp": "2026-12-01T00:00:00Z"},
            {"result": result},
        )
        self.assertEqual(
            out["items"],
            [
                {"TimeZonesChanged": "YES"},
                {"RegionsChanged": "NO"},
                {"InterestsChanged": "NO"},
            ],
        )
        self.assertEqual(out["result"], result)
        self.assertEqual(out["timestamp"], "2026-12-02T00:00:00Z")

    def test_turbo_pages_keeps_mapping_but_marks_deprecated(self):
        out = self._call(
            "direct.turbo_pages.list",
            {"FieldNames": ["Id"]},
            {"result": {"TurboPages": [{"Id": 1}]}},
        )
        self.assertEqual(out["items"], [{"Id": 1}])
        self.assertTrue(
            any("deprecated" in x for x in out["evidence"]["limitations"])
        )

    def test_keywords_research_deduplicate_handles_official_delete_and_failure(self):
        out = self._call(
            "direct.keywords_research.deduplicate",
            {"Keywords": [{"Keyword": "a"}], "Operation": ["MERGE_DUPLICATES"]},
            {
                "result": {
                    "Add": [{"Keyword": "a"}],
                    "Update": [],
                    "Delete": {"Ids": [7, 8]},
                    "Failure": [{"Keyword": "bad", "Error": {"Code": "X"}}],
                }
            },
        )
        by_operation = {}
        for item in out["items"]:
            by_operation.setdefault(item["Operation"], []).append(item)
        self.assertEqual(by_operation["Add"], [{"Operation": "Add", "Keyword": "a"}])
        self.assertEqual(by_operation["Delete"], [{"Operation": "Delete", "Ids": [7, 8]}])
        self.assertEqual(
            by_operation["Failure"][0]["Keyword"],
            "bad",
        )
        self.assertTrue(out["partial"])
        self.assertEqual(out["failure"], [{"Keyword": "bad", "Error": {"Code": "X"}}])
        self.assertTrue(
            any("Failure" in x for x in out["evidence"]["limitations"])
        )

    def test_keywords_research_deduplicate_official_delete_without_failure(self):
        out = self._call(
            "direct.keywords_research.deduplicate",
            {"Keywords": [{"Keyword": "a"}]},
            {"result": {"Add": [], "Update": [], "Delete": {"Ids": [1]}}},
        )
        self.assertEqual(out["items"], [{"Operation": "Delete", "Ids": [1]}])
        self.assertIsNone(out["failure"])
        self.assertNotIn("partial", out)


class ReportsEndToEndTest(TemporaryDatabaseTest, unittest.TestCase):
    """Сквозной путь submit → get через публичный фасад в live-режиме."""

    CONNECTION_ID = "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071"

    @staticmethod
    def call(name: str, arguments: dict) -> dict:
        from mais_mcp import protocol

        response = protocol.dispatch(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        return response["result"]["structuredContent"]

    def test_submit_then_get_returns_live_rows(self):
        from auth.store import STORE

        STORE._knowledge.clear()
        submit_input = {
            "SelectionCriteria": {"DateFrom": "2026-12-01", "DateTo": "2026-12-02"},
            "FieldNames": ["Date", "Clicks", "Cost"],
            "ReportName": "mais-mcp-test",
            "ReportType": "CAMPAIGN_PERFORMANCE_REPORT",
            "DateRangeType": "CUSTOM_DATE",
            "Format": "TSV",
            "IncludeVAT": "YES",
        }
        try:
            with patch.dict(
                os.environ,
                {
                    "MAIS_MCP_OWNER": "demo-owner",
                    "MAIS_MCP_PROVIDER_BACKEND": "live",
                },
            ):
                with patch("providers.yandex.live._token", return_value=DUMMY):
                    self.call("get_action_knowledge", {"action_id": "direct.reports.submit"})
                    with patch(
                        "urllib.request.urlopen",
                        return_value=FakeResponse(
                            "", status=201, headers={"retryIn": "1"}
                        ),
                    ):
                        submitted = self.call(
                            "execute_action",
                            {
                                "action_id": "direct.reports.submit",
                                "connection_id": self.CONNECTION_ID,
                                "mode": "read",
                                "input": submit_input,
                            },
                        )
                    report_id = submitted["result"]["report_id"]
                    self.assertEqual(submitted["result"]["status"], "running")

                    self.call("get_action_knowledge", {"action_id": "direct.reports.get"})
                    with patch(
                        "urllib.request.urlopen",
                        return_value=FakeResponse(
                            "Date\tClicks\tCost\n2026-12-01\t2\t10\n"
                        ),
                    ):
                        got = self.call(
                            "execute_action",
                            {
                                "action_id": "direct.reports.get",
                                "connection_id": self.CONNECTION_ID,
                                "mode": "read",
                                "input": {"report_id": report_id},
                            },
                        )
        finally:
            STORE._knowledge.clear()

        self.assertNotIn("error", got)
        self.assertEqual(got["result"]["status"], "ready")
        self.assertEqual(got["result"]["rows"][0]["Clicks"], "2")
        self.assertEqual(got["evidence"]["source"], "live://yandex-direct")


class ReportRegistryTest(unittest.TestCase):
    """Локальный реестр report_id ограничен и привязан к аккаунту."""

    def setUp(self):
        import providers.yandex.direct as direct

        self.direct = direct
        direct._REPORTS.clear()

    def tearDown(self):
        self.direct._REPORTS.clear()

    def _submit(self, name: str) -> dict:
        with patch(
            "urllib.request.urlopen",
            return_value=FakeResponse("", status=201, headers={"retryIn": "1"}),
        ):
            return DirectBackend(token=DUMMY).reports_submit({"ReportName": name})

    def test_registry_is_bounded(self):
        with patch.object(self.direct, "REPORTS_MAX_ENTRIES", 3):
            ids = [self._submit(f"r{i}")["report_id"] for i in range(5)]
        self.assertEqual(len(self.direct._REPORTS), 3)
        # Старые записи вытеснены: их report_id больше не находится.
        for report_id in ids[:2]:
            with self.subTest(report_id=report_id):
                with self.assertRaises(ProviderError) as caught:
                    DirectBackend(token=DUMMY).reports_get({"report_id": report_id})
                self.assertEqual(caught.exception.code, "not_found")

    def test_registry_entries_expire(self):
        with patch.object(self.direct, "REPORTS_TTL_SECONDS", 0):
            submitted = self._submit("ttl")
        with self.assertRaises(ProviderError) as caught:
            DirectBackend(token=DUMMY).reports_get({"report_id": submitted["report_id"]})
        self.assertEqual(caught.exception.code, "not_found")

    def test_report_id_is_scoped_to_the_connection_token(self):
        from providers.yandex.live import ACTIVE_TOKEN_REF

        mark = ACTIVE_TOKEN_REF.set("token-a")
        try:
            submitted = self._submit("scope")
        finally:
            ACTIVE_TOKEN_REF.reset(mark)

        # Другое подключение (другой token_ref) не читает чужой report_id.
        mark = ACTIVE_TOKEN_REF.set("token-b")
        try:
            with patch("urllib.request.urlopen") as http, self.assertRaises(ProviderError) as caught:
                DirectBackend(token=DUMMY).reports_get({"report_id": submitted["report_id"]})
        finally:
            ACTIVE_TOKEN_REF.reset(mark)
        http.assert_not_called()
        self.assertEqual(caught.exception.code, "not_found")

        # То же подключение — читает.
        mark = ACTIVE_TOKEN_REF.set("token-a")
        try:
            with patch(
                "urllib.request.urlopen",
                return_value=FakeResponse("Date\tClicks\tCost\n2026-12-01\t1\t2\n"),
            ):
                out = DirectBackend(token=DUMMY).reports_get({"report_id": submitted["report_id"]})
        finally:
            ACTIVE_TOKEN_REF.reset(mark)
        self.assertEqual(out["status"], "ready")
        self.assertEqual(out["rows"][0]["Clicks"], "1")


class UnsupportedReadsTest(unittest.TestCase):
    def test_errors_helper_returns_typed_tool_error(self):
        from mais_mcp.errors import provider_unsupported

        error = provider_unsupported("нет метода", "direct.capabilities.list")
        self.assertEqual(error.code, "provider_unsupported")
        self.assertFalse(error.details["retryable"])
        self.assertEqual(error.details["action_id"], "direct.capabilities.list")

    def test_capabilities_list_is_typed_provider_unsupported(self):
        with self.assertRaises(ProviderError) as caught:
            DirectBackend(token=DUMMY).read("direct.capabilities.list", {})
        self.assertEqual(caught.exception.code, "provider_unsupported")
        self.assertFalse(caught.exception.retryable)
        self.assertIn("action_id", caught.exception.details)

    def test_glossary_is_provider_unsupported_not_empty_success(self):
        with self.assertRaises(ProviderError) as caught:
            DirectBackend(token=DUMMY).read("direct.glossary.get", {})
        self.assertEqual(caught.exception.code, "provider_unsupported")
        self.assertIn("Direct API", caught.exception.message)

    def test_handler_preserves_provider_unsupported_code(self):
        from mais_mcp.handlers import call_provider

        action = {
            "source": "direct",
            "action_id": "direct.session.context",
            "provider": {"method": "generic_read"},
        }
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live"}):
            with self.assertRaises(ToolError) as caught:
                # Подключение обязательно; сам метод отвергается до чтения токена.
                call_provider(action, {}, {"token_ref": "client-token-ref"})
        self.assertEqual(caught.exception.code, "provider_unsupported")
        self.assertFalse(caught.exception.details["retryable"])


class RegistrySyncTest(unittest.TestCase):
    def test_all_catalog_direct_reads_are_registered(self):
        from catalog import loader

        catalog_reads = {
            action_id
            for action_id, action in loader.load_actions().items()
            if action_id.startswith("direct.") and action.get("modes") == ["read"]
        }
        registered = {a for a in ACTION_METHOD if a.startswith("direct.")}
        self.assertEqual(catalog_reads, registered)

    def test_every_supported_direct_read_is_in_both_maps(self):
        for action_id, (service, _collection) in READ_SERVICES.items():
            with self.subTest(action_id=action_id):
                self.assertEqual(method_for(action_id), service)
        for action_id, service in ACTION_METHOD.items():
            if not action_id.startswith("direct."):
                continue
            self.assertIn(action_id, READ_SERVICES.keys() | UNSUPPORTED_READS.keys())
            if action_id in UNSUPPORTED_READS:
                self.assertEqual(service, "unsupported")


if __name__ == "__main__":
    unittest.main()
