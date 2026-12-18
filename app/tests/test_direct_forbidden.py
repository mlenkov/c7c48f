"""Direct API error 58: незавершённая регистрация приложения → provider_forbidden.

Ошибка 58 приходит с HTTP 200 и телом ``error``; контракт обязан вернуть
типизированный ``provider_forbidden`` с ссылкой на заявку, а не generic
``provider_error``. Токены и секреты не попадают ни в message, ни в details.
"""

from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch

from mais_mcp import protocol
from mais_mcp.errors import provider_forbidden
from providers.yandex.common import ProviderError
from providers.yandex.direct import (
    APPLICATION_REQUEST_URL,
    FORBIDDEN_ERROR_CODE,
    raise_on_error,
)
from tests.db_isolation import TemporaryDatabaseTest

DUMMY = "dummy-token-not-a-secret"
CONNECTION_ID = "3f2a1b4c-5d6e-4f80-9a1b-2c3d4e5f6071"
ERROR_58 = {
    "error": {
        "error_code": 58,
        "error_string": "Незавершенная регистрация",
        "error_detail": "Приложение не одобрено",
    }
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


class ProviderForbiddenFactoryTest(unittest.TestCase):
    def test_defaults_are_not_retryable(self):
        err = provider_forbidden("app is not approved")
        self.assertEqual(err.code, "provider_forbidden")
        self.assertFalse(err.details["retryable"])
        self.assertIn("application", err.hint)

    def test_details_and_hint_can_be_overridden(self):
        err = provider_forbidden(
            "app is not approved",
            details={"provider_error_code": 58},
            hint="custom hint",
        )
        self.assertEqual(err.hint, "custom hint")
        self.assertEqual(err.details["provider_error_code"], 58)
        self.assertFalse(err.details["retryable"])


class RaiseOnErrorForbiddenTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_error_58_is_provider_forbidden(self):
        with self.assertRaises(ProviderError) as caught:
            raise_on_error(ERROR_58)

        err = caught.exception
        self.assertEqual(err.code, "provider_forbidden")
        self.assertFalse(err.retryable)
        self.assertEqual(err.details["provider_error_code"], FORBIDDEN_ERROR_CODE)
        self.assertEqual(err.details["provider_error_code"], 58)
        self.assertIn("apiCertificationRequestList", err.details["application_request_url"])
        self.assertEqual(err.details["requestState"], "sent")
        self.assertEqual(err.details["stage"], "provider")
        self.assertIsInstance(err, RuntimeError)

    def test_client_id_is_absent_or_non_empty(self):
        from auth import oauth_apps

        app = oauth_apps.get("direct")
        with self.assertRaises(ProviderError) as caught:
            raise_on_error(ERROR_58)

        details = caught.exception.details
        if "client_id" in details:
            self.assertTrue(details["client_id"])
            self.assertEqual(details["client_id"], app["client_id"])
        else:
            self.assertFalse(app["client_id"])

    def test_string_error_code_58_is_provider_forbidden(self):
        with self.assertRaises(ProviderError) as caught:
            raise_on_error({"error": {"error_code": "58", "error_string": "nope"}})
        self.assertEqual(caught.exception.code, "provider_forbidden")
        self.assertEqual(caught.exception.details["provider_error_code"], 58)

    def test_other_error_codes_remain_provider_error(self):
        with self.assertRaises(ProviderError) as caught:
            raise_on_error({"error": {"error_code": 99, "error_string": "nope"}})
        self.assertEqual(caught.exception.code, "provider_error")
        self.assertEqual(caught.exception.details["provider_error_code"], 99)
        self.assertNotIn("application_request_url", caught.exception.details)

    def test_no_secrets_in_message_or_details(self):
        # Токен в тексте ошибки провайдера не должен просочиться в контракт.
        with self.assertRaises(ProviderError) as caught:
            raise_on_error(
                {"error": {"error_code": 58, "error_string": f"token={DUMMY}"}}
            )
        err = caught.exception
        dumped = json.dumps(
            {"message": err.message, "details": err.details}, ensure_ascii=False
        )
        self.assertNotIn(DUMMY, dumped)


class ForbiddenThroughExecuteActionTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.old_owner = os.environ.get("MAIS_MCP_OWNER")
        self.old_backend = os.environ.get("MAIS_MCP_PROVIDER_BACKEND")
        os.environ["MAIS_MCP_OWNER"] = "demo-owner"
        os.environ["MAIS_MCP_PROVIDER_BACKEND"] = "live"
        from auth.store import STORE

        STORE._knowledge.clear()

    def tearDown(self):
        for key, value in (
            ("MAIS_MCP_OWNER", self.old_owner),
            ("MAIS_MCP_PROVIDER_BACKEND", self.old_backend),
        ):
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

    def test_live_direct_error_58_returns_provider_forbidden_without_data(self):
        self.call("get_action_knowledge", {"action_id": "direct.campaigns.list"})
        with patch("providers.yandex.live._token", return_value=DUMMY), \
                patch("urllib.request.urlopen", return_value=FakeResponse(ERROR_58)):
            payload = self.call(
                "execute_action",
                {
                    "action_id": "direct.campaigns.list",
                    "connection_id": CONNECTION_ID,
                    "mode": "read",
                    "input": {"FieldNames": ["Id"]},
                },
            )

        error = payload["error"]
        self.assertEqual(error["code"], "provider_forbidden")
        self.assertNotEqual(error["code"], "provider_error")
        self.assertFalse(error["details"]["retryable"])
        self.assertEqual(error["details"]["provider_error_code"], 58)
        self.assertIn(
            "apiCertificationRequestList",
            error["details"]["application_request_url"],
        )
        self.assertEqual(error["details"]["requestState"], "sent")
        self.assertEqual(error["details"]["stage"], "provider")
        # Ошибка провайдера не подменяется fixture-данными.
        self.assertNotIn("items", payload)
        self.assertNotIn("data", payload)
        dumped = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn(DUMMY, dumped)
        self.assertEqual(
            payload["evidence"]["source"], "local://mcp/errors"
        )

    def test_other_live_direct_error_remains_provider_error(self):
        self.call("get_action_knowledge", {"action_id": "direct.campaigns.list"})
        payload_body = {
            "error": {"error_code": 99, "error_string": "Неизвестная ошибка"}
        }
        with patch("providers.yandex.live._token", return_value=DUMMY), \
                patch("urllib.request.urlopen", return_value=FakeResponse(payload_body)):
            payload = self.call(
                "execute_action",
                {
                    "action_id": "direct.campaigns.list",
                    "connection_id": CONNECTION_ID,
                    "mode": "read",
                    "input": {"FieldNames": ["Id"]},
                },
            )
        self.assertEqual(payload["error"]["code"], "provider_error")


if __name__ == "__main__":
    unittest.main()
