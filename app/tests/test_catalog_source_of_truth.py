import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from catalog import loader


class CatalogSchemaValidationTests(unittest.TestCase):
    def test_missing_required_field_fails(self):
        card = {
            "action_id": "demo.bad",
            "source": "demo",
            # summary missing
            "provider": {"method": "generic_read"},
            "input_schema": {"type": "object"},
            "output_schema": {"type": "object"},
            "requires_connection": False,
            "confirmation": {"required": False},
            "modes": ["read"],
            "limits": [],
            "examples": [],
            "evidence_basis": {"type": "fixture"},
        }
        with self.assertRaises(ValueError) as ctx:
            loader.validate_action_card(card, source="demo.bad.json")
        self.assertIn("summary", str(ctx.exception))

    def test_load_rejects_invalid_card(self):
        with tempfile.TemporaryDirectory() as td:
            actions = Path(td) / "actions"
            actions.mkdir()
            bad = {
                "action_id": "demo.bad",
                "source": "demo",
                "summary": "x",
                "provider": {"method": "generic_read"},
                "input_schema": {"type": "object"},
                "output_schema": {"type": "object"},
                "requires_connection": False,
                "confirmation": {"required": False},
                "modes": [],  # minItems 1
                "limits": [],
                "examples": [],
                "evidence_basis": {"type": "fixture"},
            }
            (actions / "demo.bad.json").write_text(json.dumps(bad), encoding="utf-8")
            with patch.object(loader, "ACTIONS_DIR", actions):
                loader.reset_cache()
                try:
                    with self.assertRaises(ValueError):
                        loader.load_actions()
                finally:
                    loader.reset_cache()


class CatalogSourceOfTruthTests(unittest.TestCase):
    def test_action_method_generated_from_catalog(self):
        # ACTION_METHOD must be derived from catalog cards (no manual drift).
        from providers import registry

        actions = loader.load_actions()
        expected = {
            aid: card["provider"]["live_method"]
            for aid, card in actions.items()
            if isinstance((card.get("provider") or {}).get("live_method"), str)
            and card["provider"]["live_method"]
        }
        self.assertEqual(registry.ACTION_METHOD, expected)
        # sanity: known values preserved
        self.assertEqual(registry.ACTION_METHOD["direct.campaigns.list"], "campaigns")
        self.assertEqual(registry.ACTION_METHOD["metrica.counters.list"], "read")
        self.assertNotIn("wordstat.xmlriver.top_requests.get", registry.ACTION_METHOD)

    def test_handlers_has_no_source_hardcode_dispatch(self):
        # Canary: new integration must not require handlers edits.
        # Mutation "add if source=='new' in handlers" fails this test.
        handlers_src = Path(__file__).resolve().parents[1].joinpath("mais_mcp/handlers.py").read_text(encoding="utf-8")
        forbidden = [
            'source in ("direct", "metrica", "max")',
            "source in ('direct', 'metrica', 'max')",
            'elif source == "callibri"',
            "elif source == 'callibri'",
            'if source == "wordstat"',
            "if source == 'wordstat'",
            "impl = LIVE",
        ]
        for token in forbidden:
            with self.subTest(token=token):
                self.assertNotIn(token, handlers_src)

    def test_new_fixture_integration_works_via_catalog_and_adapter_only(self):
        # New integration added only via catalog + adapter, 0 handlers edits.
        # We simulate by loading actions from a temp catalog containing a fake
        # integration card and calling fixture dispatch.
        from mais_mcp import handlers

        with tempfile.TemporaryDirectory() as td:
            actions_dir = Path(td) / "actions"
            actions_dir.mkdir()
            card = {
                "action_id": "newdemo.items.list",
                "source": "newdemo",
                "title": "New demo",
                "summary": "Demo integration",
                "provider": {"adapter": "fixture", "method": "generic_read", "action_id": "newdemo.items.list"},
                "input_schema": {"type": "object", "additionalProperties": True},
                "output_schema": {"type": "object", "additionalProperties": True},
                "requires_connection": False,
                "confirmation": {"required": False},
                "modes": ["read"],
                "limits": [],
                "examples": [],
                "evidence_basis": {"type": "fixture"},
            }
            (actions_dir / "newdemo.items.list.json").write_text(json.dumps(card), encoding="utf-8")

            # fake fixture adapter (only adapter + catalog card, no handlers edits)
            fake_methods = {
                "newdemo_items_list": lambda args: {"items": [args], "source": "newdemo", "action_id": "newdemo.items.list"},
            }
            with patch.object(loader, "ACTIONS_DIR", actions_dir), \
                 patch.object(handlers, "METHODS", fake_methods), \
                 patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "fixture"}, clear=False):
                loader.reset_cache()
                try:
                    actions = loader.load_actions()
                    self.assertIn("newdemo.items.list", actions)
                    result = handlers.call_provider(actions["newdemo.items.list"], {"q": 1}, connection=None)
                    self.assertEqual(result["source"], "newdemo")
                    self.assertEqual(result["items"][0]["q"], 1)
                finally:
                    loader.reset_cache()


class UnifiedDispatchTests(unittest.TestCase):
    def test_live_dispatch_uses_provider_read_for_existing_sources(self):
        # Regression: live dispatch goes through Provider.read(action_id,args,context).
        from mais_mcp import handlers
        from providers.base import ConnectionContext

        calls = []

        class FakeBackend:
            def read(self, action_id, args, context=None):
                calls.append((action_id, args, context))
                return {"ok": True, "action_id": action_id}

        action = {
            "action_id": "metrica.counters.list",
            "source": "metrica",
            "requires_connection": True,
            "provider": {"method": "generic_read"},
        }
        conn = {"owner": "u1", "connection_id": "c1", "account_ref": "a1", "token_ref": "t1"}
        with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live"}, clear=False), \
             patch("providers.registry.backend_for", return_value=FakeBackend()):
            result = handlers.call_provider(action, {"limit": 1}, connection=conn)
        self.assertEqual(result["ok"], True)
        self.assertEqual(calls[0][0], "metrica.counters.list")
        self.assertEqual(calls[0][1], {"limit": 1})
        self.assertIsInstance(calls[0][2], ConnectionContext)
        self.assertEqual(calls[0][2].source, "metrica")

    def test_live_dispatch_works_for_all_registered_sources(self):
        # Regression: every catalog source with a backend is dispatchable via Provider.read.
        from mais_mcp import handlers
        from providers import registry
        from providers.base import ConnectionContext

        actions = loader.load_actions()
        by_source = {}
        for aid, card in actions.items():
            if aid.startswith("wordstat.xmlriver."):
                continue
            src = card.get("source")
            if src in registry._BACKENDS and src not in by_source:
                by_source[src] = card

        for source, card in by_source.items():
            with self.subTest(source=source):
                calls = []

                class FakeBackend:
                    def read(self, action_id, args, context=None):
                        calls.append((action_id, args, context))
                        return {"ok": True}

                conn = {"owner": "u", "connection_id": "c", "account_ref": "a", "token_ref": "tok"}
                with patch.dict(os.environ, {"MAIS_MCP_PROVIDER_BACKEND": "live"}, clear=False), \
                     patch("providers.registry.backend_for", return_value=FakeBackend()) as bf:
                    out = handlers.call_provider(card, {}, connection=conn)
                self.assertTrue(out["ok"])
                bf.assert_called_once_with(source)
                self.assertEqual(calls[0][0], card["action_id"])
                self.assertIsInstance(calls[0][2], ConnectionContext)


if __name__ == "__main__":
    unittest.main()
