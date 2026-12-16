"""SVG-атлас иконок: спрайт и страница."""

from __future__ import annotations

import os
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from auth.secrets import generate_key
from webapp import create_app

ROOT = Path(__file__).resolve().parents[1]
NS = "{http://www.w3.org/2000/svg}"


class IconAtlasTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old = {k: os.environ.get(k) for k in (
            "MAIS_MCP_DB_PATH", "MAIS_MCP_TOKEN_ENCRYPTION_KEY", "MAIS_MCP_SKIP_LEGACY")}
        os.environ["MAIS_MCP_DB_PATH"] = "/tmp/opencode/test-icons.sqlite3"
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
        for suffix in ("", "-wal", "-shm"):
            Path("/tmp/opencode/test-icons.sqlite3" + suffix).unlink(missing_ok=True)
        cls.app = create_app()
        cls.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        cls.client = cls.app.test_client()

    @classmethod
    def tearDownClass(cls):
        for suffix in ("", "-wal", "-shm"):
            Path("/tmp/opencode/test-icons.sqlite3" + suffix).unlink(missing_ok=True)
        for key, value in cls.old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_sprite_has_service_symbols(self):
        root = ET.parse(ROOT / "static" / "icons" / "atlas.svg").getroot()
        ids = {el.get("id") for el in root.findall(f"{NS}symbol")}
        for name in ("service-direct", "service-metrica", "service-wordstat",
                     "service-callibri", "service-yandex-id",
                     "ui-activity", "ui-folder", "ui-key", "ui-plug"):
            self.assertIn(name, ids)

    def test_service_icons_are_used_on_landing(self):
        body = self.client.get("/").get_data(as_text=True)
        self.assertIn("icons/atlas.svg#service-direct", body)
        self.assertIn("icons/atlas.svg#service-callibri", body)


if __name__ == "__main__":
    unittest.main()
