"""Callibri live: read/pagination/sites без сети.

`urllib.request.urlopen` подменяется фейковым ответом. Токен проверяется только
на факт передачи в query и на отсутствие в публичном ответе.
"""

from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from auth.store import STORE
from mcp import protocol
from tests.db_isolation import TemporaryDatabaseTest
from providers.base import ConnectionContext
from providers.callibri.live import (
    ACTIVE_SITE_ID,
    ACTIVE_TOKEN_REF,
    ACTIVE_USER_EMAIL,
    CallibriBackend,
)
from providers.registry import backend_for, method_for
from providers.yandex.common import ProviderError, ProviderUnavailable

DUMMY = "dummy-callibri-token-not-a-secret"
CONNECTION_ID = "d4e5f6a7-b8c9-4d0e-9f1a-2b3c4d5e6f70"
PERIOD = {"date_from": "2026-12-01", "date_to": "2026-12-02"}


class FakeResponse:
    def __init__(self, payload: str = "", *, status: int = 200):
        self._payload = payload.encode("utf-8")
        self.status = status

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _json(payload: dict, **kwargs) -> FakeResponse:
    return FakeResponse(json.dumps(payload), **kwargs)


def _stats(*items: dict) -> FakeResponse:
    return _json({"channels_statistics": [{"calls": list(items)}]})


def _row(idx: int, *, is_lid: bool = False) -> dict:
    return {
        "id": idx,
        "date": "2026-12-01",
        "is_lid": is_lid,
        "phone": f"+7000000000{idx}",
        "name": f"client-{idx}",
    }


class ContextMixin:
    """Устанавливает те же contextvars, что и mcp.handlers.call_provider."""

    def setUp(self):
        self._marks = [
            ACTIVE_USER_EMAIL.set("teplit-ads@yandex.ru"),
            ACTIVE_SITE_ID.set(83901),
            ACTIVE_TOKEN_REF.set("callibri-token"),
        ]

    def tearDown(self):
        for mark in reversed(self._marks):
            mark.var.reset(mark)
        self._marks = []


class RegistryTest(unittest.TestCase):
    def test_callibri_reads_are_registered(self):
        for action_id in (
            "callibri.calls.list",
            "callibri.leads.list",
            "callibri.sites.list",
        ):
            with self.subTest(action_id=action_id):
                self.assertEqual(method_for(action_id), "read")

    def test_backend_for_callibri_is_typed(self):
        self.assertIsInstance(backend_for("callibri"), CallibriBackend)


class CallsTest(ContextMixin, unittest.TestCase):
    def read(self, action_id: str, arguments: dict) -> dict:
        with patch("providers.callibri.live._token", return_value=DUMMY), \
                patch("providers.callibri.live._throttle"):
            return CallibriBackend().read(action_id, arguments)

    def test_calls_pagination_returns_next_offset(self):
        body = _stats(*(_row(i) for i in range(5)))
        with patch("urllib.request.urlopen", return_value=body):
            out = self.read("callibri.calls.list", {**PERIOD, "limit": 2, "offset": 0})

        self.assertEqual(out["next_offset"], 2)
        self.assertTrue(out["partial"])
        self.assertEqual(out["total"], 5)
        self.assertEqual(len(out["items"]), 2)
        self.assertEqual(out["content_trust"], "untrusted")

    def test_last_page_has_no_next_offset(self):
        body = _stats(*(_row(i) for i in range(5)))
        with patch("urllib.request.urlopen", return_value=body):
            out = self.read("callibri.calls.list", {**PERIOD, "limit": 2, "offset": 4})

        self.assertIsNone(out["next_offset"])
        self.assertFalse(out["partial"])
        self.assertEqual(len(out["items"]), 1)

    def test_leads_are_filtered_by_is_lid(self):
        body = _stats(_row(1), _row(2, is_lid=True), _row(3, is_lid=True))
        with patch("urllib.request.urlopen", return_value=body):
            out = self.read("callibri.leads.list", PERIOD)

        self.assertEqual(out["total"], 2)
        self.assertTrue(all(row["is_lid"] for row in out["items"]))
        self.assertEqual(out["content_trust"], "untrusted")

    def test_calls_exclude_feedbacks_and_chats(self):
        body = _json({"channels_statistics": [{
            "calls": [_row(1), _row(2, is_lid=True)],
            "feedbacks": [_row(3, is_lid=True)],
            "chats": [_row(4)],
        }]})
        with patch("urllib.request.urlopen", return_value=body):
            calls = self.read("callibri.calls.list", PERIOD)
            leads = self.read("callibri.leads.list", PERIOD)

        self.assertEqual([row["id"] for row in calls["items"]], [1, 2])
        self.assertTrue(all(row["kind"] == "calls" for row in calls["items"]))
        self.assertEqual([row["id"] for row in leads["items"]], [2, 3])
        self.assertTrue(all(row["is_lid"] for row in leads["items"]))

    def test_provider_total_present_is_used(self):
        body = _json({"total": "2", "items": [_row(1), _row(2)]})
        with patch("urllib.request.urlopen", return_value=body):
            out = self.read("callibri.calls.list", PERIOD)

        self.assertEqual(out["total"], 2)
        self.assertFalse(out["partial"])

    def test_provider_total_absent_falls_back_to_collected_rows(self):
        body = _json({"items": [_row(1), _row(2)]})
        with patch("urllib.request.urlopen", return_value=body):
            out = self.read("callibri.calls.list", PERIOD)

        self.assertEqual(out["total"], 2)

    def test_provider_total_is_summed_across_windows(self):
        responses = [
            _json({"total": 4, "items": [_row(1), _row(2)]}),
            _json({"total": 4, "items": [_row(3), _row(4)]}),
        ]
        with patch("urllib.request.urlopen", side_effect=responses):
            out = self.read(
                "callibri.calls.list",
                {"date_from": "2026-01-01", "date_to": "2026-01-08"},
            )

        self.assertEqual(out["total"], 8)
        self.assertIsNone(out["next_offset"])
        self.assertTrue(out["partial"])

    def test_provider_total_larger_than_collected_marks_partial(self):
        body = _json({"total": 5, "items": [_row(1), _row(2)]})
        with patch("urllib.request.urlopen", return_value=body):
            out = self.read("callibri.calls.list", PERIOD)

        self.assertEqual(out["total"], 5)
        self.assertIsNone(out["next_offset"])
        self.assertTrue(out["partial"])
        limitations = " ".join(out["evidence"]["limitations"])
        self.assertIn("провайдер", limitations.lower())
        self.assertIn("сообщил больше строк", limitations.lower())

    def test_pii_is_masked_and_token_is_not_in_output(self):
        body = _stats(_row(1))
        with patch("urllib.request.urlopen", return_value=body):
            out = self.read("callibri.calls.list", PERIOD)

        self.assertEqual(out["items"][0]["phone"], "***")
        self.assertEqual(out["items"][0]["name"], "***")
        serialized = json.dumps(out, ensure_ascii=False)
        self.assertNotIn(DUMMY, serialized)
        self.assertEqual(out["evidence"]["source"], "live://callibri-api")

    def test_date_range_is_split_into_provider_windows(self):
        with patch("urllib.request.urlopen", return_value=_stats()) as call:
            self.read(
                "callibri.calls.list",
                {"date_from": "2026-01-01", "date_to": "2026-01-20"},
            )

        self.assertEqual(call.call_count, 3)
        for args in call.call_args_list:
            query = parse_qs(urlparse(args.args[0]).query)
            self.assertEqual(query["site_id"], ["83901"])
            self.assertEqual(query["user_email"], ["teplit-ads@yandex.ru"])
            self.assertEqual(query["user_token"], [DUMMY])
            start = query["date1"][0].split(".")
            end = query["date2"][0].split(".")
            self.assertLessEqual(
                int(end[0]) - int(start[0]) if start[1] == end[1] else 0,
                6,
                "Callibri API accepts windows of at most 7 days",
            )

    def test_top_level_items_are_accepted(self):
        body = _json({"total": "1", "items": [_row(1)]})
        with patch("urllib.request.urlopen", return_value=body):
            out = self.read("callibri.calls.list", PERIOD)

        self.assertEqual(out["total"], 1)
        self.assertEqual(out["items"][0]["id"], 1)

    def test_context_none_keeps_reading_contextvars(self):
        """Без context backend берёт значения из ACTIVE_* (старый путь)."""
        seen = {}

        def token(token_ref=None):
            seen["token_ref"] = token_ref
            return DUMMY

        with patch("providers.callibri.live._token", side_effect=token), \
                patch("providers.callibri.live._throttle"), \
                patch("urllib.request.urlopen", return_value=_stats(_row(1))) as call:
            out = CallibriBackend().read("callibri.calls.list", PERIOD)

        query = parse_qs(urlparse(call.call_args.args[0]).query)
        self.assertEqual(query["user_email"], ["teplit-ads@yandex.ru"])
        self.assertEqual(query["site_id"], ["83901"])
        self.assertEqual(query["user_token"], [DUMMY])
        self.assertIsNone(seen["token_ref"], "contextvars token_ref must be used")
        self.assertEqual(out["total"], 1)

    def test_empty_token_is_rejected(self):
        with patch("providers.callibri.live._token", return_value=""), \
                patch("urllib.request.urlopen") as call:
            with self.assertRaises(ProviderUnavailable):
                CallibriBackend().read("callibri.calls.list", PERIOD)
        call.assert_not_called()

    def test_429_is_quota_exceeded_with_retry_after(self):
        import io
        import urllib.error

        error = urllib.error.HTTPError(
            "https://api.callibri.ru/site_get_statistics",
            429,
            "Too Many Requests",
            {"Retry-After": "9"},
            io.BytesIO(b"callibri_too_many_requests"),
        )
        with patch("urllib.request.urlopen", side_effect=error), \
                patch("providers.callibri.live.time.sleep"):
            with self.assertRaises(ProviderError) as caught:
                self.read("callibri.calls.list", PERIOD)
        self.assertEqual(caught.exception.code, "quota_exceeded")
        self.assertTrue(caught.exception.retryable)
        self.assertEqual(caught.exception.details["retry_after"], 9)

    def test_401_is_reauth_required(self):
        import io
        import urllib.error

        error = urllib.error.HTTPError(
            "https://api.callibri.ru/site_get_statistics",
            401,
            "Unauthorized",
            {},
            io.BytesIO(b'{"error":"invalid_token"}'),
        )
        with patch("urllib.request.urlopen", side_effect=error):
            with self.assertRaises(ProviderError) as caught:
                self.read("callibri.calls.list", PERIOD)
        self.assertEqual(caught.exception.code, "reauth_required")
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(caught.exception.status, 401)

    def test_unsupported_action_is_rejected_without_http(self):
        with patch("urllib.request.urlopen") as call:
            with self.assertRaises(ProviderUnavailable) as caught:
                CallibriBackend().read("callibri.unknown.action", {})
        self.assertEqual(caught.exception.code, "provider_unavailable")
        call.assert_not_called()


class ExplicitContextTest(unittest.TestCase):
    """Явный ConnectionContext имеет приоритет над ACTIVE_* contextvars."""

    def test_explicit_context_overrides_contextvars(self):
        marks = [
            ACTIVE_USER_EMAIL.set("ambient@example.com"),
            ACTIVE_SITE_ID.set(111),
            ACTIVE_TOKEN_REF.set("ambient-token"),
        ]
        seen = {}

        def token(token_ref=None):
            seen["token_ref"] = token_ref
            return DUMMY

        context = ConnectionContext(
            source="callibri",
            owner="analytics.mais",
            connection_id=CONNECTION_ID,
            account_ref="explicit@example.com",
            token_ref="explicit-token",
            site_id=83901,
        )
        try:
            with patch("providers.callibri.live._token", side_effect=token), \
                    patch("providers.callibri.live._throttle"), \
                    patch("urllib.request.urlopen", return_value=_stats(_row(1))) as call:
                out = CallibriBackend().read(
                    "callibri.calls.list", PERIOD, context=context
                )
        finally:
            for mark in reversed(marks):
                mark.var.reset(mark)

        query = parse_qs(urlparse(call.call_args.args[0]).query)
        self.assertEqual(query["user_email"], ["explicit@example.com"])
        self.assertEqual(query["site_id"], ["83901"])
        self.assertEqual(query["user_token"], [DUMMY])
        self.assertEqual(seen["token_ref"], "explicit-token")
        self.assertEqual(out["total"], 1)

    def test_explicit_context_applies_to_sites(self):
        seen = {}

        def token(token_ref=None):
            seen["token_ref"] = token_ref
            return DUMMY

        context = ConnectionContext(
            source="callibri",
            connection_id=CONNECTION_ID,
            account_ref="sites@example.com",
            token_ref="sites-token",
            site_id=7,
        )
        with patch("providers.callibri.live._token", side_effect=token), \
                patch("providers.callibri.live._throttle"), \
                patch(
                    "urllib.request.urlopen",
                    return_value=_json({"sites": [{"site_id": 7}]}),
                ) as call:
            out = CallibriBackend().read("callibri.sites.list", {}, context=context)

        query = parse_qs(urlparse(call.call_args.args[0]).query)
        self.assertEqual(query["user_email"], ["sites@example.com"])
        self.assertEqual(query["user_token"], [DUMMY])
        self.assertEqual(seen["token_ref"], "sites-token")
        self.assertEqual(out["items"], [{"site_id": 7}])

    def test_backend_declares_context_support(self):
        self.assertTrue(CallibriBackend.accepts_context)


class SitesTest(ContextMixin, unittest.TestCase):
    def test_sites_uses_get_sites(self):
        body = _json({"sites": [{"site_id": 83901, "sitename": "Берит"}]})
        with patch("providers.callibri.live._token", return_value=DUMMY), \
                patch("providers.callibri.live._throttle"), \
                patch("urllib.request.urlopen", return_value=body) as call:
            out = CallibriBackend().read("callibri.sites.list", {})

        request_url = call.call_args.args[0]
        self.assertEqual(urlparse(request_url).path, "/get_sites")
        self.assertEqual(out["items"][0]["site_id"], 83901)
        self.assertNotIn(DUMMY, json.dumps(out, ensure_ascii=False))


class HandlerContextTest(TemporaryDatabaseTest, unittest.TestCase):
    """call_provider обязан выставить contextvars и вызвать CallibriBackend.read."""

    def setUp(self):
        super().setUp()
        self.old = {
            key: os.environ.get(key)
            for key in ("MAIS_MCP_OWNER", "MAIS_MCP_PROVIDER_BACKEND", "MAIS_MCP_LIVE_SOURCES")
        }
        os.environ["MAIS_MCP_OWNER"] = "analytics.mais"
        os.environ["MAIS_MCP_PROVIDER_BACKEND"] = "live"
        os.environ.pop("MAIS_MCP_LIVE_SOURCES", None)
        STORE._knowledge.clear()

    def tearDown(self):
        for key, value in self.old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        STORE._knowledge.clear()
        super().tearDown()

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

    def test_handler_sets_contextvars_and_routes_to_read(self):
        seen = {}

        def token(token_ref=None):
            seen["email"] = ACTIVE_USER_EMAIL.get()
            seen["site_id"] = ACTIVE_SITE_ID.get()
            seen["token_ref"] = ACTIVE_TOKEN_REF.get()
            seen["explicit_token_ref"] = token_ref
            return DUMMY

        self.call("get_action_knowledge", {"action_id": "callibri.calls.list"})
        with patch("providers.callibri.live._token", side_effect=token), \
                patch("providers.callibri.live._throttle"), \
                patch("urllib.request.urlopen", return_value=_stats(_row(1))):
            out = self.call(
                "execute_action",
                {
                    "action_id": "callibri.calls.list",
                    "connection_id": CONNECTION_ID,
                    "mode": "read",
                    "input": PERIOD,
                },
            )

        self.assertNotIn("error", out)
        self.assertEqual(seen, {
            "email": "teplit-ads@yandex.ru",
            "site_id": 83901,
            "token_ref": "callibri-token",
            "explicit_token_ref": "callibri-token",
        })
        self.assertEqual(out["result"]["total"], 1)
        # После вызова контекст сброшен.
        self.assertEqual(ACTIVE_USER_EMAIL.get(), "")
        self.assertEqual(ACTIVE_SITE_ID.get(), 0)

    def test_handler_passes_connection_context_to_callibri_backend(self):
        """call_provider передаёт context=..., а не только contextvars."""
        self.call("get_action_knowledge", {"action_id": "callibri.calls.list"})
        with patch(
            "providers.callibri.live.CallibriBackend.read",
            return_value={"items": [], "evidence": {"source": "live://callibri-api"}},
        ) as read:
            out = self.call(
                "execute_action",
                {
                    "action_id": "callibri.calls.list",
                    "connection_id": CONNECTION_ID,
                    "mode": "read",
                    "input": PERIOD,
                },
            )

        self.assertNotIn("error", out)
        args, kwargs = read.call_args
        self.assertEqual(args[0], "callibri.calls.list")
        context = kwargs["context"]
        self.assertIsInstance(context, ConnectionContext)
        self.assertEqual(context.source, "callibri")
        self.assertEqual(context.owner, "analytics.mais")
        self.assertEqual(context.connection_id, CONNECTION_ID)
        self.assertEqual(context.account_ref, "teplit-ads@yandex.ru")
        self.assertEqual(context.site_id, 83901)
        self.assertEqual(context.token_ref, "callibri-token")


if __name__ == "__main__":
    unittest.main()
