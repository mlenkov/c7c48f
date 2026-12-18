"""T-6.4/A14: request_id + metrics + structured observability."""

from __future__ import annotations

import io
import logging
import threading
import unittest

from mais_mcp import protocol


class _ListHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records: list[logging.LogRecord] = []
        self.lines: list[str] = []

    def emit(self, record):
        self.records.append(record)
        self.lines.append(self.format(record))


class RequestIdTest(unittest.TestCase):
    def test_parallel_requests_get_different_request_ids_in_logs_and_response(self):
        """Negative on parent: no request_id in response/logs."""
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "list_integrations", "arguments": {}},
        }
        results = [None, None]

        logger = logging.getLogger("mais_mcp.protocol")
        handler = _ListHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
        old = logger.level
        logger.setLevel(logging.INFO)
        try:
            def worker(idx):
                p = dict(payload)
                p["id"] = idx + 100
                results[idx] = protocol.dispatch(p, owner="demo-owner")

            t1 = threading.Thread(target=worker, args=(0,))
            t2 = threading.Thread(target=worker, args=(1,))
            t1.start()
            t2.start()
            t1.join()
            t2.join()
        finally:
            logger.setLevel(old)
            logger.removeHandler(handler)

        self.assertIsNotNone(results[0])
        self.assertIsNotNone(results[1])
        rid1 = (results[0] or {}).get("request_id")
        rid2 = (results[1] or {}).get("request_id")
        self.assertTrue(rid1, f"missing request_id in response: {list((results[0] or {}).keys())}")
        self.assertTrue(rid2, f"missing request_id in response: {list((results[1] or {}).keys())}")
        self.assertNotEqual(rid1, rid2)

        joined = "\n".join(handler.lines)
        self.assertIn(str(rid1), joined)
        self.assertIn(str(rid2), joined)


class MetricsEndpointTest(unittest.TestCase):
    def _client(self):
        from app import create_app

        app = create_app()
        app.config.update(TESTING=True)
        return app.test_client()

    def test_metrics_endpoint_contains_no_secrets_or_pii(self):
        """Negative on parent: /metrics missing; also must not leak secrets/PII."""
        client = self._client()
        resp = client.get("/metrics")
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)
        self.assertIn("mcp_requests_total", body)
        forbidden = ["Bearer ", "Authorization", "@example", "api_key", "password", "token="]
        lower = body.lower()
        for marker in forbidden:
            self.assertNotIn(marker.lower(), lower, f"secret/PII marker leaked: {marker}")
        self.assertTrue(
            any(
                line.startswith("# HELP") or line.startswith("# TYPE") or line.startswith("mcp_")
                for line in body.splitlines()
            ),
            body[:500],
        )

    def test_provider_error_increments_metric(self):
        """Negative on parent: no provider_error metric/counter."""
        from app import create_app

        app = create_app()
        app.config.update(TESTING=True)
        client = app.test_client()

        def extract_counter(text: str, name: str) -> float:
            total = 0.0
            for line in text.splitlines():
                if line.startswith(name):
                    parts = line.rsplit(" ", 1)
                    if len(parts) == 2:
                        try:
                            total += float(parts[1])
                        except ValueError:
                            pass
            return total

        before = extract_counter(client.get("/metrics").get_data(as_text=True), "mcp_provider_errors_total")

        from providers.yandex.common import ProviderError, map_http_error
        from mais_mcp import protocol as proto

        err = map_http_error(503, "backend unavailable")
        self.assertIsInstance(err, ProviderError)
        if hasattr(proto, "record_provider_error"):
            proto.record_provider_error("test", err.code)
        else:
            from providers.yandex import common as ycommon
            if hasattr(ycommon, "record_provider_error"):
                ycommon.record_provider_error("test", err.code)
            else:
                self.fail("no provider error metric recorder")

        after = extract_counter(client.get("/metrics").get_data(as_text=True), "mcp_provider_errors_total")
        self.assertGreaterEqual(after, before + 1, (before, after))


if __name__ == "__main__":
    unittest.main()
