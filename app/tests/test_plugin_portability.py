"""P2/P3: plugin folders are self-contained and portable."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from integrations.manager import PluginManager, RepoConventionDiscovery
from integrations.plugin import PluginInfo, validate_manifest_dict, validate_plugin_info

PLUGINS_ROOT = Path(__file__).resolve().parents[1] / "integrations" / "plugins"


def _copy_plugin(code: str, root: Path) -> Path:
    src = PLUGINS_ROOT / code
    dst = root / code
    shutil.copytree(src, dst)
    return dst


class MaxPluginPortabilityTest(unittest.TestCase):
    def test_plugin_folder_validates_in_isolation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            plugin_dir = _copy_plugin("max", root)

            manifest_path = plugin_dir / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest_for_validation = {
                k: v for k, v in manifest.items()
                if k not in ("version", "dependencies", "requires", "provides")
            }
            descriptor = validate_manifest_dict(manifest_for_validation, source=str(manifest_path))

            info = PluginInfo(
                code=descriptor.code,
                version=manifest.get("version", "0.0.0"),
                api_version="1",
                dependencies=tuple(manifest.get("dependencies", [])),
                requires=tuple(manifest.get("requires", [])),
                provides=tuple(manifest.get("provides", [])),
                manifest="manifest.json",
            )
            validate_plugin_info(info, manifest)

            from catalog.loader import validate_action_card

            actions_dir = plugin_dir / "actions"
            action_files = sorted(actions_dir.glob("*.json"))
            self.assertTrue(action_files)
            seen: set[str] = set()
            for path in action_files:
                data = json.loads(path.read_text(encoding="utf-8"))
                validate_action_card(data, source=path.name)
                self.assertEqual(data.get("action_id"), path.stem)
                self.assertEqual(data.get("source"), "max")
                self.assertNotIn(data["action_id"], seen)
                seen.add(data["action_id"])

            reg = PluginManager().load(RepoConventionDiscovery(root), public_order=["max"])
            self.assertEqual(reg.ordered_codes(), ("max",))
            self.assertEqual(reg.get("max").manifest.code, "max")


class DiskPluginPortabilityTest(unittest.TestCase):
    def test_plugin_folder_validates_in_isolation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            plugin_dir = _copy_plugin("disk", root)

            manifest_path = plugin_dir / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest_for_validation = {
                k: v for k, v in manifest.items()
                if k not in ("version", "dependencies", "requires", "provides")
            }
            descriptor = validate_manifest_dict(manifest_for_validation, source=str(manifest_path))

            info = PluginInfo(
                code=descriptor.code,
                version=manifest.get("version", "0.0.0"),
                api_version="1",
                dependencies=tuple(manifest.get("dependencies", [])),
                requires=tuple(manifest.get("requires", [])),
                provides=tuple(manifest.get("provides", [])),
                manifest="manifest.json",
            )
            validate_plugin_info(info, manifest)

            from catalog.loader import validate_action_card

            actions_dir = plugin_dir / "actions"
            action_files = sorted(actions_dir.glob("*.json"))
            self.assertTrue(action_files)
            seen: set[str] = set()
            for path in action_files:
                data = json.loads(path.read_text(encoding="utf-8"))
                validate_action_card(data, source=path.name)
                self.assertEqual(data.get("action_id"), path.stem)
                self.assertEqual(data.get("source"), "disk")
                self.assertNotIn(data["action_id"], seen)
                seen.add(data["action_id"])

            reg = PluginManager().load(RepoConventionDiscovery(root), public_order=["disk"])
            self.assertEqual(reg.ordered_codes(), ("disk",))
            self.assertEqual(reg.get("disk").manifest.code, "disk")


class AllPluginsPortabilityTest(unittest.TestCase):
    def test_all_plugin_folders_have_no_forbidden_literals(self):
        forbidden = ("/srv/", "/etc/mais")
        for plugin_dir in sorted(PLUGINS_ROOT.iterdir()):
            if not plugin_dir.is_dir() or plugin_dir.name == "__pycache__":
                continue
            for path in plugin_dir.rglob("*"):
                if "__pycache__" in path.parts or not path.is_file():
                    continue
                if path.suffix in (".pyc", ".pyo"):
                    continue
                text = path.read_text(encoding="utf-8", errors="ignore")
                for token in forbidden:
                    self.assertNotIn(token, text, f"{path} contains forbidden literal {token!r}")

    def test_all_plugin_folders_have_no_other_plugin_imports(self):
        for plugin_dir in sorted(PLUGINS_ROOT.iterdir()):
            if not plugin_dir.is_dir():
                continue
            code = plugin_dir.name
            for path in plugin_dir.rglob("*.py"):
                text = path.read_text(encoding="utf-8")
                for line in text.splitlines():
                    stripped = line.strip()
                    if not (stripped.startswith("import ") or stripped.startswith("from ")):
                        continue
                    if "integrations.plugins." in stripped:
                        self.assertIn(
                            f"integrations.plugins.{code}",
                            stripped,
                            f"{path}: cross-plugin import: {line}",
                        )
                    if "from integrations.plugins import" in stripped:
                        self.fail(f"{path}: imports plugin package namespace: {line}")


if __name__ == "__main__":
    unittest.main()
