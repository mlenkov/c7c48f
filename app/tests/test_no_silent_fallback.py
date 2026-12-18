"""Live-ошибка провайдера никогда не подменяется fixture-данными.

Регрессионная защита от «молчаливого fallback»: если источник объявлен live
(`MAIS_MCP_LIVE_SOURCES` или `MAIS_MCP_PROVIDER_BACKEND=live`), любая ошибка
провайдера — типизированный ответ ``error`` без ``items``/``data`` и без
fixture-строк. Fixture допустим только в явном fixture-режиме.
"""

from __future__ import annotations

import json
import os
import unittest
import urllib.error
from unittest.mock import patch

from mais_mcp import protocol
from tests.db_isolation import TemporaryDatabaseTest

CONNECTION_ID = "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071"
# Узнаваемые строки из providers/yandex/fixtures/data.json (direct.campaigns.list).
FIXTURE_MARKER = "Поиск — Москва"
ERROR_99 = {
    "error": {"error_code": 99, "error_string": "provider exploded"}
}


class FakeResponse:
    def __init__(self, payload: dict):
        self._payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class NoSilentFallbackTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self._old = {
            key: os.environ.get(key)
            for key in ("MAIS_MCP_OWNER", "MAIS_MCP_PROVIDER_BACKEND",
                        "MAIS_MCP_LIVE_SOURCES")
        }
        os.environ["MAIS_MCP_OWNER"] = "demo-owner"
        os.environ["MAIS_MCP_PROVIDER_BACKEND"] = "live"
        os.environ["MAIS_MCP_LIVE_SOURCES"] = ""
        from auth.store import STORE

        STORE._knowledge.clear()

    def tearDown(self):
        for key, value in self._old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        from auth.store import STORE

        STORE._knowledge.clear()
        super().tearDown()

    @staticmethod
    def call(name: str, arguments: dict) -> dict:
        response = protocol.dispatch(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        return response["result"]["structuredContent"]

    def execute_direct(self) -> dict:
        self.call("get_action_knowledge", {"action_id": "direct.campaigns.list"})
        return self.call(
            "execute_action",
            {
                "action_id": "direct.campaigns.list",
                "connection_id": CONNECTION_ID,
                "mode": "read",
                "input": {"FieldNames": ["Id", "Name"]},
            },
        )

    def assert_no_fixture(self, payload: dict) -> None:
        dumped = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn(FIXTURE_MARKER, dumped)
        self.assertNotIn("items", payload)
        self.assertNotIn("data", payload)
        self.assertIn("error", payload)

    def test_provider_error_is_not_replaced_by_fixture(self):
        with patch("providers.yandex.live._token", return_value="dummy"), \
                patch("urllib.request.urlopen", return_value=FakeResponse(ERROR_99)):
            payload = self.execute_direct()

        self.assertEqual(payload["error"]["code"], "provider_error")
        self.assertEqual(payload["error"]["details"]["provider_error_code"], 99)
        self.assert_no_fixture(payload)

    def test_network_failure_is_not_replaced_by_fixture(self):
        with patch("providers.yandex.live._token", return_value="dummy"), \
                patch("urllib.request.urlopen",
                      side_effect=urllib.error.URLError("network down")):
            payload = self.execute_direct()

        self.assertEqual(payload["error"]["code"], "provider_unavailable")
        self.assert_no_fixture(payload)

    def test_missing_token_is_not_replaced_by_fixture(self):
        with patch("providers.yandex.live._token",
                   side_effect=Exception("no token")):
            payload = self.execute_direct()

        self.assertIn("error", payload)
        self.assert_no_fixture(payload)


if __name__ == "__main__":
    unittest.main()
