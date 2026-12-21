"""P1b compat: consumers read from integration registry (byte-compatible)."""

from __future__ import annotations

import unittest


class PluginRegistryCompatTest(unittest.TestCase):
    def test_legacy_registry_matches_manifest_source_of_truth(self):
        from integrations import registry
        from integrations.registry import SOURCE_ORDER, load_manifests

        manifests = load_manifests()
        self.assertEqual(set(manifests.keys()), set(SOURCE_ORDER))
        self.assertEqual(registry.ORDER, SOURCE_ORDER)
        self.assertEqual(tuple(registry.DESCRIPTORS.keys()), SOURCE_ORDER)
        self.assertEqual(
            registry.oauth_sources(),
            ("direct", "direct2", "metrica", "disk", "audience", "appmetrica", "mediametrica", "webmaster", "tovary", "market", "spravochnik"),
        )
        self.assertEqual(registry.default_units(), 1)

    def test_handlers_integration_tuples_match_registry(self):
        from integrations import registry
        from mais_mcp.handlers import ACCOUNTLESS_SOURCES, INTEGRATIONS

        expected = tuple(
            (d.code, d.title, d.summary, d.requires_connection)
            for d in registry.available()
        )
        self.assertEqual(INTEGRATIONS, expected)
        self.assertEqual(
            ACCOUNTLESS_SOURCES,
            frozenset(code for code, _t, _s, req in expected if not req),
        )
        self.assertEqual(ACCOUNTLESS_SOURCES, frozenset({"wordstat"}))

    def test_units_for_known_actions_unchanged(self):
        from billing.units import ACTION_UNITS, DEFAULT_UNITS, units_for

        self.assertEqual(DEFAULT_UNITS, 1)
        self.assertEqual(units_for("direct.campaigns.list", "read"), 1)
        self.assertEqual(units_for("direct.reports.get", "read"), 5)
        self.assertEqual(units_for("wordstat.top_requests.get", "read"), 2)
        self.assertEqual(units_for("disk.files.upload_text", "read"), 5)
        self.assertEqual(units_for("max.messages.send", "prepare"), 5)
        self.assertEqual(units_for("max.messages.send", "execute"), 5)
        self.assertEqual(units_for("direct.campaigns.list", "status"), 0)
        # spot-check ACTION_UNITS is the same mapping object/value
        self.assertEqual(ACTION_UNITS["metrica.reports.get"], 5)
        self.assertEqual(ACTION_UNITS["callibri.calls.list"], 2)

    def test_oauth_apps_sources_match_registry_oauth_sources(self):
        from auth import oauth_apps
        from integrations import registry

        self.assertEqual(oauth_apps.SOURCES, registry.oauth_sources())
        self.assertEqual(
            oauth_apps._WEB_REDIRECT_SOURCES,
            ("metrica", "disk", "audience", "appmetrica", "mediametrica", "webmaster", "tovary", "market", "spravochnik"),
        )
        # env override semantics preserved
        import os

        old = os.environ.get("MAIS_MCP_OAUTH_WEB_REDIRECT")
        try:
            os.environ["MAIS_MCP_OAUTH_WEB_REDIRECT"] = "direct"
            self.assertTrue(oauth_apps.web_redirect("direct"))
            self.assertFalse(oauth_apps.web_redirect("metrica"))
        finally:
            if old is None:
                os.environ.pop("MAIS_MCP_OAUTH_WEB_REDIRECT", None)
            else:
                os.environ["MAIS_MCP_OAUTH_WEB_REDIRECT"] = old


if __name__ == "__main__":
    unittest.main()
