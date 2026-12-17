"""T-4.1: unified HTTP retry/backoff policy for provider calls."""

from __future__ import annotations

import io
import json
import unittest
import urllib.error
from unittest.mock import patch

from providers.yandex.common import (
    ProviderError,
    request_json,
)

try:
    from providers.yandex.common import httpx_json
except Exception:  # red on parent: unified httpx wrapper missing
    httpx_json = None


DUMMY = "dummy-token-not-a-secret"
URL = "https://provider.example.test/items"


class _FakeResponse:
    def __init__(self, status=200, body=b"{}", headers=None):
        self.status = status
        self.headers = headers or {}
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class RequestJsonRetryTest(unittest.TestCase):
    def test_429_retry_after_then_success_on_read(self):
        calls = []

        def fake_urlopen(req, timeout=30):
            calls.append({"url": req.full_url, "data": req.data, "timeout": timeout})
            if len(calls) == 1:
                raise urllib.error.HTTPError(
                    req.full_url, 429, "Too Many Requests",
                    {"Retry-After": "7"}, io.BytesIO(b"slow down"),
                )
            return _FakeResponse(200, b'{"ok": true}')

        sleeps = []
        with patch("providers.yandex.common.urllib.request.urlopen", side_effect=fake_urlopen):
            with patch("providers.yandex.common.time.sleep", side_effect=lambda s: sleeps.append(s)):
                result = request_json(URL, data=None, token=DUMMY)

        self.assertEqual(result, {"ok": True})
        self.assertEqual(len(calls), 2)
        # Must respect Retry-After, not ignore it.
        self.assertEqual(sleeps, [7.0])

    def test_timeout_on_non_idempotent_submit_no_retry(self):
        calls = []

        def fake_urlopen(req, timeout=30):
            calls.append(req.full_url)
            raise TimeoutError("timed out")

        with patch("providers.yandex.common.urllib.request.urlopen", side_effect=fake_urlopen):
            with patch("providers.yandex.common.time.sleep") as sleep_mock:
                with self.assertRaises(ProviderError) as caught:
                    request_json(URL, data={"q": "submit"}, token=DUMMY)

        # Exactly one outgoing request, no silent retry.
        self.assertEqual(len(calls), 1)
        sleep_mock.assert_not_called()
        err = caught.exception
        self.assertEqual(err.code, "provider_unavailable")
        self.assertTrue(err.retryable)
        # Timeout is ambiguous (request may have been sent). A13/T-1.5 classifies as unknown.
        self.assertEqual(err.request_state, "unknown")
        self.assertEqual(err.stage, "provider")

    def test_502_502_200_on_read_succeeds_on_third_attempt(self):
        calls = []

        def fake_urlopen(req, timeout=30):
            calls.append(1)
            if len(calls) < 3:
                raise urllib.error.HTTPError(
                    req.full_url, 502, "Bad Gateway", {}, io.BytesIO(b"bad gateway"),
                )
            return _FakeResponse(200, b'{"items": [1]}')

        with patch("providers.yandex.common.urllib.request.urlopen", side_effect=fake_urlopen):
            with patch("providers.yandex.common.time.sleep"):
                result = request_json(URL, data=None, token=DUMMY)

        self.assertEqual(result, {"items": [1]})
        self.assertEqual(len(calls), 3)

    def test_secret_not_leaked_in_exception_on_retryable_failure(self):
        secret = "topsecret-callibri-token-XYZ"
        secret_url = f"{URL}?user_token={secret}&q=1"

        def fake_urlopen(req, timeout=30):
            raise urllib.error.HTTPError(
                req.full_url, 503, "Service Unavailable", {},
                io.BytesIO(f"upstream error token={secret}".encode()),
            )

        with patch("providers.yandex.common.urllib.request.urlopen", side_effect=fake_urlopen):
            with patch("providers.yandex.common.time.sleep"):
                with self.assertRaises(ProviderError) as caught:
                    request_json(secret_url, data=None, token=DUMMY, max_attempts=2)

        message = str(caught.exception)
        self.assertNotIn(secret, message)
        self.assertNotIn(secret, json.dumps(caught.exception.details, ensure_ascii=False))


class HttpxWrapperPolicyTest(unittest.TestCase):
    def test_httpx_read_retries_on_502_and_respects_backoff_policy(self):
        # Smoke the httpx wrapper exists and follows same policy.
        self.assertIsNotNone(httpx_json, "unified httpx wrapper missing")
        import httpx as _httpx

        calls = []
        def handler(request):
            calls.append(str(request.url))
            if len(calls) < 3:
                return _httpx.Response(502, text="bad gateway", request=request)
            return _httpx.Response(200, json={"ok": True}, request=request)

        transport = _httpx.MockTransport(handler)
        real_client = _httpx.Client

        def client_factory(*args, **kwargs):
            kwargs["transport"] = transport
            return real_client(*args, **kwargs)

        with patch("providers.yandex.common._httpx_client", side_effect=client_factory):
            with patch("providers.yandex.common.time.sleep"):
                result = httpx_json("GET", URL, idempotent=True, transport_label="Test")

        self.assertEqual(result, {"ok": True})
        self.assertEqual(len(calls), 3)

    def test_httpx_post_not_retried_on_timeout(self):
        self.assertIsNotNone(httpx_json, "unified httpx wrapper missing")
        import httpx as _httpx

        calls = []
        def handler(request):
            calls.append(request.method)
            raise _httpx.ReadTimeout("timed out", request=request)

        transport = _httpx.MockTransport(handler)
        real_client = _httpx.Client

        def client_factory(*args, **kwargs):
            kwargs["transport"] = transport
            return real_client(*args, **kwargs)

        with patch("providers.yandex.common._httpx_client", side_effect=client_factory):
            with patch("providers.yandex.common.time.sleep") as sleep_mock:
                with self.assertRaises(ProviderError) as caught:
                    httpx_json("POST", URL, json_body={"x": 1}, idempotent=False, transport_label="Test")

        self.assertEqual(calls, ["POST"])
        sleep_mock.assert_not_called()
        self.assertEqual(caught.exception.request_state, "sent")


if __name__ == "__main__":
    unittest.main()
