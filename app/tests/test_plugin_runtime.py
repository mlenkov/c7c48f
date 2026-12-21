"""Runtime singleton for integration plugin registry (P1a)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from integrations.manager import PluginManager, RepoConventionDiscovery
from integrations.runtime import get_registry, init_registry, reset_registry


PLUGINS_DIR = Path(__file__).resolve().parents[1] / "integrations" / "plugins"


def _real_manifest(code: str) -> dict:
    return json.loads((PLUGINS_DIR / code / "manifest.json").read_text(encoding="utf-8"))


def _write_plugin(root: Path, code: str, *, base: str = "max") -> None:
    plugin_dir = root / code
    plugin_dir.mkdir(parents=True, exist_ok=True)
    manifest = _real_manifest(base)
    manifest["code"] = code
    (plugin_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


class _FakeDiscovery:
    def __init__(self, root: Path):
        self._root = root
        self.calls = 0

    def discover(self):
        self.calls += 1
        return RepoConventionDiscovery(self._root).discover()


class PluginRuntimeTest(unittest.TestCase):
    def setUp(self):
        reset_registry()

    def tearDown(self):
        reset_registry()

    def test_get_registry_before_init_lazy_initializes_legacy_registry(self):
        # P1b: consumers may call get_registry() lazily; default init loads
        # legacy manifests when no plugin folders exist.
        reg = get_registry()
        codes = reg.ordered_codes()
        self.assertEqual(
            codes[:9],
            ("direct", "direct2", "metrica", "wordstat", "callibri", "disk", "audience", "max", "vk_ads"),
        )
        for code in ("appmetrica", "mediametrica", "webmaster", "tovary", "eda", "market", "spravochnik"):
            self.assertIn(code, codes)

    def test_init_registry_stores_singleton_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_plugin(root, "alpha", base="max")
            discovery = _FakeDiscovery(root)

            reg1 = init_registry(discovery)
            reg2 = init_registry(discovery)

            self.assertIs(reg1, reg2)
            self.assertIs(get_registry(), reg1)
            self.assertEqual(registry_order(reg1), ("alpha",))
            # second call should not rebuild
            self.assertEqual(discovery.calls, 1)

    def test_force_reload_returns_new_object(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_plugin(root, "alpha", base="max")
            discovery = _FakeDiscovery(root)

            reg1 = init_registry(discovery)
            reg2 = init_registry(discovery, force=True)

            self.assertIsNot(reg1, reg2)
            self.assertIs(get_registry(), reg2)
            self.assertEqual(registry_order(reg2), ("alpha",))
            self.assertEqual(discovery.calls, 2)

    def test_reset_registry_clears_singleton(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_plugin(root, "alpha", base="max")
            reg = init_registry(_FakeDiscovery(root))
            self.assertIs(get_registry(), reg)

            reset_registry()
            # After reset, lazy get_registry() reinitializes from default source.
            reg2 = get_registry()
            self.assertIsNot(reg, reg2)
            codes = reg2.ordered_codes()
            self.assertEqual(
                codes[:9],
                ("direct", "direct2", "metrica", "wordstat", "callibri", "disk", "audience", "max", "vk_ads"),
            )
            self.assertIn("appmetrica", codes)

    def test_default_init_missing_plugins_dir_uses_legacy_manifests(self):
        # P1b: no integrations/plugins/ folder yet, so default init falls back to
        # legacy manifests/SOURCE_ORDER (fail-closed) and exposes real registry.
        plugins_dir = Path(__file__).resolve().parents[1] / "integrations" / "plugins"
        if plugins_dir.exists():
            self.skipTest("plugins dir exists in this environment")
        reg = init_registry()
        codes = registry_order(reg)
        self.assertEqual(
            codes[:9],
            ("direct", "direct2", "metrica", "wordstat", "callibri", "disk", "audience", "max", "vk_ads"),
        )
        self.assertIn("appmetrica", codes)
        self.assertIs(get_registry(), reg)


def registry_order(reg):
    return reg.ordered_codes()


if __name__ == "__main__":
    unittest.main()
