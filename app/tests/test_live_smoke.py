"""Live-smoke не печатает секреты и честно размечает состояния."""

from __future__ import annotations

import runpy
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from catalog import loader
from mais_mcp.validators import validate_schema

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "live_smoke.py"


def _load():
    return runpy.run_path(str(SCRIPT))


class RedactionTest(unittest.TestCase):
    def setUp(self):
        self.redact = _load()["_redact"]

    def test_redacts_authorization_header(self):
        text = "HTTP 401: Authorization: Bearer secret-value-123"
        cleaned = self.redact(text)
        self.assertNotIn("secret-value-123", cleaned)
        self.assertIn("Authorization: ***", cleaned)

    def test_redacts_query_token(self):
        cleaned = self.redact("url?user_token=secret-value-123&site_id=1")
        self.assertNotIn("secret-value-123", cleaned)
        self.assertIn("user_token=***", cleaned)

    def test_redacts_json_token(self):
        cleaned = self.redact('{"access_token": "secret-value-123"}')
        self.assertNotIn("secret-value-123", cleaned)

    def test_redacts_quoted_token_name(self):
        cleaned = self.redact("Provider token 'yandex-direct-token' is not configured")
        self.assertNotIn("yandex-direct-token", cleaned)

    def test_redacts_api_key_scheme(self):
        cleaned = self.redact("Api-Key secret-value-123 rejected")
        self.assertNotIn("secret-value-123", cleaned)


class ProbeTest(unittest.TestCase):
    def setUp(self):
        self.module = _load()
        self.probe = self.module["probe"]
        self.globals = self.probe.__globals__

    def test_success_is_live(self):
        self.globals["_call"] = lambda source: {
            "items": [],
            "evidence": {
                "source": "live://test",
                "locator": "x",
                "authority": "observed-response",
            },
        }
        row = self.probe("direct", timeout_s=2)
        self.assertEqual(row["state"], "live")
        self.assertIsNone(row["error"])
        self.assertEqual(row["evidence"]["source"], "live://test")
        self.assertGreaterEqual(row["latency_ms"], 0)

    def test_direct_api_error_payload_is_not_live(self):
        self.globals["_call"] = lambda source: {
            "error": {
                "error_code": 58,
                "error_string": "Незавершенная регистрация; Authorization: Bearer leaked-58",
            }
        }
        row = self.probe("direct", timeout_s=2)
        self.assertNotEqual(row["state"], "live")
        self.assertIn("58", row["error"])
        self.assertNotIn("leaked-58", row["error"])

    def test_payload_without_observed_evidence_is_not_live(self):
        self.globals["_call"] = lambda source: {
            "items": [],
            "evidence": {"source": "live://test", "authority": "local-fixture"},
        }
        row = self.probe("metrica", timeout_s=2)
        self.assertNotEqual(row["state"], "live")
        self.assertIn("observed-response", row["error"])

    def test_missing_configuration_is_blocked(self):
        def fail(source):
            raise RuntimeError("Provider token 'x' is not configured")

        self.globals["_call"] = fail
        row = self.probe("metrica", timeout_s=2)
        self.assertEqual(row["state"], "blocked")
        self.assertIsNotNone(row["error"])
        self.assertNotIn("'x'", row["error"])

    def test_provider_failure_without_success_is_blocked(self):
        def fail(source):
            raise RuntimeError("provider HTTP 500")

        self.globals["_call"] = fail
        row = self.probe("direct", timeout_s=2)
        self.assertEqual(row["state"], "blocked")


class RegistryRoutingTest(unittest.TestCase):
    """Smoke идёт тем же маршрутом, что и execute_action: реестр → backend.read."""

    def setUp(self):
        self.module = _load()
        self.seen: list[tuple[str, dict, str]] = []

        def read(action_id, arguments):
            self.seen.append((action_id, dict(arguments), current_source[0]))
            return {"items": [], "evidence": {"source": "live://test",
                                              "authority": "observed-response"}}

        self.backend = SimpleNamespace(read=read)
        current_source = [""]

        def backend_for(source):
            current_source[0] = source
            return self.backend

        self.patcher = patch("providers.registry.backend_for", side_effect=backend_for)
        self.backend_for = self.patcher.start()

    def tearDown(self):
        self.patcher.stop()

    def test_every_source_is_routed_through_registry_read(self):
        for source in self.module["SOURCES"]:
            self.module["_call"](source)
        self.assertEqual(
            [call.args[0] for call in self.backend_for.call_args_list],
            ["direct", "metrica", "wordstat", "callibri"],
        )
        self.assertEqual(
            [(action_id, source) for action_id, _arguments, source in self.seen],
            [
                ("direct.campaigns.list", "direct"),
                ("metrica.counters.list", "metrica"),
                ("wordstat.regions.tree.get", "wordstat"),
                ("callibri.sites.list", "callibri"),
            ],
        )

    def test_probe_arguments_match_catalog_schemas(self):
        # Аргументы smoke — валидный input действия: тот же вход, что у execute_action.
        actions = loader.load_actions()
        for source, (action_id, arguments) in self.module["SPECS"].items():
            with self.subTest(source=source):
                action = actions[action_id]
                self.assertEqual(action.get("source"), source)
                self.assertEqual(validate_schema(action["input_schema"], arguments), [])

    def test_direct_probe_is_the_cheapest_valid_read(self):
        _action_id, arguments = self.module["SPECS"]["direct"]
        # Схема каталога требует FieldNames; одна строка — минимум трафика.
        self.assertIn("FieldNames", arguments)
        self.assertEqual(arguments["Page"], {"Limit": 1})

    def test_callibri_probe_without_connection_is_blocked_not_live(self):
        # Без connection-контекста Callibri не проверяется живьём: smoke обязан
        # честно показать blocked, а не success.
        def blocked(action_id, arguments):
            raise RuntimeError("connection_id must provide user_email")

        self.backend.read = blocked
        row = self.module["probe"]("callibri", timeout_s=2)
        self.assertEqual(row["state"], "blocked")


class CliTest(unittest.TestCase):
    def test_help_lists_contract_flags(self):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--help"],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        for flag in ("--source", "--json", "--timeout"):
            self.assertIn(flag, result.stdout)


if __name__ == "__main__":
    unittest.main()
