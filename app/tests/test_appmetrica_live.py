"""AppMetrica live: реестр и read-only endpoints без сети.

`urllib.request.urlopen` подменяется фейковым ответом. Токен проверяется только
на факт передачи в OAuth-заголовке и на отсутствие в публичном ответе.
"""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch
from urllib.parse import urlparse

from providers.appmetrica.live import AppMetricaBackend
from providers.registry import backend_for, method_for
from providers.yandex.common import ProviderError

DUMMY = "dummy-appmetrica-token-not-a-secret"


class FakeResponse:
    def __init__(self, payload: str = "", *, status: int = 200, headers: dict | None = None):
        self._payload = payload.encode("utf-8")
        self.status = status
        self.headers = headers or {}

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _json(payload: dict, **kwargs) -> FakeResponse:
    return FakeResponse(json.dumps(payload), **kwargs)


class RegistryTest(unittest.TestCase):
    def test_action_method_contains_appmetrica_reads(self):
        for action_id in (
            "appmetrica.apps.list",
            "appmetrica.app.get",
            "appmetrica.counters.list",
        ):
            with self.subTest(action_id=action_id):
                self.assertEqual(method_for(action_id), "read")

    def test_backend_for_appmetrica_is_typed(self):
        self.assertIsInstance(backend_for("appmetrica"), AppMetricaBackend)


class AppsListTest(unittest.TestCase):
    def test_apps_list_uses_management_endpoint_and_oauth(self):
        with patch(
            "urllib.request.urlopen",
            return_value=_json({"applications": [{"id": 1, "name": "Demo"}]}),
        ) as call:
            out = AppMetricaBackend(token=DUMMY).apps_list({})

        request = call.call_args.args[0]
        parsed = urlparse(request.full_url)
        self.assertEqual(parsed.scheme, "https")
        self.assertEqual(parsed.netloc, "api.appmetrica.yandex.ru")
        self.assertEqual(parsed.path, "/management/v1/applications")
        self.assertEqual(request.get_header("Authorization"), "OAuth " + DUMMY)
        self.assertEqual(out["items"], [{"id": 1, "name": "Demo"}])
        self.assertEqual(out["evidence"]["source"], "live://appmetrica-api")
        self.assertEqual(out["evidence"]["locator"], "appmetrica.apps")
        self.assertNotIn(DUMMY, json.dumps(out, ensure_ascii=False))

    def test_zero_apps_is_explicit(self):
        with patch("urllib.request.urlopen", return_value=_json({"applications": []})):
            out = AppMetricaBackend(token=DUMMY).apps_list({})
        self.assertEqual(out["items"], [])
        self.assertTrue(any("0 приложений" in x for x in out["evidence"]["limitations"]))

    def test_counters_list_aliases_applications_endpoint(self):
        with patch(
            "urllib.request.urlopen",
            return_value=_json({"applications": [{"id": 2, "name": "App"}]}),
        ) as call:
            out = AppMetricaBackend(token=DUMMY).counters_list({})

        request = call.call_args.args[0]
        self.assertEqual(urlparse(request.full_url).path, "/management/v1/applications")
        self.assertEqual(out["items"], [{"id": 2, "name": "App"}])
        self.assertEqual(out["evidence"]["locator"], "appmetrica.counters")
        self.assertTrue(
            any("/management/v1/applications" in x for x in out["evidence"]["limitations"])
        )


class AppGetTest(unittest.TestCase):
    def test_app_get_requires_application_id(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("network call")):
            with self.assertRaises(ProviderError) as caught:
                AppMetricaBackend(token=DUMMY).app_get({})
        self.assertEqual(caught.exception.code, "invalid_input")
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(caught.exception.request_state, "not_sent")
        self.assertEqual(caught.exception.stage, "validation")

    def test_app_get_uses_application_endpoint(self):
        with patch(
            "urllib.request.urlopen",
            return_value=_json({"application": {"id": 42, "name": "My App"}}),
        ) as call:
            out = AppMetricaBackend(token=DUMMY).app_get({"application_id": 42})

        request = call.call_args.args[0]
        self.assertEqual(urlparse(request.full_url).path, "/management/v1/application/42")
        self.assertEqual(out["application"], {"id": 42, "name": "My App"})
        self.assertEqual(out["evidence"]["locator"], "appmetrica.application.42")
        self.assertNotIn(DUMMY, json.dumps(out, ensure_ascii=False))

    def test_read_unknown_action_raises_key_error(self):
        with self.assertRaises(KeyError):
            AppMetricaBackend(token=DUMMY).read("appmetrica.unknown", {})


if __name__ == "__main__":
    unittest.main()
