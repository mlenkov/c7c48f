"""Типизированные ошибки провайдеров: маппинг, редакция и проброс в контракт."""

from __future__ import annotations

import io
import json
import os
import unittest
import urllib.error
from unittest.mock import patch

from mais_mcp import protocol
from mais_mcp.errors import (
    ToolError,
    conflict,
    invalid_input,
    not_found,
    provider_error,
    provider_unavailable,
    quota_exceeded,
    reauth_required,
)
from providers.yandex.common import (
    ProviderError,
    ProviderUnavailable,
    map_http_error,
    request_json,
)
from providers.yandex.direct import raise_on_error
from tests.db_isolation import TemporaryDatabaseTest

DUMMY = "dummy-token-not-a-secret"
CONNECTION_ID = "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071"
CALLIBRI_CONNECTION_ID = "d4e5f6a7-b8c9-4d0e-9f1a-2b3c4d5e6f70"
CALLIBRI_PERIOD = {"date_from": "2026-11-23", "date_to": "2026-11-29"}


class HttpMappingTest(unittest.TestCase):
    def test_400_and_422_are_invalid_input(self):
        for status in (400, 422):
            with self.subTest(status=status):
                err = map_http_error(status, "bad request")
                self.assertEqual(err.code, "invalid_input")
                self.assertFalse(err.retryable)
                self.assertEqual(err.status, status)

    def test_401_is_reauth_required(self):
        err = map_http_error(401, '{"error":"invalid_token"}')
        self.assertEqual(err.code, "reauth_required")
        self.assertFalse(err.retryable)

    def test_403_forbidden(self):
        err = map_http_error(403, "access denied")
        self.assertEqual(err.code, "forbidden")
        self.assertFalse(err.retryable)

    def test_404_not_found(self):
        err = map_http_error(404, "missing")
        self.assertEqual(err.code, "not_found")
        self.assertFalse(err.retryable)

    def test_409_conflict(self):
        err = map_http_error(409, "conflict")
        self.assertEqual(err.code, "conflict")
        self.assertFalse(err.retryable)

    def test_429_is_quota_exceeded_retryable(self):
        err = map_http_error(429, "too many requests")
        self.assertEqual(err.code, "quota_exceeded")
        self.assertTrue(err.retryable)
        self.assertNotIn("retry_after", err.details)

    def test_429_passes_numeric_retry_after_through(self):
        err = map_http_error(429, "slow down", {"Retry-After": "30"})
        self.assertEqual(err.code, "quota_exceeded")
        self.assertEqual(err.details["retry_after"], 30)

    def test_429_passes_http_date_retry_after_through(self):
        from email.utils import format_datetime
        from datetime import datetime, timedelta, timezone

        retry_at = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=120)
        err = map_http_error(429, "slow down",
                             {"retry-after": format_datetime(retry_at, usegmt=True)})
        delay = err.details["retry_after"]
        self.assertGreaterEqual(delay, 118)
        self.assertLessEqual(delay, 120)

    def test_429_with_unparsable_retry_after_has_no_delay(self):
        err = map_http_error(429, "slow down", {"Retry-After": "soon"})
        self.assertIsNone(err.details.get("retry_after"))

    def test_retry_after_is_ignored_for_other_statuses(self):
        err = map_http_error(503, "later", {"Retry-After": "10"})
        self.assertEqual(err.code, "provider_error")
        self.assertNotIn("retry_after", err.details)

    def test_request_json_passes_retry_after_from_http_error(self):
        http_error = urllib.error.HTTPError(
            "https://api.direct.yandex.com/json/v5/campaigns",
            429,
            "Too Many Requests",
            {"Retry-After": "5"},
            io.BytesIO(b"slow down"),
        )
        with patch("urllib.request.urlopen", side_effect=http_error):
            with self.assertRaises(ProviderError) as caught:
                request_json("https://api.direct.yandex.com/json/v5/campaigns",
                             data={}, token=DUMMY)
        self.assertEqual(caught.exception.code, "quota_exceeded")
        self.assertEqual(caught.exception.details["retry_after"], 5)

    def test_5xx_is_provider_error_retryable(self):
        for status in (500, 502, 503):
            with self.subTest(status=status):
                err = map_http_error(status, "boom")
                self.assertEqual(err.code, "provider_error")
                self.assertTrue(err.retryable)

    def test_message_is_redacted_and_capped(self):
        err = map_http_error(
            500,
            "Authorization: Bearer super-secret token=abc123 api_key=def456 " + "x" * 1000,
        )
        self.assertNotIn("super-secret", err.message)
        self.assertNotIn("abc123", err.message)
        self.assertNotIn("def456", err.message)
        self.assertLessEqual(len(err.message), 300)


class ProviderErrorContractTest(unittest.TestCase):
    def test_provider_unavailable_stays_import_compatible(self):
        self.assertTrue(issubclass(ProviderUnavailable, ProviderError))
        err = ProviderUnavailable("network down")
        self.assertEqual(err.code, "provider_unavailable")
        self.assertTrue(err.retryable)
        self.assertEqual(err.request_state, "not_sent")
        self.assertEqual(err.stage, "validation")

    def test_http_error_body_is_mapped(self):
        http_error = urllib.error.HTTPError(
            "https://api.example", 401, "Unauthorized", {}, io.BytesIO(b'{"error":"invalid_token"}')
        )
        with patch("urllib.request.urlopen", side_effect=http_error):
            with self.assertRaises(ProviderError) as caught:
                request_json("https://api.example", data={}, token=DUMMY)
        self.assertEqual(caught.exception.code, "reauth_required")
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(caught.exception.status, 401)
        self.assertEqual(caught.exception.request_state, "sent")
        self.assertEqual(caught.exception.stage, "provider")
        self.assertNotIn(DUMMY, caught.exception.message)

    def test_network_error_is_provider_unavailable(self):
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("connection refused")):
            with self.assertRaises(ProviderError) as caught:
                request_json("https://api.example", data={}, token=DUMMY)
        self.assertEqual(caught.exception.code, "provider_unavailable")
        self.assertTrue(caught.exception.retryable)
        self.assertIsNone(caught.exception.status)
        self.assertEqual(caught.exception.request_state, "sent")
        self.assertEqual(caught.exception.stage, "provider")

    def test_timeout_is_provider_unavailable(self):
        with patch("urllib.request.urlopen", side_effect=TimeoutError("timed out")):
            with self.assertRaises(ProviderError) as caught:
                request_json("https://api.example", data={}, token=DUMMY)
        self.assertEqual(caught.exception.code, "provider_unavailable")
        self.assertTrue(caught.exception.retryable)

    def test_direct_http_200_error_payload_is_not_success(self):
        with self.assertRaises(ProviderError) as caught:
            raise_on_error(
                {"error": {"error_code": 99, "error_string": "Неизвестная ошибка"}}
            )
        self.assertEqual(caught.exception.code, "provider_error")
        self.assertIn("99", caught.exception.message)
        # Обратная совместимость с Task 0: исключение остаётся RuntimeError.
        self.assertIsInstance(caught.exception, RuntimeError)


class ErrorFactoryTest(unittest.TestCase):
    def test_provider_error_default_retryable(self):
        err = provider_error("provider failed")
        self.assertIsInstance(err, ToolError)
        self.assertEqual(err.code, "provider_error")
        self.assertTrue(err.details["retryable"])

    def test_provider_error_can_disable_retry(self):
        err = provider_error("no retry", retryable=False, details={"status": 500})
        self.assertFalse(err.details["retryable"])
        self.assertEqual(err.details["status"], 500)

    def test_quota_exceeded_retry_after(self):
        err = quota_exceeded("slow down", retry_after=30)
        self.assertEqual(err.code, "quota_exceeded")
        self.assertTrue(err.details["retryable"])
        self.assertEqual(err.details["retry_after"], 30)

    def test_reauth_required_not_retryable(self):
        err = reauth_required("token expired")
        self.assertEqual(err.code, "reauth_required")
        self.assertFalse(err.details["retryable"])

    def test_conflict_not_retryable(self):
        err = conflict("version conflict")
        self.assertEqual(err.code, "conflict")
        self.assertFalse(err.details["retryable"])

    def test_not_found_not_retryable(self):
        err = not_found("no such object")
        self.assertEqual(err.code, "not_found")
        self.assertFalse(err.details["retryable"])

    def test_provider_unavailable_factory_still_works(self):
        err = provider_unavailable("down")
        self.assertEqual(err.code, "provider_unavailable")


class ProtocolErrorShapeTest(unittest.TestCase):
    @staticmethod
    def payload(exc: ToolError) -> dict:
        return protocol._tool_error_result(exc, "execute_action")["structuredContent"]

    def test_validation_defaults_are_unchanged(self):
        payload = self.payload(invalid_input("bad input"))
        details = payload["error"]["details"]
        self.assertEqual(details["requestState"], "not_sent")
        self.assertEqual(details["stage"], "validation")
        self.assertFalse(details["retryable"])

    def test_provider_details_are_preserved(self):
        exc = ToolError(
            "reauth_required",
            "token expired",
            details={
                "retryable": False,
                "status": 401,
                "requestState": "sent",
                "stage": "provider",
            },
        )
        payload = self.payload(exc)
        details = payload["error"]["details"]
        self.assertEqual(payload["error"]["code"], "reauth_required")
        self.assertEqual(details["requestState"], "sent")
        self.assertEqual(details["stage"], "provider")
        self.assertFalse(details["retryable"])
        self.assertEqual(details["status"], 401)


class ProviderErrorThroughExecuteActionTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.old_owner = os.environ.get("MAIS_MCP_OWNER")
        self.old_backend = os.environ.get("MAIS_MCP_PROVIDER_BACKEND")
        os.environ["MAIS_MCP_OWNER"] = "demo-owner"
        os.environ["MAIS_MCP_PROVIDER_BACKEND"] = "live"
        from auth.store import STORE

        STORE._knowledge.clear()

    def tearDown(self):
        for key, value in (
            ("MAIS_MCP_OWNER", self.old_owner),
            ("MAIS_MCP_PROVIDER_BACKEND", self.old_backend),
        ):
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        from auth.store import STORE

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

    def test_401_from_provider_becomes_reauth_required(self):
        http_error = urllib.error.HTTPError(
            "https://api.direct.yandex.com/json/v5/campaigns",
            401,
            "Unauthorized",
            {},
            io.BytesIO(b'{"error":"invalid_token"}'),
        )
        self.call("get_action_knowledge", {"action_id": "direct.campaigns.list"})
        with patch("providers.yandex.live._token", return_value=DUMMY), \
                patch("urllib.request.urlopen", side_effect=http_error):
            payload = self.call(
                "execute_action",
                {
                    "action_id": "direct.campaigns.list",
                    "connection_id": CONNECTION_ID,
                    "mode": "read",
                    "input": {"FieldNames": ["Id"]},
                },
            )

        error = payload["error"]
        self.assertEqual(error["code"], "reauth_required")
        self.assertNotEqual(error["code"], "provider_unavailable")
        self.assertEqual(error["details"]["requestState"], "sent")
        self.assertEqual(error["details"]["stage"], "provider")
        self.assertFalse(error["details"]["retryable"])
        self.assertEqual(error["details"]["status"], 401)
        self.assertNotIn(DUMMY, json.dumps(payload, ensure_ascii=False))

    def test_provider_unavailable_config_is_pre_send(self):
        self.call("get_action_knowledge", {"action_id": "direct.campaigns.list"})
        with patch(
            "providers.yandex.live._token",
            side_effect=ProviderUnavailable("Token encryption key is not configured"),
        ):
            payload = self.call(
                "execute_action",
                {
                    "action_id": "direct.campaigns.list",
                    "connection_id": CONNECTION_ID,
                    "mode": "read",
                    "input": {"FieldNames": ["Id"]},
                },
            )

        error = payload["error"]
        self.assertEqual(error["code"], "provider_unavailable")
        self.assertEqual(error["details"]["requestState"], "not_sent")
        self.assertEqual(error["details"]["stage"], "validation")
        self.assertIsNone(error["details"]["status"])

    def test_post_send_network_error_is_marked_sent(self):
        self.call("get_action_knowledge", {"action_id": "direct.campaigns.list"})
        with patch("providers.yandex.live._token", return_value=DUMMY), \
                patch("urllib.request.urlopen", side_effect=urllib.error.URLError("connection refused")):
            payload = self.call(
                "execute_action",
                {
                    "action_id": "direct.campaigns.list",
                    "connection_id": CONNECTION_ID,
                    "mode": "read",
                    "input": {"FieldNames": ["Id"]},
                },
            )

        error = payload["error"]
        self.assertEqual(error["code"], "provider_unavailable")
        self.assertEqual(error["details"]["requestState"], "sent")
        self.assertEqual(error["details"]["stage"], "provider")
        self.assertIsNone(error["details"]["status"])

    def test_generic_post_send_exception_is_marked_sent(self):
        self.call("get_action_knowledge", {"action_id": "direct.campaigns.list"})
        with patch(
            "providers.yandex.direct.DirectBackend.read",
            side_effect=ValueError("post-send parse failed"),
        ):
            payload = self.call(
                "execute_action",
                {
                    "action_id": "direct.campaigns.list",
                    "connection_id": CONNECTION_ID,
                    "mode": "read",
                    "input": {"FieldNames": ["Id"]},
                },
            )

        error = payload["error"]
        self.assertEqual(error["code"], "provider_unavailable")
        self.assertIn("post-send parse failed", error["message"])
        self.assertEqual(error["details"]["requestState"], "sent")
        self.assertEqual(error["details"]["stage"], "provider")

    def test_direct_429_passes_retry_after_to_contract(self):
        http_error = urllib.error.HTTPError(
            "https://api.direct.yandex.com/json/v5/campaigns",
            429,
            "Too Many Requests",
            {"Retry-After": "12"},
            io.BytesIO(b'{"error":"rate limited"}'),
        )
        self.call("get_action_knowledge", {"action_id": "direct.campaigns.list"})
        with patch("providers.yandex.live._token", return_value=DUMMY), \
                patch("urllib.request.urlopen", side_effect=http_error):
            payload = self.call(
                "execute_action",
                {
                    "action_id": "direct.campaigns.list",
                    "connection_id": CONNECTION_ID,
                    "mode": "read",
                    "input": {"FieldNames": ["Id"]},
                },
            )
        error = payload["error"]
        self.assertEqual(error["code"], "quota_exceeded")
        self.assertEqual(error["details"]["retry_after"], 12)
        self.assertTrue(error["details"]["retryable"])

    def test_callibri_401_becomes_reauth_required(self):
        http_error = urllib.error.HTTPError(
            "https://api.callibri.ru/site_get_statistics",
            401,
            "Unauthorized",
            {},
            io.BytesIO(b'{"error":"invalid_token"}'),
        )
        self.call("get_action_knowledge", {"action_id": "callibri.calls.list"})
        with patch("providers.callibri.live._token", return_value=DUMMY), \
                patch("urllib.request.urlopen", side_effect=http_error):
            payload = self.call(
                "execute_action",
                {
                    "action_id": "callibri.calls.list",
                    "connection_id": CALLIBRI_CONNECTION_ID,
                    "mode": "read",
                    "input": CALLIBRI_PERIOD,
                },
            )

        error = payload["error"]
        self.assertEqual(error["code"], "reauth_required")
        self.assertNotEqual(error["code"], "provider_unavailable")
        self.assertEqual(error["details"]["requestState"], "sent")
        self.assertEqual(error["details"]["stage"], "provider")
        self.assertEqual(error["details"]["status"], 401)
        self.assertFalse(error["details"]["retryable"])
        self.assertNotIn(DUMMY, json.dumps(payload, ensure_ascii=False))


class AdapterHttpErrorMappingTest(unittest.TestCase):
    def test_callibri_fetch_sites_401_is_reauth_required(self):
        from providers.callibri.live import fetch_sites

        http_error = urllib.error.HTTPError(
            "https://api.callibri.ru/get_sites",
            401,
            "Unauthorized",
            {},
            io.BytesIO(b"denied"),
        )
        with patch("providers.callibri.live._throttle"), \
                patch("urllib.request.urlopen", side_effect=http_error):
            with self.assertRaises(ProviderError) as caught:
                fetch_sites("user@example.com", "token")
        self.assertEqual(caught.exception.code, "reauth_required")
        self.assertEqual(caught.exception.status, 401)
        self.assertFalse(caught.exception.retryable)

    def test_callibri_network_error_is_post_send(self):
        from providers.callibri.live import fetch_sites

        with patch("providers.callibri.live._throttle"), \
                patch("urllib.request.urlopen", side_effect=urllib.error.URLError("connection refused")):
            with self.assertRaises(ProviderError) as caught:
                fetch_sites("user@example.com", "token")
        self.assertEqual(caught.exception.code, "provider_unavailable")
        self.assertEqual(caught.exception.request_state, "sent")
        self.assertEqual(caught.exception.stage, "provider")

    def test_xmlriver_network_error_is_post_send(self):
        from providers.xmlriver.live import _get

        with patch("providers.xmlriver.live._credentials", return_value=("user", "key")), \
                patch("providers.xmlriver.live._throttle"), \
                patch("urllib.request.urlopen", side_effect=urllib.error.URLError("connection refused")):
            with self.assertRaises(ProviderError) as caught:
                _get("/wordstat/new/json", {"query": "x"})
        self.assertEqual(caught.exception.code, "provider_unavailable")
        self.assertEqual(caught.exception.request_state, "sent")
        self.assertEqual(caught.exception.stage, "provider")

    def test_xmlriver_401_is_reauth_required(self):
        from providers.xmlriver.live import _get

        http_error = urllib.error.HTTPError(
            "https://xmlriver.com/wordstat/new/json",
            401,
            "Unauthorized",
            {},
            io.BytesIO(b'{"error":"invalid key"}'),
        )
        with patch("providers.xmlriver.live._credentials", return_value=("user", "key")), \
                patch("urllib.request.urlopen", side_effect=http_error):
            with self.assertRaises(ProviderError) as caught:
                _get("/wordstat/new/json", {"query": "x"})
        self.assertEqual(caught.exception.code, "reauth_required")
        self.assertEqual(caught.exception.status, 401)
        self.assertFalse(caught.exception.retryable)

    def test_xmlriver_5xx_is_retryable_provider_error(self):
        from providers.xmlriver.live import _get

        http_error = urllib.error.HTTPError(
            "https://xmlriver.com/wordstat/new/json",
            503,
            "Unavailable",
            {},
            io.BytesIO(b"temporary failure"),
        )
        with patch("providers.xmlriver.live._credentials", return_value=("user", "key")), \
                patch("urllib.request.urlopen", side_effect=http_error):
            with self.assertRaises(ProviderError) as caught:
                _get("/wordstat/new/json", {"query": "x"})
        self.assertEqual(caught.exception.code, "provider_error")
        self.assertTrue(caught.exception.retryable)


if __name__ == "__main__":
    unittest.main()
