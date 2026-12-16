"""Тесты нагрузочного стенда ``scripts/load_test.py``.

Стенд — инструмент измерения: потоки вызывают ``mcp.handlers`` напрямую,
БД всегда временная, реальная сеть не используется.
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import load_test  # noqa: E402
from providers.yandex.fixture import METHODS  # noqa: E402

PERCENTILES = {"p50", "p95", "p99", "max"}


class LoadTestTests(unittest.TestCase):
    def test_short_run_returns_report(self):
        report = load_test.run_load_test(users=2, duration=1.0, seed=7)

        self.assertGreater(report["operations"], 0)
        self.assertGreater(report["rps"], 0)
        self.assertEqual(report["users"], 2)
        self.assertEqual(report["duration"], 1.0)
        for kind in ("discovery", "read", "status", "prepare", "overall"):
            self.assertIn(kind, report["latency_ms"])
            self.assertTrue(PERCENTILES.issubset(report["latency_ms"][kind]))

    def test_temporary_database_and_env_restored(self):
        old = os.environ.get("MAIS_MCP_DB_PATH")
        seen: list[str] = []
        original = load_test.handlers.search_actions

        def capture(params, ctx):
            seen.append(os.environ.get("MAIS_MCP_DB_PATH", ""))
            return original(params, ctx)

        with patch.object(load_test.handlers, "search_actions", capture):
            load_test.run_load_test(
                users=1, duration=0.2, mix="discovery=100", seed=1
            )

        self.assertTrue(seen, "discovery-операции должны были выполниться")
        for raw in seen:
            path = Path(raw).resolve()
            self.assertTrue(
                path.is_relative_to(Path(tempfile.gettempdir()).resolve()),
                f"БД во время прогона вне temp: {path}",
            )
            self.assertFalse(
                path.is_relative_to((ROOT / "runs").resolve()),
                f"БД во время прогона внутри runs/: {path}",
            )
        self.assertEqual(os.environ.get("MAIS_MCP_DB_PATH"), old)

    def test_provider_errors_are_counted_and_run_finishes(self):
        def boom(_arguments):
            raise RuntimeError("provider exploded")

        with patch.dict(METHODS, {"campaigns_list": boom}):
            report = load_test.run_load_test(
                users=1, duration=0.3, mix="read=100", seed=2
            )

        self.assertGreater(report["operations"], 0)
        self.assertGreater(report["errors"], 0)
        self.assertTrue(report["error_types"])
        self.assertGreaterEqual(sum(report["error_types"].values()), report["errors"])

    def test_mix_with_other_sum_is_normalized(self):
        mix = load_test.parse_mix("discovery=50,read=20")
        self.assertAlmostEqual(sum(mix.values()), 100.0, places=2)
        self.assertGreater(mix["discovery"], mix["read"])

        with self.assertRaises(ValueError):
            load_test.parse_mix("discovery=100,wat=50")

    def test_json_output_has_expected_keys(self):
        output = io.StringIO()
        with redirect_stdout(output):
            code = load_test.main(
                ["--users", "1", "--duration", "0.2", "--seed", "3", "--json"]
            )
        self.assertEqual(code, 0)
        payload = json.loads(output.getvalue())

        for key in (
            "users",
            "duration",
            "rps",
            "operations",
            "errors",
            "latency_ms",
        ):
            self.assertIn(key, payload)
        self.assertTrue(PERCENTILES.issubset(payload["latency_ms"]["overall"]))

    def test_explicit_db_outside_temp_is_rejected(self):
        real = ROOT / "runs" / "forbidden-load-test.sqlite3"
        with self.assertRaises(ValueError):
            load_test.run_load_test(users=1, duration=0.1, db=str(real))
        self.assertFalse(real.exists())

    def test_no_real_network(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("network used")):
            report = load_test.run_load_test(users=1, duration=0.2, seed=4)
        self.assertGreater(report["operations"], 0)

    def test_cli_render_is_human_readable(self):
        report = load_test.run_load_test(users=1, duration=0.2, seed=5)
        text = load_test.render_table(report)
        self.assertIn("RPS", text)
        self.assertIn("discovery", text)
        self.assertNotIn("load-owner-", text)


class ThinkTimeTest(unittest.TestCase):
    def test_think_time_paces_the_user(self):
        report = load_test.run_load_test(users=1, duration=1.0, think_ms=100)
        self.assertEqual(report["think_ms"], 100)
        self.assertGreater(report["operations"], 0)
        # С паузой 100 мс за секунду физически не больше ~15 операций.
        self.assertLess(report["operations"], 30)

    def test_negative_think_time_is_rejected(self):
        with self.assertRaises(ValueError):
            load_test.run_load_test(users=1, duration=1.0, think_ms=-1)


if __name__ == "__main__":
    unittest.main()
