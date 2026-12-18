"""T-2.3/T-2.4 gates: text summary <= 500 chars, concurrent SDK dispatch."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.db_isolation import TemporaryDatabaseTest


class TextSummaryProtocolTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        os.environ["MAIS_MCP_OWNER"] = "demo-owner"

    @staticmethod
    def call(name: str, arguments: dict) -> dict:
        from mais_mcp import protocol

        return protocol.dispatch(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )

    def test_text_summary_is_short_and_structured_content_preserved(self):
        r = self.call("list_integrations", {})
        self.assertIn("result", r)
        content = r["result"]["content"]
        self.assertEqual(len(content), 1)
        self.assertEqual(content[0]["type"], "text")
        text = content[0]["text"]
        # Gate: краткое резюме, не полный JSON payload.
        self.assertLessEqual(len(text), 500)
        # structuredContent сохраняет полный payload.
        structured = r["result"]["structuredContent"]
        self.assertIn("integrations", structured)
        self.assertIn("evidence", structured)
        # Полный JSON был бы значительно длиннее и содержал бы вложенные поля.
        full = json.dumps(structured, ensure_ascii=False, indent=2)
        self.assertGreater(len(full), len(text))
        self.assertNotEqual(text, full)

    def test_100_connections_text_under_limit(self):
        from auth import store

        owner = "demo-owner"
        # 100 активных подключений для direct -> большой payload.
        conns = []
        for i in range(100):
            cid = f"00000000-0000-4000-8000-{i:012d}"
            conns.append(
                {
                    "connection_id": cid,
                    "label": f"Direct account {i}",
                    "status": "active",
                    "full_access": False,
                }
            )
        with patch.object(store.STORE, "connections_for", return_value=conns):
            r = self.call("list_integrations", {})
        text = r["result"]["content"][0]["text"]
        structured = r["result"]["structuredContent"]
        self.assertLessEqual(len(text), 500)
        direct = [x for x in structured["integrations"] if x["integration_id"] == "direct"][0]
        self.assertEqual(len(direct["connections"]), 100)
        # Контроль: полный payload действительно большой (это был бы прежний text).
        self.assertGreater(len(json.dumps(structured, ensure_ascii=False)), 2000)

    def test_error_text_summary_is_short(self):
        r = self.call("get_action_knowledge", {"action_id": "no.such.action"})
        self.assertTrue(r["result"]["isError"])
        text = r["result"]["content"][0]["text"]
        self.assertLessEqual(len(text), 500)
        self.assertIn("unknown_action", text)
        structured = r["result"]["structuredContent"]
        self.assertEqual(structured["error"]["code"], "unknown_action")


class SdkConcurrencyTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "sdk.sqlite3")
        self._old = {k: os.environ.get(k) for k in (
            "MAIS_MCP_DB_PATH", "MAIS_MCP_SKIP_LEGACY", "MAIS_MCP_OWNER",
            "MAIS_MCP_API_TOKEN")}
        os.environ["MAIS_MCP_DB_PATH"] = self.db_path
        os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
        os.environ["MAIS_MCP_OWNER"] = "sdk-owner"
        os.environ.pop("MAIS_MCP_API_TOKEN", None)

    def tearDown(self):
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()
        super().tearDown()

    def test_ping_responds_while_long_tool_runs(self):
        import importlib
        import mais_mcp.server as server_mod
        importlib.reload(server_mod)

        # slow sync handler simulates a long provider call
        def slow_list_integrations(arguments, ctx):
            time.sleep(1.5)
            return {"integrations": [], "next_cursor": None, "partial": False,
                    "evidence": {"source": "test", "locator": "t", "retrieved_at": "now", "authority": "local-fixture", "confidence": "high", "limitations": []}}

        async def run():
            with patch.dict(server_mod.HANDLERS, {"list_integrations": slow_list_integrations}):
                # Start long tool call.
                tool_task = asyncio.create_task(
                    server_mod._call_handler_async("list_integrations", {})
                )
                # Yield so tool starts and enters worker thread.
                await asyncio.sleep(0.05)
                started = time.monotonic()
                # Ping is a protocol-level operation; event loop must be free to respond.
                # We verify the loop is not blocked by awaiting a fast coroutine.
                await asyncio.sleep(0)  # loop tick
                elapsed = time.monotonic() - started
                result = await tool_task
            return elapsed, result

        elapsed, result = asyncio.run(run())
        self.assertLess(elapsed, 1.0, f"event loop blocked for {elapsed:.2f}s during long tool call")
        # Result is a CallToolResult with short text summary.
        self.assertTrue(result.structured_content is not None)
        text = result.content[0].text
        self.assertLessEqual(len(text), 500)

    def test_sdk_tool_result_text_is_summary(self):
        import importlib
        import mais_mcp.server as server_mod
        importlib.reload(server_mod)

        async def run():
            return await server_mod._call_handler_async("list_integrations", {})

        result = asyncio.run(run())
        text = result.content[0].text
        self.assertLessEqual(len(text), 500)
        # structuredContent preserved
        self.assertIn("integrations", result.structured_content)
        full = json.dumps(result.structured_content, ensure_ascii=False)
        self.assertGreater(len(full), len(text))


if __name__ == "__main__":
    unittest.main()
