"""PluginManager (P1a): discover/validate/resolve/register/freeze."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from integrations.manager import PluginManager, RepoConventionDiscovery


PLUGINS_DIR = Path(__file__).resolve().parents[1] / "integrations" / "plugins"


def _real_manifest(code: str) -> dict:
    return json.loads((PLUGINS_DIR / code / "manifest.json").read_text(encoding="utf-8"))


def _write_plugin(root: Path, code: str, manifest: dict) -> Path:
    plugin_dir = root / code
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return plugin_dir


def _manifest_for_folder(folder_code: str, *, base: str = "max", **overrides) -> dict:
    manifest = _real_manifest(base)
    manifest["code"] = folder_code
    manifest.update(overrides)
    return manifest


class PluginManagerLoadTest(unittest.TestCase):
    def test_loads_valid_plugins_and_freezes_registry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_plugin(root, "alpha", _manifest_for_folder("alpha", base="max"))
            _write_plugin(root, "beta", _manifest_for_folder("beta", base="direct"))

            registry = PluginManager().load(
                RepoConventionDiscovery(root),
                public_order=["beta", "alpha"],
            )

            self.assertEqual(registry.ordered_codes(), ("beta", "alpha"))
            self.assertEqual(len(registry), 2)
            self.assertIn("alpha", registry)
            self.assertIn("beta", registry)

            alpha = registry.get("alpha")
            self.assertEqual(alpha.info.code, "alpha")
            self.assertEqual(alpha.info.version, "0.0.0")
            self.assertEqual(alpha.info.api_version, "1")
            self.assertEqual(alpha.info.manifest, "manifest.json")
            self.assertEqual(alpha.manifest.code, "alpha")
            self.assertEqual(alpha.status, "loaded")
            self.assertIsNone(alpha.error)
            self.assertEqual(alpha.path, root / "alpha")

            # frozen / immutable
            with self.assertRaises(Exception):
                registry._ordered = ()  # type: ignore[attr-defined,misc]

    def test_missing_dependency_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = _manifest_for_folder("alpha", base="max")
            manifest["dependencies"] = ["ghost"]
            _write_plugin(root, "alpha", manifest)

            with self.assertRaises(ValueError) as ctx:
                PluginManager().load(RepoConventionDiscovery(root))
            msg = str(ctx.exception)
            self.assertIn("ghost", msg)
            self.assertIn("alpha", msg)

    def test_cycle_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a = _manifest_for_folder("alpha", base="max")
            a["dependencies"] = ["beta"]
            b = _manifest_for_folder("beta", base="direct")
            b["dependencies"] = ["alpha"]
            _write_plugin(root, "alpha", a)
            _write_plugin(root, "beta", b)

            with self.assertRaises(ValueError) as ctx:
                PluginManager().load(RepoConventionDiscovery(root))
            msg = str(ctx.exception).lower()
            self.assertTrue("cycle" in msg or "circular" in msg)
            self.assertIn("alpha", str(ctx.exception))
            self.assertIn("beta", str(ctx.exception))

    def test_manifest_code_mismatch_folder_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = _real_manifest("max")  # code "max"
            _write_plugin(root, "wrong_folder", manifest)
            with self.assertRaises(ValueError) as ctx:
                PluginManager().load(RepoConventionDiscovery(root))
            msg = str(ctx.exception)
            self.assertIn("wrong_folder", msg)
            self.assertIn("max", msg)

    def test_public_order_mismatch_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_plugin(root, "alpha", _manifest_for_folder("alpha", base="max"))
            with self.assertRaises(ValueError) as ctx:
                PluginManager().load(
                    RepoConventionDiscovery(root),
                    public_order=["alpha", "ghost"],
                )
            msg = str(ctx.exception)
            self.assertTrue(
                "ghost" in msg or "missing" in msg.lower() or "extra" in msg.lower()
            )

    def test_invalid_manifest_fails_closed_with_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugin_dir = root / "broken"
            plugin_dir.mkdir(parents=True)
            (plugin_dir / "manifest.json").write_text("{not json", encoding="utf-8")
            with self.assertRaises(ValueError) as ctx:
                PluginManager().load(RepoConventionDiscovery(root))
            self.assertIn("manifest.json", str(ctx.exception))

    def test_malformed_meta_key_types_fail_closed_with_path(self):
        bad_values = [
            ("dependencies", "direct"),
            ("dependencies", None),
            ("dependencies", [1]),
            ("requires", "x"),
            ("provides", {"a": 1}),
            ("version", 1),
        ]
        for key, bad in bad_values:
            with self.subTest(key=key, bad=bad):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    manifest = _manifest_for_folder("alpha", base="max")
                    manifest[key] = bad
                    _write_plugin(root, "alpha", manifest)
                    with self.assertRaises(ValueError) as ctx:
                        PluginManager().load(RepoConventionDiscovery(root))
                    msg = str(ctx.exception)
                    self.assertIn("manifest.json", msg)
                    self.assertIn(key, msg)


if __name__ == "__main__":
    unittest.main()
