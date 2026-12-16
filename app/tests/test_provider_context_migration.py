"""Direct/Metrica/Wordstat: явный ConnectionContext приоритетнее contextvars.

Каждый backend обязан:
- объявить ``accepts_context``;
- взять token_ref/account_ref из явного контекста, даже если ambient
  contextvars выставлены в другие значения;
- не подменять пустой явный ``token_ref`` ambient-значением;
- без контекста работать по старому пути (contextvars / настроенный ключ).
"""

from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch

from providers.base import ConnectionContext
from providers.yandex.common import ProviderError
from providers.yandex.direct import REPORTS_MAX_ENTRIES, DirectBackend, _REPORTS
from providers.yandex.live import ACTIVE_CLIENT_LOGIN, ACTIVE_TOKEN_REF
from providers.yandex.metrica import MetricaBackend
from providers.yandex.wordstat import WordstatBackend

DUMMY = "dummy-token-not-a-secret"


class FakeResponse:
    def __init__(self, payload: str, *, status: int = 200, headers: dict | None = None):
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


class _AmbientMixin:
    """Выставляет ambient contextvars на время теста и гарантированно сбрасывает."""

    def set_ambient(self, token_ref: str, client_login: str = "") -> None:
        marks = [ACTIVE_TOKEN_REF.set(token_ref)]
        if client_login:
            marks.append(ACTIVE_CLIENT_LOGIN.set(client_login))
        self.addCleanup(lambda: [mark.var.reset(mark) for mark in reversed(marks)])


class DirectContextTest(_AmbientMixin, unittest.TestCase):
    def test_backend_declares_context_support(self):
        self.assertTrue(DirectBackend.accepts_context)

    def test_explicit_context_overrides_contextvars(self):
        self.set_ambient("ambient-token", "ambient-login")
        seen = {}

        def token(token_ref):
            seen["token_ref"] = token_ref
            return DUMMY

        context = ConnectionContext(
            source="direct",
            owner="analytics.mais",
            connection_id="conn-direct",
            account_ref="explicit-login",
            token_ref="explicit-token",
        )
        with patch("providers.yandex.live._token", side_effect=token), patch(
            "urllib.request.urlopen",
            return_value=_json({"result": {"Campaigns": [{"Id": 1}]}}),
        ) as call:
            out = DirectBackend().read(
                "direct.campaigns.list", {"FieldNames": ["Id"]}, context=context
            )

        request = call.call_args.args[0]
        self.assertEqual(seen["token_ref"], "explicit-token")
        self.assertEqual(request.get_header("Authorization"), "Bearer " + DUMMY)
        self.assertEqual(request.get_header("Client-login"), "explicit-login")
        self.assertEqual(out["items"], [{"Id": 1}])

    def test_empty_explicit_token_ref_is_not_replaced_by_ambient(self):
        self.set_ambient("ambient-token")
        seen = {}

        def token(token_ref):
            seen["token_ref"] = token_ref
            return DUMMY

        context = ConnectionContext(source="direct", token_ref="")
        with patch("providers.yandex.live._token", side_effect=token), patch(
            "urllib.request.urlopen", return_value=_json({"result": {"Campaigns": []}})
        ):
            DirectBackend().read("direct.campaigns.list", {}, context=context)

        self.assertEqual(seen["token_ref"], "")

    def test_without_context_legacy_path_reads_contextvars(self):
        self.set_ambient("ambient-token", "ambient-login")
        seen = {}

        def token(token_ref):
            seen["token_ref"] = token_ref
            return DUMMY

        with patch("providers.yandex.live._token", side_effect=token), patch(
            "urllib.request.urlopen", return_value=_json({"result": {"Campaigns": []}})
        ) as call:
            DirectBackend().read("direct.campaigns.list", {})

        request = call.call_args.args[0]
        self.assertEqual(seen["token_ref"], "ambient-token")
        self.assertEqual(request.get_header("Client-login"), "ambient-login")

    def test_reports_transport_uses_explicit_context(self):
        self.set_ambient("ambient-token", "ambient-login")
        seen = {}

        def token(token_ref):
            seen["token_ref"] = token_ref
            return DUMMY

        context = ConnectionContext(
            source="direct", account_ref="explicit-login", token_ref="explicit-token"
        )
        with patch("providers.yandex.live._token", side_effect=token), patch(
            "urllib.request.urlopen",
            return_value=FakeResponse("Date\tImpressions\n2026-12-05\t1\n"),
        ) as call:
            raw = DirectBackend().reports(
                {"FieldNames": ["Date"]}, context=context
            )

        request = call.call_args.args[0]
        self.assertEqual(seen["token_ref"], "explicit-token")
        self.assertEqual(request.get_header("Authorization"), "Bearer " + DUMMY)
        self.assertEqual(request.get_header("Client-login"), "explicit-login")
        self.assertIn("2026-12-05", raw)

    def test_reports_submit_scopes_registry_by_explicit_context(self):
        self.set_ambient("ambient-token")
        seen = {}

        def token(token_ref):
            seen["token_ref"] = token_ref
            return DUMMY

        context = ConnectionContext(source="direct", token_ref="explicit-token")
        with patch("providers.yandex.live._token", side_effect=token), patch(
            "urllib.request.urlopen",
            return_value=_json({}, status=201),
        ):
            out = DirectBackend().reports_submit({"ReportName": "x"}, context=context)
        self.addCleanup(lambda: _REPORTS.pop(out["report_id"], None))

        self.assertEqual(out["status"], "running")
        self.assertEqual(seen["token_ref"], "explicit-token")
        self.assertEqual(_REPORTS[out["report_id"]]["token_ref"], "explicit-token")

        other = ConnectionContext(source="direct", token_ref="other-token")
        with patch(
            "urllib.request.urlopen", side_effect=AssertionError("network call")
        ):
            with self.assertRaises(ProviderError) as caught:
                DirectBackend().reports_get(
                    {"report_id": out["report_id"]}, context=other
                )
        self.assertEqual(caught.exception.code, "not_found")
        self.assertLessEqual(len(_REPORTS), REPORTS_MAX_ENTRIES)


class MetricaContextTest(_AmbientMixin, unittest.TestCase):
    def test_backend_declares_context_support(self):
        self.assertTrue(MetricaBackend.accepts_context)

    def test_explicit_context_overrides_contextvars(self):
        self.set_ambient("ambient-metrica-token")
        seen = {}

        def token(token_ref):
            seen["token_ref"] = token_ref
            return DUMMY

        context = ConnectionContext(
            source="metrica",
            connection_id="conn-metrica",
            account_ref="123456",
            token_ref="explicit-metrica-token",
        )
        with patch("providers.yandex.live._token", side_effect=token), patch(
            "urllib.request.urlopen", return_value=_json({"counters": []})
        ) as call:
            MetricaBackend().read(
                "metrica.counters.list", {}, context=context
            )

        request = call.call_args.args[0]
        self.assertEqual(seen["token_ref"], "explicit-metrica-token")
        self.assertEqual(request.get_header("Authorization"), "OAuth " + DUMMY)

    def test_empty_explicit_token_ref_is_not_replaced_by_ambient(self):
        self.set_ambient("ambient-metrica-token")
        seen = {}

        def token(token_ref):
            seen["token_ref"] = token_ref
            return DUMMY

        context = ConnectionContext(source="metrica", token_ref="")
        with patch("providers.yandex.live._token", side_effect=token), patch(
            "urllib.request.urlopen", return_value=_json({"counters": []})
        ):
            MetricaBackend().read("metrica.counters.list", {}, context=context)

        self.assertEqual(seen["token_ref"], "")

    def test_without_context_legacy_path_reads_contextvars(self):
        self.set_ambient("ambient-metrica-token")
        seen = {}

        def token(token_ref):
            seen["token_ref"] = token_ref
            return DUMMY

        with patch("providers.yandex.live._token", side_effect=token), patch(
            "urllib.request.urlopen", return_value=_json({"counters": []})
        ):
            MetricaBackend().read("metrica.counters.list", {})

        self.assertEqual(seen["token_ref"], "ambient-metrica-token")


class WordstatContextTest(unittest.TestCase):
    def test_backend_declares_context_support(self):
        self.assertTrue(WordstatBackend.accepts_context)

    def test_explicit_context_selects_connection_secret(self):
        seen = {}

        def api_key(token_ref=None):
            seen["token_ref"] = token_ref
            return DUMMY

        context = ConnectionContext(
            source="wordstat",
            connection_id="conn-wordstat",
            token_ref="wordstat-connection-key",
        )
        with patch.dict(os.environ, {"YANDEX_FOLDER_ID": "folder-1"}, clear=False), patch(
            "providers.yandex.wordstat._api_key", side_effect=api_key
        ), patch(
            "urllib.request.urlopen",
            return_value=FakeResponse('{"regions": []}'),
        ) as call:
            WordstatBackend().read(
                "wordstat.regions.tree.get", {}, context=context
            )

        request = call.call_args.args[0]
        self.assertEqual(seen["token_ref"], "wordstat-connection-key")
        self.assertEqual(request.get_header("Authorization"), "Api-Key " + DUMMY)

    def test_empty_explicit_token_ref_keeps_configured_cloud_key(self):
        # Wordstat — безаккаунтный источник: подключение не несёт token_ref,
        # поэтому пустой ref не должен ломать live-вызов и не берёт чужой секрет.
        seen = {}

        def api_key(token_ref=None):
            seen["token_ref"] = token_ref
            return DUMMY

        context = ConnectionContext(source="wordstat", token_ref="")
        with patch.dict(os.environ, {"YANDEX_FOLDER_ID": "folder-1"}, clear=False), patch(
            "providers.yandex.wordstat._api_key", side_effect=api_key
        ), patch("urllib.request.urlopen", return_value=FakeResponse('{"regions": []}')):
            WordstatBackend().read(
                "wordstat.regions.tree.get", {}, context=context
            )

        self.assertIsNone(seen["token_ref"])

    def test_without_context_legacy_path_reads_configured_key(self):
        seen = {}

        def api_key(token_ref=None):
            seen["token_ref"] = token_ref
            return DUMMY

        with patch.dict(os.environ, {"YANDEX_FOLDER_ID": "folder-1"}, clear=False), patch(
            "providers.yandex.wordstat._api_key", side_effect=api_key
        ), patch("urllib.request.urlopen", return_value=FakeResponse('{"regions": []}')):
            WordstatBackend().read("wordstat.regions.tree.get", {})

        self.assertIsNone(seen["token_ref"])


if __name__ == "__main__":
    unittest.main()
