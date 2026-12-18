"""T-5.4 / ADR-09: VK Ads read-only integration.

Covers:
- manifest/catalog/registry wiring (architecture proof, no handlers edits)
- read-only wave policy (no write/delete)
- contract schemas / required / unknown fields
- owner isolation: foreign connection_id refused before provider HTTP
- mock provider shapes
- execute(read) pass on mock (fixture mode via MCP handler)
"""

from __future__ import annotations

import io
import json
import os
import unittest
import urllib.error
from unittest.mock import patch
from urllib.parse import urlparse

from tests.db_isolation import TemporaryDatabaseTest


CID_VK = "11111111-2222-4333-8444-555555555501"
CID_FOREIGN = "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071"  # belongs to demo-owner direct fixture


class _FakeResponse:
    def __init__(self, payload: dict):
        self._payload = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class VkAdsCatalogContractTest(unittest.TestCase):
    def test_manifest_registered_and_available(self):
        from integrations import registry

        d = registry.get("vk_ads")
        self.assertEqual(d.code, "vk_ads")
        self.assertTrue(d.available)
        self.assertTrue(d.requires_connection)
        self.assertFalse(d.oauth)
        self.assertEqual(d.auth.kind, "manual")
        self.assertEqual(d.auth.identity, "account_id")
        field_keys = [f.key for f in d.auth.fields]
        self.assertIn("access_token", field_keys)
        self.assertIn("account_id", field_keys)

    def test_catalog_actions_are_read_only(self):
        from catalog.loader import load_actions

        actions = {k: v for k, v in load_actions().items() if k.startswith("vk_ads.")}
        self.assertGreaterEqual(len(actions), 10)
        self.assertLessEqual(len(actions), 15)
        forbidden = ("create", "update", "delete", "remove", "mute", "pause", "start", "stop", "write")
        for action_id, action in actions.items():
            self.assertEqual(action.get("source"), "vk_ads", action_id)
            self.assertEqual(action.get("modes"), ["read"], action_id)
            self.assertTrue(action.get("requires_connection"), action_id)
            lowered = action_id.lower()
            for marker in forbidden:
                self.assertNotIn(marker, lowered, action_id)
            # provider method stays generic_read so fixture auto-registration works without handlers edits
            self.assertEqual(action["provider"]["method"], "generic_read", action_id)
            # schema must be an object schema
            schema = action.get("input_schema") or {}
            self.assertEqual(schema.get("type"), "object", action_id)

    def test_write_delete_action_id_rejected_by_backend_policy(self):
        from providers.vk_ads.live import VkAdsBackend

        backend = VkAdsBackend()
        # even if someone tried to sneak a write action id, backend must refuse
        with patch.dict(os.environ, {"MAIS_MCP_VK_ADS_ENABLED": "1"}):
            with self.assertRaises(Exception) as ctx:
                backend.read("vk_ads.campaigns.delete", {}, context=None)
        # invalid_input / provider_unavailable - but must not perform any HTTP
        msg = str(ctx.exception)
        self.assertTrue(
            "read-only" in msg.lower() or "not implemented" in msg.lower() or "not allowed" in msg.lower(),
            msg,
        )

    def test_registry_wiring(self):
        from providers.registry import backend_for, method_for

        self.assertEqual(method_for("vk_ads.campaigns.list"), "read")
        backend = backend_for("vk_ads")
        from providers.vk_ads.live import VkAdsBackend

        self.assertIsInstance(backend, VkAdsBackend)


class VkAdsMockProviderTest(unittest.TestCase):
    def test_mock_shapes_and_evidence(self):
        from providers.vk_ads.mock import VkAdsMockBackend

        backend = VkAdsMockBackend()
        cases = [
            ("vk_ads.account.get", {}, "item"),
            ("vk_ads.clients.list", {"limit": 1}, "items"),
            ("vk_ads.campaigns.list", {"limit": 1}, "items"),
            ("vk_ads.campaigns.get", {"campaign_id": 1}, "item"),
            ("vk_ads.ad_groups.list", {"limit": 1}, "items"),
            ("vk_ads.ad_groups.get", {"ad_group_id": 1}, "item"),
            ("vk_ads.ads.list", {"limit": 1}, "items"),
            ("vk_ads.ads.get", {"ad_id": 1}, "item"),
            ("vk_ads.statistics.get", {"id": 1, "object_type": "campaign", "date_from": "2026-12-01", "date_to": "2026-12-02"}, "items"),
            ("vk_ads.demographics.get", {"id": 1, "object_type": "campaign", "date_from": "2026-12-01", "date_to": "2026-12-02"}, "items"),
            ("vk_ads.countries.list", {"limit": 10}, "items"),
            ("vk_ads.regions.list", {"country_id": 1, "limit": 10}, "items"),
        ]
        for action_id, args, key in cases:
            with self.subTest(action_id=action_id):
                out = backend.read(action_id, args, context=None)
                self.assertIn(key, out)
                self.assertEqual(out["evidence"]["authority"], "local-fixture")
                self.assertIn("vk_ads", out["evidence"]["locator"])

    def test_mock_unknown_action_fails(self):
        from providers.vk_ads.mock import VkAdsMockBackend

        backend = VkAdsMockBackend()
        with self.assertRaises(KeyError):
            backend.read("vk_ads.campaigns.delete", {}, context=None)


class VkAdsLiveAdapterTest(unittest.TestCase):
    def setUp(self):
        from providers.vk_ads.live import VkAdsBackend

        self.backend = VkAdsBackend(base="https://ads.vk.test/api/v2")
        self.ctx = type("Ctx", (), {"token_ref": "vk-ads-token", "account_ref": "1001", "source": "vk_ads"})()

    def test_disabled_by_default_flag(self):
        from providers.yandex.common import ProviderError

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MAIS_MCP_VK_ADS_ENABLED", None)
            with self.assertRaises(ProviderError) as ctx:
                self.backend.read("vk_ads.campaigns.list", {}, context=self.ctx)
        self.assertEqual(ctx.exception.code, "provider_unavailable")
        self.assertIn("MAIS_MCP_VK_ADS_ENABLED", str(ctx.exception))

    def test_missing_token_ref_rejected_before_http(self):
        from providers.yandex.common import ProviderError

        bad_ctx = type("Ctx", (), {"token_ref": "", "account_ref": "1001", "source": "vk_ads"})()
        with patch.dict(os.environ, {"MAIS_MCP_VK_ADS_ENABLED": "1"}):
            with patch("urllib.request.urlopen") as urlopen:
                with self.assertRaises(ProviderError) as ctx:
                    self.backend.read("vk_ads.campaigns.list", {}, context=bad_ctx)
        urlopen.assert_not_called()
        self.assertEqual(ctx.exception.code, "provider_unavailable")

    def test_read_calls_vk_api_with_bearer_token_and_no_secret_leak(self):
        payload = {"items": [{"id": 1, "name": "C1"}], "count": 1}
        with patch.dict(os.environ, {"MAIS_MCP_VK_ADS_ENABLED": "1"}):
            with patch("providers.yandex.live._token", return_value="vk-secret-token") as tok:
                with patch("urllib.request.urlopen", return_value=_FakeResponse(payload)) as urlopen:
                    out = self.backend.read("vk_ads.campaigns.list", {"limit": 10}, context=self.ctx)
        tok.assert_called_once_with("vk-ads-token")
        req = urlopen.call_args.args[0]
        self.assertEqual(req.get_header("Authorization"), "Bearer vk-secret-token")
        self.assertIn("/ad_plans.json", req.full_url)
        self.assertEqual(out["items"][0]["id"], 1)
        self.assertEqual(out["evidence"]["source"], "live://vk-ads")
        self.assertNotIn("vk-secret-token", json.dumps(out, ensure_ascii=False))

    def test_statistics_requires_fields(self):
        from providers.yandex.common import ProviderError

        with patch.dict(os.environ, {"MAIS_MCP_VK_ADS_ENABLED": "1"}):
            with patch("providers.yandex.live._token", return_value="t"):
                with patch("urllib.request.urlopen") as urlopen:
                    with self.assertRaises(ProviderError) as ctx:
                        self.backend.read("vk_ads.statistics.get", {"id": 1}, context=self.ctx)
        urlopen.assert_not_called()
        self.assertEqual(ctx.exception.code, "invalid_input")

    def test_write_like_action_rejected_before_http(self):
        from providers.yandex.common import ProviderError

        with patch.dict(os.environ, {"MAIS_MCP_VK_ADS_ENABLED": "1"}):
            with patch("urllib.request.urlopen") as urlopen:
                with self.assertRaises(ProviderError) as ctx:
                    self.backend.read("vk_ads.campaigns.delete", {"campaign_id": 1}, context=self.ctx)
        urlopen.assert_not_called()
        self.assertIn(ctx.exception.code, {"invalid_input", "provider_unavailable"})

    def test_http_error_normalized(self):
        from providers.yandex.common import ProviderError

        err = urllib.error.HTTPError(
            "https://ads.vk.test/api/v2/ad_plans.json", 401, "Unauthorized", {},
            io.BytesIO(b'{"error":"unauthorized"}')
        )
        with patch.dict(os.environ, {"MAIS_MCP_VK_ADS_ENABLED": "1"}):
            with patch("providers.yandex.live._token", return_value="t"):
                with patch("urllib.request.urlopen", side_effect=err):
                    with self.assertRaises(ProviderError) as ctx:
                        self.backend.read("vk_ads.campaigns.list", {}, context=self.ctx)
        self.assertIn(ctx.exception.code, {"reauth_required", "provider_unauthorized"})


class VkAdsHandlerIntegrationTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        os.environ["MAIS_MCP_OWNER"] = "demo-owner"
        from auth.store import STORE
        from storage import db

        self.store = STORE
        self.store._knowledge.clear()
        # Register a vk_ads connection for the owner.
        self.vk_cid = CID_VK
        db.execute(
            "INSERT INTO connections(connection_id,source,owner,label,account_ref,site_id,token_ref,full_access) "
            "VALUES(?,?,?,?,?,?,?,0)",
            (self.vk_cid, "vk_ads", "demo-owner", "Demo VK cabinet", "1001", None, "vk-ads-token-ref"),
        )

    @staticmethod
    def call(name: str, arguments: dict) -> dict:
        from mais_mcp import protocol

        r = protocol.dispatch(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
        )
        return r["result"]["structuredContent"]

    def test_list_integrations_shows_vk_ads_when_available(self):
        data = self.call("list_integrations", {})
        vk = next((i for i in data["integrations"] if i["integration_id"] == "vk_ads"), None)
        self.assertIsNotNone(vk)
        self.assertTrue(vk["requires_connection"])
        ids = [c["connection_id"] for c in vk["connections"]]
        self.assertIn(self.vk_cid, ids)

    def test_search_and_knowledge_and_execute_read_pass_on_mock(self):
        # search
        found = self.call("search_actions", {"query": "vk_ads campaigns"})
        ids = [a["action_id"] for a in found.get("actions", [])]
        self.assertIn("vk_ads.campaigns.list", ids)

        # knowledge
        card = self.call("get_action_knowledge", {"action_id": "vk_ads.campaigns.list"})
        self.assertEqual(card["action_id"], "vk_ads.campaigns.list")
        self.assertIn("input_schema", card)
        self.assertEqual(card["confirmation"]["required"], False)

        # execute(read) in fixture mode (default) - generic_read auto-registered by fixture
        out = self.call(
            "execute_action",
            {
                "action_id": "vk_ads.campaigns.list",
                "connection_id": self.vk_cid,
                "mode": "read",
                "input": {"limit": 10},
            },
        )
        self.assertNotIn("error", out)
        self.assertEqual(out["action_id"], "vk_ads.campaigns.list")
        self.assertEqual(out["mode"], "read")
        self.assertIn("result", out)
        self.assertEqual(out["evidence"]["authority"], "local-fixture")

    def test_foreign_connection_rejected_before_provider_call(self):
        # foreign connection is a direct connection owned by same owner in fixtures? no:
        # use a real direct connection id from fixtures but for vk_ads action => source mismatch.
        # Also test a non-existent connection.
        self.call("get_action_knowledge", {"action_id": "vk_ads.campaigns.list"})
        out = self.call(
            "execute_action",
            {
                "action_id": "vk_ads.campaigns.list",
                "connection_id": "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071",
                "mode": "read",
                "input": {},
            },
        )
        self.assertIn("error", out)
        # must be refused as source mismatch / not found, not a provider call
        self.assertIn(out["error"]["code"], {"source_mismatch", "connection_not_found", "access_denied"})

    def test_missing_connection_rejected(self):
        self.call("get_action_knowledge", {"action_id": "vk_ads.campaigns.list"})
        out = self.call(
            "execute_action",
            {
                "action_id": "vk_ads.campaigns.list",
                "connection_id": None,
                "mode": "read",
                "input": {},
            },
        )
        self.assertIn("error", out)
        self.assertEqual(out["error"]["code"], "invalid_input")
        self.assertEqual(out["error"]["details"]["reason"], "connection_required")


if __name__ == "__main__":
    unittest.main()
