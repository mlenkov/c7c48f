"""Wordstat live: дерево регионов, распределение, динамика и честные заглушки."""

from __future__ import annotations

import io
import json
import os
import unittest
import urllib.error
from unittest.mock import patch

from providers.yandex.common import ProviderError
from providers.yandex.wordstat import WordstatBackend, flatten_regions

DUMMY = "dummy-api-key-not-a-secret"


class FakeResponse:
    def __init__(self, payload: str):
        self._payload = payload.encode("utf-8")

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FlattenRegionsTest(unittest.TestCase):
    def test_flattens_nested_children(self):
        payload = {
            "regions": [
                {
                    "id": "1",
                    "label": "Россия",
                    "children": [
                        {"id": "213", "label": "Москва", "children": []},
                    ],
                },
            ]
        }
        out = flatten_regions(payload)
        self.assertEqual(out["213"]["name"], "Москва")
        self.assertEqual(out["213"]["path"], ["Россия", "Москва"])
        self.assertEqual(out["1"]["path"], ["Россия"])

    def test_deep_children_keep_full_path(self):
        payload = {
            "regions": [
                {
                    "id": "1",
                    "label": "Россия",
                    "children": [
                        {
                            "id": "3",
                            "label": "Центр",
                            "children": [
                                {"id": "213", "label": "Москва"},
                            ],
                        },
                    ],
                },
            ]
        }
        out = flatten_regions(payload)
        self.assertEqual(out["213"]["path"], ["Россия", "Центр", "Москва"])

    def test_missing_children_is_not_an_error(self):
        out = flatten_regions({"regions": [{"id": "1", "label": "Россия"}]})
        self.assertEqual(out, {"1": {"name": "Россия", "path": ["Россия"]}})


class RegionsTreeTest(unittest.TestCase):
    def test_posts_folder_and_api_key_and_flattens_response(self):
        payload = {
            "regions": [
                {
                    "id": "1",
                    "label": "Россия",
                    "children": [
                        {"id": "213", "label": "Москва", "children": []},
                    ],
                },
            ]
        }
        with patch.dict(os.environ, {"YANDEX_FOLDER_ID": "folder-1"}, clear=False), \
                patch("providers.yandex.wordstat._api_key", return_value=DUMMY), \
                patch("urllib.request.urlopen", return_value=FakeResponse(json.dumps(payload))) as call:
            out = WordstatBackend().regions_tree({})

        req = call.call_args.args[0]
        self.assertEqual(
            req.full_url,
            "https://searchapi.api.cloud.yandex.net/v2/wordstat/getRegionsTree",
        )
        self.assertEqual(req.get_header("Authorization"), "Api-Key " + DUMMY)
        self.assertEqual(json.loads(req.data), {"folderId": "folder-1"})
        self.assertEqual(out["regions"]["213"]["name"], "Москва")
        self.assertEqual(out["regions"]["213"]["path"], ["Россия", "Москва"])
        self.assertEqual(out["evidence"]["authority"], "observed-response")
        self.assertNotIn(DUMMY, json.dumps(out, ensure_ascii=False))

    def test_requires_folder(self):
        with patch.dict(os.environ, {"YANDEX_FOLDER_ID": ""}, clear=False), \
                patch("providers.yandex.wordstat._folder_id", return_value=""), \
                patch("providers.yandex.wordstat._api_key", return_value=DUMMY), \
                patch("urllib.request.urlopen", side_effect=AssertionError("network call")):
            with self.assertRaises(ProviderError) as caught:
                WordstatBackend().regions_tree({})
        self.assertEqual(caught.exception.code, "provider_unavailable")
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(caught.exception.request_state, "not_sent")
        self.assertEqual(caught.exception.stage, "validation")

    def test_requires_api_key(self):
        with patch.dict(os.environ, {"YANDEX_FOLDER_ID": "folder-1"}, clear=False), \
                patch("providers.yandex.wordstat._api_key", return_value=""), \
                patch("urllib.request.urlopen", side_effect=AssertionError("network call")):
            with self.assertRaises(ProviderError) as caught:
                WordstatBackend().regions_tree({})
        self.assertEqual(caught.exception.code, "provider_unavailable")
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(caught.exception.request_state, "not_sent")
        self.assertEqual(caught.exception.stage, "validation")


class LiveDelegationTest(unittest.TestCase):
    NESTED = {
        "regions": [
            {
                "id": "1",
                "label": "Россия",
                "children": [
                    {"id": "213", "label": "Москва", "children": []},
                    {"id": "216", "label": "Зеленоград", "children": []},
                ],
            },
        ]
    }

    def test_regions_tree_get_delegates_to_wordstat_backend(self):
        from providers.yandex.live import LiveBackend

        with patch.dict(os.environ, {"YANDEX_FOLDER_ID": "folder-1"}, clear=False), \
                patch("providers.yandex.wordstat._api_key", return_value=DUMMY), \
                patch("urllib.request.urlopen", return_value=FakeResponse(json.dumps(self.NESTED))):
            out = LiveBackend().regions_tree_get({})

        self.assertEqual(out["regions"]["213"]["path"], ["Россия", "Москва"])
        self.assertEqual(out["evidence"]["locator"], "wordstat.regions.tree")

    def test_regions_resolve_uses_flattened_tree(self):
        from providers.yandex.live import LiveBackend

        with patch.dict(os.environ, {"YANDEX_FOLDER_ID": "folder-1"}, clear=False), \
                patch("providers.yandex.wordstat._api_key", return_value=DUMMY), \
                patch("urllib.request.urlopen", return_value=FakeResponse(json.dumps(self.NESTED))):
            out = LiveBackend().regions_resolve({"name": "зелен"})

        self.assertEqual(
            out["regions"],
            [{"region_id": "216", "name": "Зеленоград", "path": ["Россия", "Зеленоград"]}],
        )
        self.assertEqual(out["evidence"]["locator"], "wordstat.regions.resolve")


class RegionsDistributionLiveTest(unittest.TestCase):
    def _run(self, arguments: dict, payload: dict):
        with patch.dict(os.environ, {"YANDEX_FOLDER_ID": "folder-1"}, clear=False), \
                patch("providers.yandex.wordstat._api_key", return_value=DUMMY), \
                patch("urllib.request.urlopen", return_value=FakeResponse(json.dumps(payload))) as call:
            out = WordstatBackend().regions_distribution(arguments)
        return out, call

    def test_official_results_map_count_share_affinity_and_usage(self):
        out, call = self._run(
            {"phrase": "доставка цветов", "region": "regions", "devices": ["phone"]},
            {"results": [{"region": "213", "count": "235", "share": 0.01, "affinityIndex": 120.4}]},
        )

        req = call.call_args.args[0]
        self.assertEqual(
            req.full_url,
            "https://searchapi.api.cloud.yandex.net/v2/wordstat/regions",
        )
        self.assertEqual(req.get_header("Authorization"), "Api-Key " + DUMMY)
        body = json.loads(req.data)
        self.assertEqual(body["phrase"], "доставка цветов")
        self.assertEqual(body["region"], "REGION_REGIONS")
        self.assertEqual(body["devices"], ["DEVICE_PHONE"])
        self.assertEqual(body["folderId"], "folder-1")

        item = out["items"][0]
        self.assertEqual(item["region_id"], "213")
        self.assertEqual(item["count"], 235)
        self.assertGreater(item["share"], 0)
        self.assertAlmostEqual(item["affinity_index"], 120.4)
        self.assertEqual(out["usage"]["units"], 1)
        self.assertAlmostEqual(out["usage"]["cost_rub"], 0.05)
        self.assertIsNone(out["usage"]["free_units_left"])
        self.assertEqual(out["evidence"]["authority"], "observed-response")
        self.assertNotIn(DUMMY, json.dumps(out, ensure_ascii=False))

    def test_single_object_response_is_wrapped_for_compat(self):
        out, _ = self._run(
            {"phrase": "x", "region": "regions"},
            {"region": "213", "count": "235", "share": 0.01, "affinityIndex": 120.4},
        )
        self.assertEqual(out["items"][0]["count"], 235)
        self.assertGreater(out["items"][0]["share"], 0)

    def test_read_routes_distribution(self):
        with patch.dict(os.environ, {"YANDEX_FOLDER_ID": "folder-1"}, clear=False), \
                patch("providers.yandex.wordstat._api_key", return_value=DUMMY), \
                patch("urllib.request.urlopen", return_value=FakeResponse('{"results": []}')):
            out = WordstatBackend().read(
                "wordstat.regions.distribution.get",
                {"phrase": "x", "region": "cities"},
            )
        self.assertEqual(out["evidence"]["locator"], "wordstat.regions.distribution.get")


class DynamicsLiveTest(unittest.TestCase):
    def test_maps_official_period_enums_dates_and_rows(self):
        payload = {
            "results": [
                {"date": "2026-01-01T00:00:00Z", "count": "1200", "share": 0.02},
                {"date": "2026-02-01T00:00:00Z", "count": "1500", "share": 0.025},
            ]
        }
        arguments = {
            "phrase": "контекстная реклама",
            "period": "monthly",
            "from_date": "2026-01-01",
            "to_date": "2026-02-28",
            "regions": [213],
            "devices": ["desktop"],
        }
        with patch.dict(os.environ, {"YANDEX_FOLDER_ID": "folder-1"}, clear=False), \
                patch("providers.yandex.wordstat._api_key", return_value=DUMMY), \
                patch("urllib.request.urlopen", return_value=FakeResponse(json.dumps(payload))) as call:
            out = WordstatBackend().read("wordstat.dynamics.get", arguments)

        req = call.call_args.args[0]
        self.assertEqual(
            req.full_url,
            "https://searchapi.api.cloud.yandex.net/v2/wordstat/dynamics",
        )
        body = json.loads(req.data)
        self.assertEqual(body["period"], "PERIOD_MONTHLY")
        self.assertEqual(body["fromDate"], "2026-01-01T00:00:00Z")
        self.assertEqual(body["toDate"], "2026-02-28T00:00:00Z")
        self.assertEqual(body["regions"], ["213"])
        self.assertEqual(body["devices"], ["DEVICE_DESKTOP"])
        self.assertEqual(body["folderId"], "folder-1")

        self.assertEqual(out["rows"][0], {
            "period": "2026-01-01T00:00:00Z",
            "value": 1200,
            "share": 0.02,
        })
        self.assertEqual(out["rows"][1]["value"], 1500)
        self.assertAlmostEqual(out["usage"]["cost_rub"], 0.02)
        self.assertIsNone(out["usage"]["free_units_left"])
        self.assertEqual(out["evidence"]["locator"], "wordstat.dynamics.get")

    def test_to_date_is_optional(self):
        with patch.dict(os.environ, {"YANDEX_FOLDER_ID": "folder-1"}, clear=False), \
                patch("providers.yandex.wordstat._api_key", return_value=DUMMY), \
                patch("urllib.request.urlopen", return_value=FakeResponse('{"results": []}')) as call:
            WordstatBackend().dynamics(
                {"phrase": "x", "period": "weekly", "from_date": "2026-01-01"}
            )
        body = json.loads(call.call_args.args[0].data)
        self.assertNotIn("toDate", body)


class ResponseShapeTest(unittest.TestCase):
    CASES = [
        ("wordstat.regions.distribution.get", {"phrase": "x"}, "items"),
        (
            "wordstat.dynamics.get",
            {"phrase": "x", "period": "monthly", "from_date": "2026-01-01"},
            "rows",
        ),
    ]

    def test_legitimate_empty_shapes_are_empty_success(self):
        for action_id, arguments, key in self.CASES:
            for payload in ({}, {"results": []}):
                with self.subTest(action_id=action_id, payload=payload):
                    with patch.dict(os.environ, {"YANDEX_FOLDER_ID": "folder-1"}, clear=False), \
                            patch("providers.yandex.wordstat._api_key", return_value=DUMMY), \
                            patch(
                                "urllib.request.urlopen",
                                return_value=FakeResponse(json.dumps(payload)),
                            ):
                        out = WordstatBackend().read(action_id, arguments)
                    self.assertEqual(out[key], [])
                    self.assertFalse(out["partial"])
                    self.assertEqual(out["evidence"]["authority"], "observed-response")

    def test_unknown_non_empty_shape_is_provider_error(self):
        payload = {"unexpected": [{"value": 1}]}
        for action_id, arguments, _key in self.CASES:
            with self.subTest(action_id=action_id):
                with patch.dict(os.environ, {"YANDEX_FOLDER_ID": "folder-1"}, clear=False), \
                        patch("providers.yandex.wordstat._api_key", return_value=DUMMY), \
                        patch(
                            "urllib.request.urlopen",
                            return_value=FakeResponse(json.dumps(payload)),
                        ):
                    with self.assertRaises(ProviderError) as caught:
                        WordstatBackend().read(action_id, arguments)
                self.assertEqual(caught.exception.code, "provider_error")
                self.assertFalse(caught.exception.retryable)
                self.assertEqual(caught.exception.request_state, "sent")
                self.assertEqual(caught.exception.stage, "provider")


class SemanticsUnsupportedTest(unittest.TestCase):
    def test_semantics_actions_are_typed_provider_unsupported(self):
        actions = [
            "wordstat.semantics.submit",
            "wordstat.semantics.get",
            "wordstat.semantics.rows.get",
            "wordstat.semantics.download_url",
        ]
        with patch("urllib.request.urlopen", side_effect=AssertionError("network call")):
            for action_id in actions:
                with self.subTest(action_id=action_id):
                    with self.assertRaises(ProviderError) as caught:
                        WordstatBackend().read(action_id, {})
                    self.assertEqual(caught.exception.code, "provider_unsupported")
                    self.assertFalse(caught.exception.retryable)
                    self.assertEqual(caught.exception.details["action_id"], action_id)
                    self.assertIn("wordstat.top_requests.get", caught.exception.message)
                    self.assertIn("asynchronous", caught.exception.message)


class LocalReferenceTest(unittest.TestCase):
    def test_static_actions_are_labelled_local_reference(self):
        cases = [
            ("wordstat.capabilities.list", {}),
            ("wordstat.glossary.get", {"limit": 10, "offset": 0}),
            ("wordstat.session.context", {"connectionOffset": 0}),
        ]
        with patch("urllib.request.urlopen", side_effect=AssertionError("network call")):
            for action_id, arguments in cases:
                with self.subTest(action_id=action_id):
                    out = WordstatBackend().read(action_id, arguments)
                    self.assertEqual(out["evidence"]["authority"], "local-reference")
                    self.assertTrue(out["evidence"]["source"].startswith("local://"))
                    self.assertTrue(out["evidence"]["limitations"])


class QuotaMappingTest(unittest.TestCase):
    def test_429_is_quota_exceeded_with_retry_after(self):
        error = urllib.error.HTTPError(
            "https://searchapi.api.cloud.yandex.net/v2/wordstat/regions",
            429,
            "Too Many Requests",
            {"Retry-After": "7"},
            io.BytesIO(b'{"message": "quota"}'),
        )
        with patch.dict(os.environ, {"YANDEX_FOLDER_ID": "folder-1"}, clear=False), \
                patch("providers.yandex.wordstat._api_key", return_value=DUMMY), \
                patch("urllib.request.urlopen", side_effect=error):
            with self.assertRaises(ProviderError) as caught:
                WordstatBackend().regions_distribution({"phrase": "x"})
        self.assertEqual(caught.exception.code, "quota_exceeded")
        self.assertTrue(caught.exception.retryable)
        self.assertEqual(caught.exception.details["retry_after"], 7)


class HandlerRoutingLiveTest(unittest.TestCase):
    ACTION = {
        "source": "wordstat",
        "action_id": "wordstat.dynamics.get",
        "provider": {"method": "dynamics_get"},
    }

    def test_official_action_uses_cloud_even_when_xmlriver_selected(self):
        from mais_mcp.handlers import call_provider

        with patch.dict(
            os.environ,
            {
                "MAIS_MCP_PROVIDER_BACKEND": "live",
                "YANDEX_FOLDER_ID": "folder-1",
                "MAIS_MCP_WORDSTAT_BACKEND": "xmlriver",
            },
            clear=False,
        ), patch("providers.yandex.wordstat._api_key", return_value=DUMMY), \
                patch("urllib.request.urlopen", return_value=FakeResponse('{"results": []}')):
            out = call_provider(self.ACTION, {
                "phrase": "x", "period": "monthly", "from_date": "2026-01-01",
            })

        self.assertEqual(out["evidence"]["source"], "live://yandex-api")
        self.assertEqual(out["evidence"]["locator"], "wordstat.dynamics.get")

    def test_handler_preserves_provider_unsupported_for_semantics(self):
        from mais_mcp.errors import ToolError
        from mais_mcp.handlers import call_provider

        action = {
            "source": "wordstat",
            "action_id": "wordstat.semantics.submit",
            "provider": {"method": "semantics_submit"},
        }
        with patch.dict(
            os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live"}, clear=False
        ), patch("urllib.request.urlopen", side_effect=AssertionError("network call")):
            with self.assertRaises(ToolError) as caught:
                call_provider(action, {"phrases": ["x"]})
        self.assertEqual(caught.exception.code, "provider_unsupported")
        self.assertFalse(caught.exception.details["retryable"])


class RegistryTest(unittest.TestCase):
    def test_official_actions_are_registered_and_xmlriver_is_separate(self):
        from providers.registry import ACTION_METHOD, backend_for, method_for

        official = [
            "wordstat.regions.tree.get",
            "wordstat.regions.resolve",
            "wordstat.regions.distribution.get",
            "wordstat.dynamics.get",
            "wordstat.glossary.get",
            "wordstat.capabilities.list",
            "wordstat.session.context",
            "wordstat.semantics.submit",
            "wordstat.semantics.get",
            "wordstat.semantics.rows.get",
            "wordstat.semantics.download_url",
        ]
        for action_id in official:
            with self.subTest(action_id=action_id):
                self.assertEqual(method_for(action_id), "read")

        self.assertIsInstance(backend_for("wordstat"), WordstatBackend)
        self.assertNotIn("wordstat.xmlriver.dynamics.get", ACTION_METHOD)
        self.assertNotIn("wordstat.xmlriver.top_requests.get", ACTION_METHOD)

class FolderFromSecretStoreTest(unittest.TestCase):
    """folder_id лежит в том же зашифрованном файле, что и API-ключ."""

    def test_folder_falls_back_to_encrypted_store(self):
        payload = {"regions": []}
        def secret(ref, name):
            return "folder-from-store" if name == "folder_id" else DUMMY

        with patch.dict(os.environ, {"YANDEX_FOLDER_ID": ""}, clear=False), \
                patch("providers.yandex.wordstat._secret_value", side_effect=secret), \
                patch("providers.yandex.wordstat._api_key", return_value=DUMMY), \
                patch("urllib.request.urlopen", return_value=FakeResponse(json.dumps(payload))) as call:
            WordstatBackend().regions_tree({})

        self.assertEqual(json.loads(call.call_args.args[0].data),
                         {"folderId": "folder-from-store"})


class ForbiddenMappingTest(unittest.TestCase):
    """403 Cloud (нет платёжного аккаунта/роли) — предсказуемая ошибка."""

    def _http_403(self):
        import io
        import urllib.error

        body = b'{"code":7,"message":"Permission denied"}'
        return urllib.error.HTTPError(
            "https://searchapi.api.cloud.yandex.net/v2/wordstat/getRegionsTree",
            403, "Forbidden", {}, io.BytesIO(body),
        )

    def test_403_is_provider_forbidden_with_remediation(self):
        with patch.dict(os.environ, {"YANDEX_FOLDER_ID": "folder-1"}, clear=False), \
                patch("providers.yandex.wordstat._api_key", return_value=DUMMY), \
                patch("urllib.request.urlopen", side_effect=self._http_403()):
            with self.assertRaises(ProviderError) as caught:
                WordstatBackend().regions_tree({})

        err = caught.exception
        self.assertEqual(err.code, "provider_forbidden")
        self.assertFalse(err.retryable)
        self.assertEqual(err.details.get("provider"), "yandex-cloud")
        self.assertIn("платёжн", err.details.get("remediation", "").lower())
        self.assertNotIn(DUMMY, json.dumps(err.details, ensure_ascii=False))

class TopRequestsLiveTest(unittest.TestCase):
    """GetTop: одна фраза на запрос, строки-счётчики — int, ассоциации ≤ 20."""

    PAYLOAD = {
        "results": [
            {"phrase": "тротуарная плитка", "count": "277770"},
            {"phrase": "тротуарная плитка купить", "count": "1200"},
        ],
        "associations": [{"phrase": "брусчатка", "count": "540"}],
        "totalCount": "279510",
    }

    def test_posts_wire_format_and_maps_rows(self):
        with patch.dict(os.environ, {"YANDEX_FOLDER_ID": "folder-1"}, clear=False), \
                patch("providers.yandex.wordstat._api_key", return_value=DUMMY), \
                patch("urllib.request.urlopen",
                      return_value=FakeResponse(json.dumps(self.PAYLOAD))) as call:
            out = WordstatBackend().top_requests({
                "phrase": "тротуарная плитка", "regions": [213],
                "devices": ["desktop"], "num_phrases": 50,
            })

        req = call.call_args.args[0]
        self.assertEqual(
            req.full_url,
            "https://searchapi.api.cloud.yandex.net/v2/wordstat/topRequests",
        )
        body = json.loads(req.data)
        self.assertEqual(body["phrase"], "тротуарная плитка")
        self.assertEqual(body["numPhrases"], "50")
        self.assertEqual(body["regions"], ["213"])
        self.assertEqual(body["devices"], ["DEVICE_DESKTOP"])
        self.assertEqual(out["rows"][0], {"phrase": "тротуарная плитка", "count": 277770})
        self.assertEqual(out["associations"], [{"phrase": "брусчатка", "count": 540}])
        self.assertEqual(out["total_count"], 279510)
        self.assertEqual(out["usage"]["cost_rub"], 0.02)
        self.assertEqual(out["content_trust"], "untrusted")
        self.assertNotIn(DUMMY, json.dumps(out, ensure_ascii=False))

    def test_read_routes_top_requests(self):
        with patch.dict(os.environ, {"YANDEX_FOLDER_ID": "folder-1"}, clear=False), \
                patch("providers.yandex.wordstat._api_key", return_value=DUMMY), \
                patch("urllib.request.urlopen",
                      return_value=FakeResponse(json.dumps(self.PAYLOAD))):
            out = WordstatBackend().read("wordstat.top_requests.get",
                                         {"phrase": "плитка"})
        self.assertEqual(out["rows"][0]["count"], 277770)


class TopRequestsFixtureTest(unittest.TestCase):
    def test_fixture_returns_deterministic_rows(self):
        from providers.yandex.fixture import METHODS

        out = METHODS["top_requests"]({"phrase": "плитка", "num_phrases": 2})
        self.assertEqual(len(out["rows"]), 2)
        self.assertEqual(out["rows"][0]["phrase"], "плитка")
        self.assertEqual(out["content_trust"], "untrusted")

class EmptyTopResponseTest(unittest.TestCase):
    """Ответ без `results` (только totalCount) — пустой результат, не ошибка."""

    def test_metadata_only_payload_is_empty_rows(self):
        payload = {"totalCount": "13"}
        with patch.dict(os.environ, {"YANDEX_FOLDER_ID": "folder-1"}, clear=False), \
                patch("providers.yandex.wordstat._api_key", return_value=DUMMY), \
                patch("urllib.request.urlopen",
                      return_value=FakeResponse(json.dumps(payload))):
            out = WordstatBackend().top_requests({"phrase": "тест квота 1"})
        self.assertEqual(out["rows"], [])
        self.assertEqual(out["total_count"], 13)

    def test_empty_object_is_empty_rows(self):
        with patch.dict(os.environ, {"YANDEX_FOLDER_ID": "folder-1"}, clear=False), \
                patch("providers.yandex.wordstat._api_key", return_value=DUMMY), \
                patch("urllib.request.urlopen", return_value=FakeResponse("{}")):
            out = WordstatBackend().top_requests({"phrase": "asdfqwer"})
        self.assertEqual(out["rows"], [])


class RateLimiterTest(unittest.TestCase):
    """Не больше 10 запросов в секунду на процесс (квота Cloud — 10 rps)."""

    def test_sixth_call_waits(self):
        from providers.yandex import wordstat

        now = [0.0]
        sleeps = []

        def clock():
            return now[0]

        def fake_sleep(seconds):
            sleeps.append(seconds)
            now[0] += seconds

        bucket = wordstat._TokenBucket(rate=5, capacity=5, clock=clock, sleep=fake_sleep)
        for _ in range(5):
            bucket.acquire()
        self.assertEqual(sleeps, [])
        bucket.acquire()
        self.assertEqual(len(sleeps), 1)
        self.assertAlmostEqual(sleeps[0], 0.2, places=3)

    def test_twenty_calls_respect_five_rps(self):
        from providers.yandex import wordstat

        now = [0.0]
        def fake_sleep(seconds):
            now[0] += seconds
        bucket = wordstat._TokenBucket(rate=5, capacity=5, clock=lambda: now[0], sleep=fake_sleep)
        for _ in range(20):
            bucket.acquire()
        self.assertAlmostEqual(now[0], 3.0, places=2)


if __name__ == "__main__":
    unittest.main()
