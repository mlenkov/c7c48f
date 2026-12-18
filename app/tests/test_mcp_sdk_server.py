"""T-2.2 gate: SDK v2 MCPServer HTTP/stdio surface."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path

import httpx

from tests.db_isolation import TemporaryDatabaseTest


def _parse_mcp_response(r: httpx.Response) -> dict:
    ct = (r.headers.get("content-type") or "").lower()
    if "application/json" in ct:
        return r.json()
    # SSE: find last data: line
    for line in reversed(r.text.splitlines()):
        if line.startswith("data: "):
            return json.loads(line[6:])
    raise AssertionError(f"no MCP payload in response: {ct} {r.text[:200]}")


class _SDKHTTPTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "sdk.sqlite3")
        self._old = {k: os.environ.get(k) for k in (
            "MAIS_MCP_DB_PATH", "MAIS_MCP_SKIP_LEGACY", "MAIS_MCP_OWNER",
            "MAIS_MCP_API_TOKEN", "MAIS_MCP_ALLOWED_ORIGINS")}
        os.environ["MAIS_MCP_DB_PATH"] = self.db_path
        os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
        os.environ["MAIS_MCP_OWNER"] = "sdk-owner"
        os.environ.pop("MAIS_MCP_API_TOKEN", None)
        os.environ["MAIS_MCP_ALLOWED_ORIGINS"] = "https://allowed.example"
        import importlib, mais_mcp.http as http_mod
        importlib.reload(http_mod)
        self.http_mod = http_mod

    def tearDown(self):
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()
        super().tearDown()

    def _client(self):
        transport = httpx.ASGITransport(app=self.http_mod.app, raise_app_exceptions=False)
        return httpx.AsyncClient(transport=transport, base_url="http://testserver")

    def _run(self, coro_factory):
        async def run():
            async with self.http_mod._sdk_app.router.lifespan_context(self.http_mod._sdk_app):
                return await coro_factory()
        return asyncio.run(run())

    def test_invalid_bearer_returns_401(self):
        async def go():
            async with self._client() as c:
                return await c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                                    headers={"Authorization": "Bearer bad"})
        r = self._run(go)
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.json()["error"]["code"], "unauthenticated")

    def test_origin_evil_rejected(self):
        from storage import cabinet
        tok = cabinet.create_token("sdk-owner", "agent", days=1)
        async def go():
            async with self._client() as c:
                return await c.post(
                    "/mcp",
                    json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                          "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                     "clientInfo": {"name": "t", "version": "1"}}},
                    headers={
                        "Authorization": f"Bearer {tok['token']}",
                        "Origin": "https://evil.com",
                        "Accept": "application/json, text/event-stream",
                        "Content-Type": "application/json",
                    },
                )
        r = self._run(go)
        self.assertIn(r.status_code, (400, 403, 421))
        body = r.text.lower()
        self.assertTrue(("origin" in body) or ("forbidden" in body) or (r.status_code in (403, 421)))

    def test_valid_bearer_initialize_over_http(self):
        from storage import cabinet
        tok = cabinet.create_token("sdk-owner", "agent", days=1)
        async def go():
            async with self._client() as c:
                return await c.post(
                    "/mcp",
                    json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                          "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                     "clientInfo": {"name": "t", "version": "1"}}},
                    headers={
                        "Authorization": f"Bearer {tok['token']}",
                        "Accept": "application/json, text/event-stream",
                        "Content-Type": "application/json",
                    },
                )
        r = self._run(go)
        self.assertEqual(r.status_code, 200, r.text[:500])
        data = _parse_mcp_response(r)
        self.assertIn("result", data)
        self.assertEqual(data["result"]["serverInfo"]["name"], "mais-mcp")


if __name__ == "__main__":
    unittest.main()
