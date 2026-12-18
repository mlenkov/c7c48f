"""T-1.5/A13: observability + requestState accuracy."""

from __future__ import annotations

import errno
import logging
import socket
import unittest
import urllib.error
from unittest.mock import patch

from mais_mcp import protocol


class ProtocolObservabilityTest(unittest.TestCase):
    def test_unexpected_exception_is_logged_with_traceback_and_request_id(self):
        """Negative on parent: silent swallow (no log)."""

        def boom(arguments, ctx):
            raise RuntimeError("boom-secret-path")

        payload = {
            "jsonrpc": "2.0",
            "id": "req-42",
            "method": "tools/call",
            "params": {"name": "list_integrations", "arguments": {}},
        }
        with patch.dict(protocol.HANDLERS, {"list_integrations": boom}):
            with self.assertLogs("mais_mcp.protocol", level="ERROR") as logs:
                response = protocol.dispatch(payload, owner="demo-owner")

        # Contract preserved: generic internal error, no leak.
        self.assertEqual(response["error"]["code"], -32603)
        self.assertEqual(response["error"]["message"], "Internal error")
        self.assertNotIn("boom-secret-path", str(response))

        joined = "\n".join(logs.output)
        self.assertIn("req-42", joined)
        self.assertIn("list_integrations", joined)
        self.assertIn("internal_error", joined)
        self.assertIn("source=mcp.protocol", joined)
        self.assertIn("latency_ms=", joined)
        # Stack/traceback must be present (logger.exception).
        self.assertTrue(
            any("Traceback" in r.getMessage() or getattr(r, "exc_info", None) for r in logs.records),
            joined,
        )


class RequestStateClassificationTest(unittest.TestCase):
    def _call_and_capture(self, exc):
        from providers.yandex.common import ProviderError, request_json

        with patch("providers.yandex.common.urllib.request.urlopen", side_effect=exc):
            with self.assertRaises(ProviderError) as ctx:
                request_json("https://api.example.test/v1", data={"q": 1}, token="t")
        return ctx.exception

    def test_gaierror_means_not_sent(self):
        """Negative on parent: parent marks sent."""
        exc = urllib.error.URLError(socket.gaierror(-2, "Name or service not known"))
        err = self._call_and_capture(exc)
        self.assertEqual(err.request_state, "not_sent")
        self.assertTrue(err.retryable)

    def test_connection_refused_means_not_sent(self):
        reason = ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused")
        exc = urllib.error.URLError(reason)
        err = self._call_and_capture(exc)
        self.assertEqual(err.request_state, "not_sent")
        self.assertTrue(err.retryable)

    def test_timeout_after_send_is_unknown(self):
        """Negative on parent: parent marks sent."""
        err = self._call_and_capture(socket.timeout("timed out"))
        self.assertEqual(err.request_state, "unknown")
        self.assertTrue(err.retryable)


if __name__ == "__main__":
    unittest.main()
