"""Яндекс Диск live: REST API без сети.

`urllib.request.urlopen` подменяется фейковым ответом. Токен проверяется только
на факт передачи в OAuth-заголовке и на отсутствие в публичном ответе.
Скачивание и загрузка по предподписанной ссылке обязаны идти без Authorization.
"""

from __future__ import annotations

import io
import json
import unittest
import urllib.error
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from providers.base import ConnectionContext
from providers.yandex.common import ProviderError
from providers.yandex.disk import DiskBackend

DUMMY = "dummy-disk-token-not-a-secret"
CONTEXT = ConnectionContext(source="disk", token_ref="disk-token-ref")


class FakeResponse:
    def __init__(
        self,
        payload: bytes | str = "",
        *,
        status: int = 200,
        headers: dict | None = None,
    ):
        self._payload = payload.encode("utf-8") if isinstance(payload, str) else payload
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


def _http_error(
    code: int, *, headers: dict | None = None, body: bytes = b'{"error":"x"}'
) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://cloud-api.yandex.net/v1/disk/resources",
        code,
        "error",
        headers or {},
        io.BytesIO(body),
    )


def _query(request) -> dict:
    return parse_qs(urlparse(request.full_url).query)


def _resource(**overrides) -> dict:
    base = {
        "name": "a.txt",
        "path": "disk:/docs/a.txt",
        "type": "file",
        "size": 5,
        "modified": "2026-12-01T10:00:00+00:00",
        "mime_type": "text/plain",
        "resource_id": "internal-id",
        "created": "2026-11-01T10:00:00+00:00",
        "extra": "drop-me",
    }
    base.update(overrides)
    return base


class BackendTestBase(unittest.TestCase):
    def setUp(self):
        self.backend = DiskBackend()
        patcher = patch("providers.yandex.live._token", return_value=DUMMY)
        self.token = patcher.start()
        self.addCleanup(patcher.stop)

    def call(self, action_id, args=None, context=CONTEXT, responses=None):
        if responses is None:
            raise AssertionError("responses are required")
        with patch("urllib.request.urlopen", side_effect=responses) as urlopen:
            out = self.backend.read(action_id, args or {}, context=context)
        return out, urlopen


class FilesListTest(BackendTestBase):
    def test_list_projects_fields_and_counts_total(self):
        payload = {
            "_embedded": {
                "total": 3,
                "offset": 0,
                "limit": 2,
                "items": [
                    _resource(name="a.txt", path="disk:/docs/a.txt"),
                    _resource(name="b.txt", path="disk:/docs/b.txt", size=10),
                ],
            }
        }
        out, urlopen = self.call(
            "disk.files.list",
            {"path": "/docs", "limit": 2},
            responses=[_json(payload)],
        )

        self.assertEqual(out["total"], 3)
        self.assertEqual(out["next_offset"], 2)
        self.assertEqual(len(out["items"]), 2)
        self.assertEqual(
            set(out["items"][0]),
            {"name", "path", "type", "size", "modified", "mime_type"},
        )
        self.assertNotIn("extra", out["items"][0])
        self.assertNotIn("resource_id", out["items"][0])

        request = urlopen.call_args.args[0]
        parsed = urlparse(request.full_url)
        self.assertEqual(parsed.path, "/v1/disk/resources")
        query = _query(request)
        self.assertEqual(query["path"], ["/docs"])
        self.assertEqual(query["limit"], ["2"])
        self.assertEqual(query["offset"], ["0"])
        self.assertEqual(request.get_header("Authorization"), "OAuth " + DUMMY)
        self.assertEqual(request.get_method(), "GET")
        self.token.assert_called_once_with("disk-token-ref")
        self.assertNotIn(DUMMY, json.dumps(out, ensure_ascii=False))
        self.assertEqual(out["evidence"]["source"], "live://yandex-disk")
        self.assertEqual(out["evidence"]["locator"], "disk:disk.files.list")
        self.assertEqual(out["evidence"]["authority"], "observed-response")

    def test_last_page_has_no_next_offset(self):
        payload = {
            "_embedded": {
                "total": 2,
                "offset": 2,
                "limit": 2,
                "items": [_resource(name="b.txt")],
            }
        }
        out, _ = self.call(
            "disk.files.list", {"offset": 2, "limit": 2}, responses=[_json(payload)]
        )
        self.assertEqual(out["total"], 2)
        self.assertIsNone(out["next_offset"])

    def test_limit_is_validated(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("network call")):
            with self.assertRaises(ProviderError) as caught:
                self.backend.read(
                    "disk.files.list", {"limit": 1001}, context=CONTEXT
                )
        self.assertEqual(caught.exception.code, "invalid_input")
        self.assertEqual(caught.exception.request_state, "not_sent")
        self.assertEqual(caught.exception.stage, "validation")


class FilesMetadataTest(BackendTestBase):
    def test_metadata_returns_same_fields(self):
        out, urlopen = self.call(
            "disk.files.metadata",
            {"path": "/docs/a.txt"},
            responses=[_json(_resource())],
        )
        self.assertEqual(out["name"], "a.txt")
        self.assertEqual(out["path"], "disk:/docs/a.txt")
        self.assertEqual(out["mime_type"], "text/plain")
        self.assertNotIn("extra", out)
        request = urlopen.call_args.args[0]
        self.assertEqual(urlparse(request.full_url).path, "/v1/disk/resources")
        self.assertEqual(_query(request)["path"], ["/docs/a.txt"])
        self.assertEqual(request.get_header("Authorization"), "OAuth " + DUMMY)
        self.assertEqual(out["evidence"]["locator"], "disk:disk.files.metadata")

    def test_path_is_required(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("network call")):
            with self.assertRaises(ProviderError) as caught:
                self.backend.read("disk.files.metadata", {}, context=CONTEXT)
        self.assertEqual(caught.exception.code, "invalid_input")
        self.assertEqual(caught.exception.details["field"], "path")


class ReadTextTest(BackendTestBase):
    def test_success_downloads_without_authorization(self):
        out, urlopen = self.call(
            "disk.files.read_text",
            {"path": "/docs/a.txt"},
            responses=[
                _json(_resource()),
                _json({"href": "https://downloader.disk.example/file?sign=1"}),
                FakeResponse("привет"),
            ],
        )
        self.assertEqual(out["text"], "привет")
        self.assertFalse(out["truncated"])
        self.assertEqual(out["content_trust"], "untrusted")
        self.assertEqual(len(urlopen.call_args_list), 3)

        download = urlopen.call_args_list[2].args[0]
        self.assertEqual(
            download.full_url, "https://downloader.disk.example/file?sign=1"
        )
        self.assertIsNone(download.get_header("Authorization"))

    def test_binary_mime_is_invalid_input(self):
        with patch(
            "urllib.request.urlopen",
            return_value=_json(_resource(mime_type="image/png")),
        ) as urlopen:
            with self.assertRaises(ProviderError) as caught:
                self.backend.read(
                    "disk.files.read_text", {"path": "/a.png"}, context=CONTEXT
                )
        self.assertEqual(caught.exception.code, "invalid_input")
        self.assertEqual(urlopen.call_count, 1)
        self.assertIn("image/png", caught.exception.message)

    def test_textual_mime_variants_are_accepted(self):
        for mime in ("text/markdown", "application/json", "application/xml", "application/x-yaml"):
            with self.subTest(mime=mime):
                out, _ = self.call(
                    "disk.files.read_text",
                    {"path": "/a.txt"},
                    responses=[
                        _json(_resource(mime_type=mime)),
                        _json({"href": "https://downloader.disk.example/f"}),
                        FakeResponse("ok"),
                    ],
                )
                self.assertEqual(out["text"], "ok")

    def test_max_bytes_truncates(self):
        out, _ = self.call(
            "disk.files.read_text",
            {"path": "/docs/a.txt", "max_bytes": 3},
            responses=[
                _json(_resource()),
                _json({"href": "https://downloader.disk.example/f"}),
                FakeResponse(b"abcdef"),
            ],
        )
        self.assertEqual(out["text"], "abc")
        self.assertTrue(out["truncated"])
        self.assertTrue(
            any("3 байт" in note for note in out["evidence"]["limitations"])
        )

    def test_non_utf8_is_invalid_input(self):
        with self.assertRaises(ProviderError) as caught:
            self.call(
                "disk.files.read_text",
                {"path": "/docs/a.txt"},
                responses=[
                    _json(_resource()),
                    _json({"href": "https://downloader.disk.example/f"}),
                    FakeResponse(b"\xff\xfe\xfa"),
                ],
            )
        self.assertEqual(caught.exception.code, "invalid_input")
        self.assertEqual(caught.exception.request_state, "not_sent")

    def test_truncated_multibyte_character_is_not_a_decode_error(self):
        raw = "привет".encode("utf-8")
        out, _ = self.call(
            "disk.files.read_text",
            {"path": "/docs/a.txt", "max_bytes": len("привет".encode("utf-8")) - 1},
            responses=[
                _json(_resource()),
                _json({"href": "https://downloader.disk.example/f"}),
                FakeResponse(raw),
            ],
        )
        self.assertTrue(out["truncated"])
        self.assertEqual(out["text"], "приве")


class LinkActionsTest(BackendTestBase):
    def test_download_url(self):
        out, urlopen = self.call(
            "disk.files.download_url",
            {"path": "/docs/a.txt"},
            responses=[
                _json({"href": "https://downloader.disk.example/file?sign=1"})
            ],
        )
        self.assertEqual(
            out["href"], "https://downloader.disk.example/file?sign=1"
        )
        self.assertTrue(
            any("краткоживущая" in note for note in out["evidence"]["limitations"])
        )
        request = urlopen.call_args.args[0]
        self.assertEqual(urlparse(request.full_url).path, "/v1/disk/resources/download")
        self.assertEqual(_query(request)["path"], ["/docs/a.txt"])

    def test_upload_url(self):
        out, urlopen = self.call(
            "disk.files.upload_url",
            {"path": "/docs/a.txt", "overwrite": True},
            responses=[
                _json(
                    {
                        "href": "https://uploader.disk.example/put?sign=1",
                        "method": "PUT",
                    }
                )
            ],
        )
        self.assertEqual(out["href"], "https://uploader.disk.example/put?sign=1")
        self.assertEqual(out["method"], "PUT")
        request = urlopen.call_args.args[0]
        self.assertEqual(urlparse(request.full_url).path, "/v1/disk/resources/upload")
        query = _query(request)
        self.assertEqual(query["path"], ["/docs/a.txt"])
        self.assertEqual(query["overwrite"], ["true"])


class MkdirTest(BackendTestBase):
    def test_mkdir_created(self):
        out, urlopen = self.call(
            "disk.files.mkdir",
            {"path": "/new"},
            responses=[FakeResponse("", status=201)],
        )
        self.assertEqual(out["created"], True)
        self.assertEqual(out["path"], "/new")
        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_method(), "PUT")
        self.assertEqual(urlparse(request.full_url).path, "/v1/disk/resources")
        self.assertEqual(_query(request)["path"], ["/new"])
        self.assertEqual(request.get_header("Authorization"), "OAuth " + DUMMY)

    def test_mkdir_conflict(self):
        with self.assertRaises(ProviderError) as caught:
            self.call(
                "disk.files.mkdir",
                {"path": "/new"},
                responses=[_http_error(409)],
            )
        self.assertEqual(caught.exception.code, "conflict")
        self.assertEqual(caught.exception.status, 409)


class UploadTextTest(BackendTestBase):
    def test_upload_text_puts_to_href_without_authorization(self):
        out, urlopen = self.call(
            "disk.files.upload_text",
            {"path": "/docs/a.txt", "text": "hello"},
            responses=[
                _json({"href": "https://uploader.disk.example/put?sign=1"}),
                FakeResponse("", status=201),
            ],
        )
        self.assertEqual(out["bytes"], 5)
        self.assertEqual(out["status"], "uploaded")
        upload = urlopen.call_args_list[1].args[0]
        self.assertEqual(upload.get_method(), "PUT")
        self.assertEqual(upload.data, b"hello")
        self.assertIsNone(upload.get_header("Authorization"))

    def test_upload_text_limit(self):
        text = "a" * (1024 * 1024 + 1)
        with patch("urllib.request.urlopen", side_effect=AssertionError("network call")):
            with self.assertRaises(ProviderError) as caught:
                self.backend.read(
                    "disk.files.upload_text",
                    {"path": "/a.txt", "text": text},
                    context=CONTEXT,
                )
        self.assertEqual(caught.exception.code, "invalid_input")
        self.assertEqual(caught.exception.details["field"], "text")


class ErrorMappingTest(BackendTestBase):
    def test_http_statuses_map_to_contract_codes(self):
        cases = {
            401: "reauth_required",
            403: "forbidden",
            404: "not_found",
            429: "quota_exceeded",
            500: "provider_error",
            503: "provider_error",
        }
        for status, code in cases.items():
            with self.subTest(status=status):
                with self.assertRaises(ProviderError) as caught:
                    self.call(
                        "disk.files.metadata",
                        {"path": "/docs/a.txt"},
                        responses=[_http_error(status)],
                    )
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(caught.exception.status, status)
                self.assertEqual(caught.exception.request_state, "sent")

    def test_429_keeps_retry_after(self):
        with self.assertRaises(ProviderError) as caught:
            self.call(
                "disk.files.metadata",
                {"path": "/docs/a.txt"},
                responses=[_http_error(429, headers={"Retry-After": "9"})],
            )
        self.assertEqual(caught.exception.code, "quota_exceeded")
        self.assertTrue(caught.exception.retryable)
        self.assertEqual(caught.exception.details["retry_after"], 9)

    def test_5xx_is_retryable(self):
        with self.assertRaises(ProviderError) as caught:
            self.call(
                "disk.files.metadata",
                {"path": "/docs/a.txt"},
                responses=[_http_error(500)],
            )
        self.assertTrue(caught.exception.retryable)


class DispatchTest(BackendTestBase):
    def test_unknown_action_raises_key_error(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("network call")):
            with self.assertRaises(KeyError):
                self.backend.read("disk.unknown.action", {}, context=CONTEXT)

    def test_read_does_not_leak_token_in_error(self):
        with self.assertRaises(ProviderError) as caught:
            self.call(
                "disk.files.metadata",
                {"path": "/docs/a.txt"},
                responses=[_http_error(403)],
            )
        self.assertNotIn(DUMMY, str(caught.exception))


class ContextPriorityTest(unittest.TestCase):
    def test_explicit_context_wins_over_contextvars(self):
        from providers.yandex.live import ACTIVE_TOKEN_REF

        mark = ACTIVE_TOKEN_REF.set("ambient-token-ref")
        try:
            with patch(
                "providers.yandex.live._token", return_value=DUMMY
            ) as token, patch(
                "urllib.request.urlopen", return_value=_json(_resource())
            ) as urlopen:
                DiskBackend().read(
                    "disk.files.metadata",
                    {"path": "/docs/a.txt"},
                    context=ConnectionContext(source="disk", token_ref="explicit-ref"),
                )
            token.assert_called_once_with("explicit-ref")
            request = urlopen.call_args.args[0]
            self.assertEqual(request.get_header("Authorization"), "OAuth " + DUMMY)
        finally:
            ACTIVE_TOKEN_REF.reset(mark)

    def test_contextvars_used_without_context(self):
        from providers.yandex.live import ACTIVE_TOKEN_REF

        mark = ACTIVE_TOKEN_REF.set("ambient-token-ref")
        try:
            with patch(
                "providers.yandex.live._token", return_value=DUMMY
            ) as token, patch(
                "urllib.request.urlopen", return_value=_json(_resource())
            ):
                DiskBackend().read("disk.files.metadata", {"path": "/docs/a.txt"})
            token.assert_called_once_with("ambient-token-ref")
        finally:
            ACTIVE_TOKEN_REF.reset(mark)


if __name__ == "__main__":
    unittest.main()
