"""P5-интеграция Диска и Аудиторий в фасад, кабинет и OAuth."""

from __future__ import annotations

import os
import unittest

from auth.secrets import generate_key
from billing.units import units_for
from integrations import registry
from mais_mcp import handlers
from storage import cabinet
from tests.db_isolation import TemporaryDatabaseTest


class P5FacadeTest(unittest.TestCase):
    def test_list_integrations_has_seven_sources(self):
        codes = [code for code, _label, _summary, _requires in handlers.INTEGRATIONS]
        self.assertEqual(
            codes,
            ["direct", "direct2", "metrica", "wordstat", "callibri", "disk", "audience", "max", "vk_ads", "appmetrica", "mediametrica", "webmaster", "tovary", "market", "spravochnik"],
        )

    def test_p5_sources_require_a_connection(self):
        requires = {code: flag for code, _l, _s, flag in handlers.INTEGRATIONS}
        self.assertTrue(requires["disk"])
        self.assertTrue(requires["audience"])
        self.assertTrue(requires["max"])
        self.assertNotIn("disk", handlers.ACCOUNTLESS_SOURCES)
        self.assertNotIn("max", handlers.ACCOUNTLESS_SOURCES)

    def test_cabinet_knows_p5_sources(self):
        self.assertIn("disk", cabinet.SOURCES)
        self.assertIn("audience", cabinet.SOURCES)
        self.assertIn("max", cabinet.SOURCES)
        # P5 sources remain present in order; newer integrations may follow.
        self.assertTrue(
            cabinet.SOURCE_ORDER.index("disk") < cabinet.SOURCE_ORDER.index("audience") < cabinet.SOURCE_ORDER.index("max")
        )
        self.assertEqual(cabinet.SOURCES["disk"]["category"], "Файлы и документы")
        self.assertEqual(cabinet.SOURCES["max"]["category"], "Мессенджеры")

    def test_manifests_are_available(self):
        for code in ("disk", "audience"):
            self.assertTrue(registry.get(code).available, code)
            self.assertTrue(registry.get(code).oauth, code)
        self.assertTrue(registry.get("max").available)
        self.assertFalse(registry.get("max").oauth)

    def test_units_for_p5_actions(self):
        self.assertEqual(units_for("disk.files.read_text"), 2)
        self.assertEqual(units_for("disk.files.upload_text", "prepare"), 5)
        self.assertEqual(units_for("disk.files.list"), 1)
        self.assertEqual(units_for("audience.segments.list"), 1)
        self.assertEqual(units_for("max.messages.list"), 2)
        self.assertEqual(units_for("max.messages.send", "prepare"), 5)
        self.assertEqual(units_for("max.messages.edit", "execute"), 5)
        self.assertEqual(units_for("max.messages.delete", "prepare"), 5)
        self.assertEqual(units_for("max.me.get"), 1)

    def test_catalog_actions_have_registry_methods(self):
        from catalog import loader
        from providers.registry import method_for

        for action_id, action in loader.load_actions().items():
            if action.get("source") in ("disk", "audience", "max"):
                with self.subTest(action_id=action_id):
                    self.assertEqual(method_for(action_id), "read")


class P5LiveDispatchTest(unittest.TestCase):
    def test_disk_and_audience_live_dispatch_goes_through_backend_read(self):
        from unittest.mock import MagicMock, patch

        from mais_mcp import handlers

        cases = [
            ("disk", "disk.files.list"),
            ("audience", "audience.segments.list"),
        ]
        for source, action_id in cases:
            with self.subTest(source=source):
                action = {
                    "action_id": action_id,
                    "source": source,
                    "provider": {"method": "generic_read"},
                    "modes": ["read"],
                    "requires_connection": True,
                }
                backend = MagicMock()
                backend.accepts_context = True
                backend.read.return_value = {"ok": True, "source": source}
                with patch.dict(
                    "os.environ",
                    {
                        "MAIS_MCP_PROVIDER_BACKEND": "live",
                        "MAIS_MCP_LIVE_SOURCES": source,
                    },
                ), patch(
                    "providers.registry.backend_for", return_value=backend
                ) as backend_for, patch(
                    "providers.registry.method_for", return_value="read"
                ):
                    out = handlers.call_provider(
                        action,
                        {"limit": 1},
                        connection={
                            "token_ref": "tok",
                            "source": source,
                            "owner": "o",
                            "connection_id": "c",
                        },
                    )
                self.assertEqual(out, {"ok": True, "source": source})
                backend_for.assert_called_once_with(source)
                backend.read.assert_called_once()
                self.assertEqual(backend.read.call_args.args[0], action_id)
                self.assertEqual(backend.read.call_args.args[1], {"limit": 1})
                self.assertEqual(backend.read.call_args.kwargs["context"].token_ref, "tok")


class P5OAuthTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        self._old_key = os.environ.get("MAIS_MCP_TOKEN_ENCRYPTION_KEY")
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        super().setUp()

    def tearDown(self):
        super().tearDown()
        if self._old_key is None:
            os.environ.pop("MAIS_MCP_TOKEN_ENCRYPTION_KEY", None)
        else:
            os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = self._old_key

    def test_oauth_connection_accepts_p5_sources(self):
        for source in ("disk", "audience"):
            with self.subTest(source=source):
                cid = cabinet.add_oauth_connection(
                    "p5.owner", source, "p5.owner", "access", "refresh",
                    "2030-01-01T00:00:00Z",
                )
                self.assertTrue(cid)
                row = cabinet.oauth_tokens(cid)
                self.assertEqual(row["access_token"], "access")

    def test_unknown_source_is_still_rejected(self):
        with self.assertRaises(ValueError):
            cabinet.add_oauth_connection("p5.owner", "nope", "l", "a", "r", "")


if __name__ == "__main__":
    unittest.main()
