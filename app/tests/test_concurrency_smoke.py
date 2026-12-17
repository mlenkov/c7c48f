"""Concurrency smoke (T-4.3): deterministic in-process burst, no 5xx/deadlocks."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "load_smoke.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("load_smoke", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # dataclasses (and other stdlib helpers) expect the module to be registered.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class ConcurrencySmokeScriptTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.smoke = _load_module()

    def test_smoke_30_tools_list_10_execute_read_no_5xx(self):
        report = self.smoke.run_smoke(
            tools_list_n=30,
            execute_read_n=10,
            timeout_s=15.0,
            rate_limit_per_second=1000,
        )
        self.assertTrue(report["ok"], report["summary"])
        bursts = report["bursts"]
        self.assertEqual(bursts["tools_list"]["total"], 30)
        self.assertEqual(bursts["tools_list"]["ok"], 30)
        self.assertEqual(bursts["tools_list"]["server_errors_5xx_or_traceback"], 0)
        self.assertEqual(bursts["execute_action_read"]["total"], 10)
        self.assertEqual(bursts["execute_action_read"]["ok"], 10)
        self.assertEqual(bursts["execute_action_read"]["server_errors_5xx_or_traceback"], 0)
        self.assertEqual(report["summary"]["server_errors_5xx_or_traceback"], 0)
        # Sanity: latencies were measured.
        self.assertGreaterEqual(report["summary"]["latency_ms"]["max"], 0.0)

    def test_artificial_provider_delay_30_concurrent_no_deadlock(self):
        report = self.smoke.run_smoke(
            tools_list_n=0,
            execute_read_n=30,
            timeout_s=15.0,
            rate_limit_per_second=1000,
            provider_delay_s=0.05,
        )
        summary = report["summary"]
        self.assertEqual(summary["total"], 30)
        self.assertEqual(summary["server_errors_5xx_or_traceback"], 0)
        # All requests must complete (no timeout/deadlock) and none are 5xx.
        kinds = report["by_kind"]
        self.assertNotIn("timeout_deadlock", kinds)
        self.assertEqual(summary["ok"], 30)

    def test_burst_over_rate_limit_is_predictable_not_500(self):
        report = self.smoke.run_smoke(
            tools_list_n=0,
            execute_read_n=20,
            timeout_s=15.0,
            rate_limit_per_second=5,  # deliberate over-limit burst
            provider_delay_s=0.0,
        )
        summary = report["summary"]
        self.assertEqual(summary["total"], 20)
        self.assertEqual(summary["server_errors_5xx_or_traceback"], 0)
        self.assertGreater(summary["rate_limited"], 0)
        self.assertGreater(summary["ok"], 0)
        # Every non-ok must be a predictable rate limit, never a 5xx/traceback.
        for row in report["results"]:
            if not row["ok"]:
                self.assertTrue(row["is_rate_limited"], row)
                self.assertFalse(row["is_5xx"], row)
                self.assertEqual(row["kind"], "quota_exceeded")

    def test_main_exits_nonzero_on_5xx_or_traceback(self):
        # Mutation guard: "always success" must fail this test.
        bad = {
            "ok": False,
            "summary": {"server_errors_5xx_or_traceback": 1},
            "bursts": {},
            "results": [{"kind": "rpc_error:-32603", "is_5xx": True, "traceback": "Traceback..."}],
        }
        buf = io.StringIO()
        original = self.smoke.run_smoke
        self.smoke.run_smoke = lambda **kwargs: bad  # type: ignore[assignment]
        try:
            with redirect_stdout(buf):
                code = self.smoke.main(["--tools-list", "1", "--execute-read", "0"])
        finally:
            self.smoke.run_smoke = original  # type: ignore[assignment]
        self.assertEqual(code, 1)
        payload = json.loads(buf.getvalue())
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["summary"]["server_errors_5xx_or_traceback"], 1)

    def test_main_exits_zero_on_clean_report(self):
        clean = {
            "ok": True,
            "summary": {"server_errors_5xx_or_traceback": 0},
            "bursts": {},
            "results": [],
        }
        buf = io.StringIO()
        original = self.smoke.run_smoke
        self.smoke.run_smoke = lambda **kwargs: clean  # type: ignore[assignment]
        try:
            with redirect_stdout(buf):
                code = self.smoke.main([])
        finally:
            self.smoke.run_smoke = original  # type: ignore[assignment]
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
