"""Контракт плагина интеграции (P1a): PluginInfo + валидация манифеста."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from pydantic import ValidationError

from integrations.descriptor import IntegrationDescriptor
from integrations.plugin import PluginInfo, validate_manifest_dict, validate_plugin_info

PLUGINS_DIR = Path(__file__).resolve().parents[1] / "integrations" / "plugins"


def _valid_manifest_dict() -> dict:
    # Реальный манифест как база: так тест не зависит от выдуманной структуры.
    return json.loads((PLUGINS_DIR / "direct" / "manifest.json").read_text(encoding="utf-8"))


class PluginInfoTest(unittest.TestCase):
    def test_plugin_info_rejects_empty_code(self):
        with self.assertRaises((ValidationError, ValueError)):
            PluginInfo(code="", version="1.0.0", api_version="1")

    def test_plugin_info_forbids_extra_fields(self):
        with self.assertRaises((ValidationError, ValueError)):
            PluginInfo(
                code="direct",
                version="1.0.0",
                api_version="1",
                secret="x",  # type: ignore[call-arg]
            )

    def test_plugin_info_has_no_secret_like_fields(self):
        forbidden = {"secret", "token", "password", "client_secret"}
        self.assertTrue(
            forbidden.isdisjoint(PluginInfo.model_fields),
            f"secret-like fields leaked into PluginInfo: {sorted(forbidden & set(PluginInfo.model_fields))}",
        )


class ManifestValidationTest(unittest.TestCase):
    def test_validate_plugin_info_code_mismatch_fails(self):
        info = PluginInfo(code="metrica", version="1.0.0", api_version="1")
        manifest = _valid_manifest_dict()  # code == "direct"
        with self.assertRaises(ValueError) as ctx:
            validate_plugin_info(info, manifest)
        msg = str(ctx.exception)
        self.assertIn("metrica", msg)
        self.assertIn("direct", msg)
        self.assertIn("mismatch", msg.lower())

    def test_manifest_validation_is_fail_closed_on_unknown_field(self):
        bad = _valid_manifest_dict()
        bad["unexpected"] = "boom"
        # Обе точки входа обязаны быть fail-closed.
        with self.assertRaises(ValueError):
            IntegrationDescriptor.from_dict(bad)
        with self.assertRaises(ValueError) as ctx:
            validate_manifest_dict(bad, source="direct.json")
        self.assertIn("direct.json", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
