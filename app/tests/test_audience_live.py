"""Яндекс Аудитории live: сегменты и аккаунты без сети.

`urllib.request.urlopen` подменяется фейковым ответом. Токен проверяется только
на факт передачи в OAuth-заголовке и на отсутствие в публичном ответе.
"""

from __future__ import annotations

import io
import json
import unittest
import urllib.error
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from providers.base import ConnectionContext
from providers.yandex.audience import SEGMENT_FIELDS, AudienceBackend
from providers.yandex.common import ProviderError

DUMMY = "dummy-audience-token-not-a-secret"
BASE = "https://api-audience.yandex.ru"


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


SEGMENTS = {
    "segments": [
        {
            "type": "uploading",
            "id": 7,
            "name": "crm",
            "status": "processed",
            "create_time": "2026-12-01T00:00:00Z",
            "owner": "analytics.mais",
            "hashed": True,
            "used_hashing_alg": "SHA256",
            "content_type": "crm",
        },
        {
            "type": "geo",
            "id": 8,
            "name": "msk",
            "status": "processed",
            "create_time": "2026-12-01T00:00:00Z",
            "owner": "analytics.mais",
            "geo_segment_type": "last",
            "times_quantity": 2,
            "period_length": 30,
            "polygons": [{"points": [{"latitude": 1.0, "longitude": 2.0}] * 4}],
        },
    ]
}


class SegmentsListTest(unittest.TestCase):
    def test_url_oauth_and_whitelisted_fields(self):
        with patch("urllib.request.urlopen", return_value=_json(SEGMENTS)) as call:
            out = AudienceBackend(token=DUMMY).read(
                "audience.segments.list", {"limit": 2, "offset": 0}
            )

        request = call.call_args.args[0]
        parsed = urlparse(request.full_url)
        self.assertEqual(parsed.scheme + "://" + parsed.netloc + parsed.path,
                         BASE + "/v1/management/segments")
        self.assertEqual(request.get_header("Authorization"), "OAuth " + DUMMY)
        self.assertEqual(_query(request), {"limit": ["2"], "offset": ["0"]})

        self.assertEqual(out["items"][0], {
            "type": "uploading",
            "id": 7,
            "name": "crm",
            "status": "processed",
            "create_time": "2026-12-01T00:00:00Z",
            "owner": "analytics.mais",
            "hashed": True,
            "used_hashing_alg": "SHA256",
            "content_type": "crm",
        })
        # Тяжёлые вложенные данные и поля вне белого списка отброшены.
        self.assertTrue(set(out["items"][1]) <= set(SEGMENT_FIELDS))
        self.assertNotIn("polygons", out["items"][1])
        self.assertNotIn("geo_segment_type", out["items"][1])

        self.assertEqual(out["total"], 2)
        self.assertEqual(out["next_offset"], 2)
        self.assertEqual(out["evidence"]["source"], "live://yandex-audience")
        self.assertEqual(out["evidence"]["locator"], "audience:audience.segments.list")
        self.assertEqual(out["evidence"]["authority"], "observed-response")
        self.assertTrue(
            any("API не отдаёт общее число" in item for item in out["evidence"]["limitations"])
        )
        self.assertNotIn(DUMMY, json.dumps(out, ensure_ascii=False))

    def test_default_pagination_is_limit_100_offset_0(self):
        with patch("urllib.request.urlopen", return_value=_json({"segments": []})) as call:
            out = AudienceBackend(token=DUMMY).read("audience.segments.list", {})

        self.assertEqual(_query(call.call_args.args[0]), {"limit": ["100"], "offset": ["0"]})
        self.assertEqual(out["items"], [])
        self.assertEqual(out["total"], 0)
        self.assertIsNone(out["next_offset"])

    def test_offset_echo_and_next_offset(self):
        page = {"segments": [SEGMENTS["segments"][0]]}
        with patch("urllib.request.urlopen", return_value=_json(page)) as call:
            out = AudienceBackend(token=DUMMY).read(
                "audience.segments.list", {"limit": 1, "offset": 5}
            )
        self.assertEqual(_query(call.call_args.args[0]), {"limit": ["1"], "offset": ["5"]})
        self.assertEqual(out["total"], 1)
        self.assertEqual(out["next_offset"], 6)

    def test_short_page_has_no_next_offset(self):
        with patch("urllib.request.urlopen", return_value=_json(SEGMENTS)):
            out = AudienceBackend(token=DUMMY).read(
                "audience.segments.list", {"limit": 10, "offset": 0}
            )
        self.assertEqual(out["total"], 2)
        self.assertIsNone(out["next_offset"])

    def test_pixel_is_optional_filter(self):
        with patch("urllib.request.urlopen", return_value=_json({"segments": []})) as call:
            AudienceBackend(token=DUMMY).read(
                "audience.segments.list", {"limit": 10, "offset": 0, "pixel": 321}
            )
        self.assertEqual(_query(call.call_args.args[0])["pixel"], ["321"])

        with patch("urllib.request.urlopen", return_value=_json({"segments": []})) as call:
            AudienceBackend(token=DUMMY).read("audience.segments.list", {"pixel": None})
        self.assertNotIn("pixel", _query(call.call_args.args[0]))


class AccountsListTest(unittest.TestCase):
    def test_accounts_whitelist_and_endpoint(self):
        payload = {
            "accounts": [
                {"user_login": "client", "perm": "view",
                 "created_at": "2026-01-01T00:00:00Z", "unexpected": "x"},
                {"user_login": "agency", "perm": "edit",
                 "created_at": "2026-02-01T00:00:00Z"},
            ]
        }
        with patch("urllib.request.urlopen", return_value=_json(payload)) as call:
            out = AudienceBackend(token=DUMMY).read("audience.accounts.list", {})

        request = call.call_args.args[0]
        self.assertEqual(request.full_url, BASE + "/v1/management/accounts")
        self.assertEqual(request.get_header("Authorization"), "OAuth " + DUMMY)
        self.assertEqual(out["items"], [
            {"user_login": "client", "perm": "view", "created_at": "2026-01-01T00:00:00Z"},
            {"user_login": "agency", "perm": "edit", "created_at": "2026-02-01T00:00:00Z"},
        ])
        self.assertEqual(out["evidence"]["source"], "live://yandex-audience")
        self.assertEqual(out["evidence"]["locator"], "audience:audience.accounts.list")
        self.assertNotIn(DUMMY, json.dumps(out, ensure_ascii=False))


class ErrorMappingTest(unittest.TestCase):
    CASES = (
        (401, "reauth_required", False),
        (403, "forbidden", False),
        (404, "not_found", False),
        (429, "quota_exceeded", True),
        (500, "provider_error", True),
        (502, "provider_error", True),
        (503, "provider_error", True),
    )

    def test_http_statuses_map_to_contract_codes(self):
        for status, expected, retryable in self.CASES:
            with self.subTest(status=status):
                error = urllib.error.HTTPError(
                    BASE + "/v1/management/segments",
                    status,
                    "error",
                    {"Retry-After": "7"} if status == 429 else {},
                    io.BytesIO(b'{"message": "provider said no"}'),
                )
                with patch("urllib.request.urlopen", side_effect=error):
                    with self.assertRaises(ProviderError) as caught:
                        AudienceBackend(token=DUMMY).read(
                            "audience.segments.list", {"limit": 10, "offset": 0}
                        )
                self.assertEqual(caught.exception.code, expected)
                self.assertEqual(caught.exception.retryable, retryable)
                self.assertEqual(caught.exception.status, status)
                self.assertNotIn(DUMMY, caught.exception.message)
                if status == 429:
                    self.assertEqual(caught.exception.details["retry_after"], 7)


class InputValidationTest(unittest.TestCase):
    def test_bounds_are_rejected_before_network(self):
        cases = (
            {"limit": 0},
            {"limit": 10001},
            {"limit": True},
            {"limit": "10"},
            {"offset": -1},
            {"offset": True},
            {"pixel": 0},
        )
        with patch("urllib.request.urlopen", side_effect=AssertionError("network call")):
            for arguments in cases:
                with self.subTest(arguments=arguments):
                    with self.assertRaises(ProviderError) as caught:
                        AudienceBackend(token=DUMMY).read(
                            "audience.segments.list", arguments
                        )
                    self.assertEqual(caught.exception.code, "invalid_input")
                    self.assertFalse(caught.exception.retryable)
                    self.assertEqual(caught.exception.request_state, "not_sent")

    def test_unexpected_response_shape_is_provider_error(self):
        for payload in ({}, {"segments": "nope"}, {"unexpected": []}):
            with self.subTest(payload=payload):
                with patch("urllib.request.urlopen", return_value=_json(payload)):
                    with self.assertRaises(ProviderError) as caught:
                        AudienceBackend(token=DUMMY).read("audience.segments.list", {})
                self.assertEqual(caught.exception.code, "provider_error")
                self.assertFalse(caught.exception.retryable)


class DispatchTest(unittest.TestCase):
    def test_read_dispatches_both_catalog_actions(self):
        with patch.object(
            AudienceBackend, "segments_list", return_value={"items": []}
        ) as segments, patch.object(
            AudienceBackend, "accounts_list", return_value={"items": []}
        ) as accounts:
            backend = AudienceBackend(token=DUMMY)
            self.assertEqual(backend.read("audience.segments.list", {}), {"items": []})
            self.assertEqual(backend.read("audience.accounts.list", {}), {"items": []})
        segments.assert_called_once_with({}, context=None)
        accounts.assert_called_once_with({}, context=None)

    def test_read_unknown_action_is_key_error(self):
        with self.assertRaises(KeyError):
            AudienceBackend(token=DUMMY).read("audience.unknown.action", {})


class ContextPriorityTest(unittest.TestCase):
    def test_explicit_context_beats_contextvars(self):
        from providers.yandex.live import ACTIVE_TOKEN_REF

        context = ConnectionContext(source="audience", token_ref="explicit-audience-ref")
        mark = ACTIVE_TOKEN_REF.set("ambient-audience-ref")
        try:
            with patch(
                "providers.yandex.live._token", return_value=DUMMY
            ) as token, patch(
                "urllib.request.urlopen", return_value=_json({"segments": []})
            ) as call:
                AudienceBackend().read(
                    "audience.segments.list", {}, context=context
                )
            token.assert_called_once_with("explicit-audience-ref")
            self.assertEqual(call.call_args.args[0].get_header("Authorization"),
                             "OAuth " + DUMMY)
        finally:
            ACTIVE_TOKEN_REF.reset(mark)

    def test_falls_back_to_contextvars_without_context(self):
        from providers.yandex.live import ACTIVE_TOKEN_REF

        mark = ACTIVE_TOKEN_REF.set("ambient-audience-ref")
        try:
            with patch(
                "providers.yandex.live._token", return_value=DUMMY
            ) as token, patch(
                "urllib.request.urlopen", return_value=_json({"segments": []})
            ):
                AudienceBackend().read("audience.segments.list", {})
            token.assert_called_once_with("ambient-audience-ref")
        finally:
            ACTIVE_TOKEN_REF.reset(mark)

    def test_explicit_constructor_token_beats_contextvars(self):
        from providers.yandex.live import ACTIVE_TOKEN_REF

        mark = ACTIVE_TOKEN_REF.set("ambient-audience-ref")
        try:
            with patch(
                "providers.yandex.live._token", side_effect=AssertionError("secret read")
            ), patch(
                "urllib.request.urlopen", return_value=_json({"segments": []})
            ) as call:
                AudienceBackend(token=DUMMY).read("audience.segments.list", {})
            self.assertEqual(call.call_args.args[0].get_header("Authorization"),
                             "OAuth " + DUMMY)
        finally:
            ACTIVE_TOKEN_REF.reset(mark)


if __name__ == "__main__":
    unittest.main()
