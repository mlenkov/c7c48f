"""MAX messenger live: REST API без сети.

`urllib.request.urlopen` подменяется фейковым ответом. Токен проверяется только
на факт передачи в заголовке `Authorization` без префикса Bearer/OAuth и на
отсутствие в публичном ответе. Сетевой тест не делается: сертификат домена MAX
выпущен Минцифры и может отсутствовать в доверенных на нашем Linux.
"""

from __future__ import annotations

import io
import json
import unittest
import urllib.error
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from providers.base import ConnectionContext
from providers.max.live import MaxBackend
from providers.yandex.common import ProviderError

DUMMY = "dummy-max-token-not-a-secret"
CONTEXT = ConnectionContext(source="max", token_ref="max-token-ref")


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
    code: int,
    *,
    headers: dict | None = None,
    body: bytes = b'{"code":"error","message":"x"}',
) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://platform-api2.max.ru/me", code, "error", headers or {}, io.BytesIO(body)
    )


def _query(request) -> dict:
    return parse_qs(urlparse(request.full_url).query)


def _member(**overrides) -> dict:
    base = {
        "user_id": 10,
        "first_name": "Иван",
        "last_name": "Петров",
        "name": "Иван Петров",
        "username": "ivan",
        "is_bot": False,
        "last_activity_time": 1765000000000,
        "avatar_url": "https://example.invalid/avatar.png",
        "extra": "drop-me",
    }
    base.update(overrides)
    return base


def _message(**overrides) -> dict:
    base = {
        "sender": {
            "user_id": 10,
            "first_name": "Иван",
            "name": "Иван Петров",
            "username": "ivan",
            "is_bot": False,
            "avatar_url": "https://example.invalid/avatar.png",
        },
        "recipient": {"chat_id": 42, "chat_type": "chat"},
        "timestamp": 1765000000000,
        "body": {
            "mid": "mid.0000000000001",
            "seq": 1,
            "text": "привет",
            "attachments": [{"type": "image"}],
        },
        "stat": {"views": 1},
    }
    base.update(overrides)
    return base


class BackendTestBase(unittest.TestCase):
    def setUp(self):
        self.backend = MaxBackend()
        patcher = patch("providers.yandex.live._token", return_value=DUMMY)
        self.token = patcher.start()
        self.addCleanup(patcher.stop)

    def call(self, action_id, args=None, context=CONTEXT, responses=None):
        if responses is None:
            raise AssertionError("responses are required")
        with patch("urllib.request.urlopen", side_effect=responses) as urlopen:
            out = self.backend.read(action_id, args or {}, context=context)
        return out, urlopen


class MeTest(BackendTestBase):
    def test_me_projects_bot_fields_and_uses_raw_authorization(self):
        out, urlopen = self.call(
            "max.me.get",
            {},
            responses=[
                _json(
                    {
                        "user_id": 777,
                        "first_name": "Бот",
                        "name": "Мой бот",
                        "username": "my_bot",
                        "is_bot": True,
                        "avatar_url": "https://example.invalid/bot.png",
                        "extra": "drop-me",
                    }
                )
            ],
        )

        self.assertEqual(
            out,
            {
                "user_id": 777,
                "first_name": "Бот",
                "name": "Мой бот",
                "username": "my_bot",
                "is_bot": True,
                "evidence": out["evidence"],
            },
        )
        request = urlopen.call_args.args[0]
        self.assertEqual(urlparse(request.full_url).path, "/me")
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.get_header("Authorization"), DUMMY)
        self.assertNotIn("Bearer", request.get_header("Authorization"))
        self.assertEqual(_query(request), {})
        self.token.assert_called_once_with("max-token-ref")
        self.assertNotIn(DUMMY, json.dumps(out, ensure_ascii=False))
        self.assertEqual(out["evidence"]["source"], "live://max-messenger")
        self.assertEqual(out["evidence"]["locator"], "max:max.me.get")
        self.assertEqual(out["evidence"]["authority"], "observed-response")


class ChatsTest(BackendTestBase):
    def test_chats_get_projects_fields(self):
        payload = {
            "chat_id": 42,
            "type": "chat",
            "status": "active",
            "title": "Команда",
            "description": "Рабочий чат",
            "owner_id": 10,
            "participants_count": 3,
            "icon": {"url": "https://example.invalid/icon.png"},
            "extra": "drop-me",
        }
        out, urlopen = self.call(
            "max.chats.get", {"chat_id": 42}, responses=[_json(payload)]
        )
        self.assertEqual(out["chat_id"], 42)
        self.assertEqual(out["title"], "Команда")
        self.assertNotIn("extra", out)
        self.assertNotIn("icon", out)
        request = urlopen.call_args.args[0]
        self.assertEqual(urlparse(request.full_url).path, "/chats/42")
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.get_header("Authorization"), DUMMY)
        self.assertEqual(out["evidence"]["locator"], "max:max.chats.get")

    def test_chat_id_defaults_to_connection_identity(self):
        context = ConnectionContext(
            source="max", token_ref="max-token-ref", account_ref="99"
        )
        out, urlopen = self.call(
            "max.chats.get",
            {},
            context=context,
            responses=[_json({"chat_id": 99, "title": "Из подключения"})],
        )
        self.assertEqual(out["chat_id"], 99)
        self.assertEqual(urlparse(urlopen.call_args.args[0].full_url).path, "/chats/99")

    def test_members_passes_paging_and_projects_fields(self):
        payload = {"members": [_member()], "marker": 7}
        out, urlopen = self.call(
            "max.chats.members",
            {"chat_id": 42, "limit": 2, "marker": 5},
            responses=[_json(payload)],
        )
        self.assertEqual(len(out["members"]), 1)
        self.assertEqual(
            set(out["members"][0]),
            {
                "user_id",
                "first_name",
                "last_name",
                "name",
                "username",
                "is_bot",
                "last_activity_time",
            },
        )
        self.assertNotIn("extra", out["members"][0])
        self.assertNotIn("avatar_url", out["members"][0])
        self.assertEqual(out["marker"], 7)
        request = urlopen.call_args.args[0]
        self.assertEqual(urlparse(request.full_url).path, "/chats/42/members")
        query = _query(request)
        self.assertEqual(query["count"], ["2"])
        self.assertEqual(query["marker"], ["5"])
        self.assertEqual(out["evidence"]["locator"], "max:max.chats.members")


class MessagesListTest(BackendTestBase):
    def test_list_passes_filters_and_marks_text_untrusted(self):
        payload = {"messages": [_message()], "marker": 3}
        out, urlopen = self.call(
            "max.messages.list",
            {"chat_id": 42, "limit": 50, "from": 1000, "to": 2000},
            responses=[_json(payload)],
        )
        self.assertEqual(len(out["messages"]), 1)
        item = out["messages"][0]
        self.assertEqual(item["message_id"], "mid.0000000000001")
        self.assertEqual(item["text"], "привет")
        self.assertEqual(item["seq"], 1)
        self.assertEqual(item["timestamp"], 1765000000000)
        self.assertEqual(
            set(item["sender"]),
            {"user_id", "first_name", "name", "username", "is_bot"},
        )
        self.assertNotIn("attachments", item)
        self.assertNotIn("stat", item)
        self.assertEqual(out["content_trust"], "untrusted")
        self.assertTrue(
            any("untrusted" in note for note in out["evidence"]["limitations"])
        )
        request = urlopen.call_args.args[0]
        self.assertEqual(urlparse(request.full_url).path, "/messages")
        query = _query(request)
        self.assertEqual(query["chat_id"], ["42"])
        self.assertEqual(query["count"], ["50"])
        self.assertEqual(query["from"], ["1000"])
        self.assertEqual(query["to"], ["2000"])
        self.assertEqual(out["marker"], 3)

    def test_limit_above_100_is_invalid_input(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("network call")):
            with self.assertRaises(ProviderError) as caught:
                self.backend.read(
                    "max.messages.list", {"chat_id": 42, "limit": 101}, context=CONTEXT
                )
        self.assertEqual(caught.exception.code, "invalid_input")
        self.assertEqual(caught.exception.details["field"], "limit")
        self.assertEqual(caught.exception.request_state, "not_sent")


class WriteActionsTest(BackendTestBase):
    def test_send_posts_json_and_card_is_write(self):
        out, urlopen = self.call(
            "max.messages.send",
            {"chat_id": 42, "text": "привет"},
            responses=[
                _json({"message": {"body": {"mid": "mid.0000000000002", "text": "привет"}}})
            ],
        )
        self.assertTrue(out["sent"])
        self.assertEqual(out["message_id"], "mid.0000000000002")
        self.assertEqual(out["chat_id"], 42)
        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(urlparse(request.full_url).path, "/messages")
        self.assertEqual(_query(request)["chat_id"], ["42"])
        self.assertEqual(json.loads(request.data.decode("utf-8")), {"text": "привет"})
        self.assertEqual(request.get_header("Authorization"), DUMMY)
        self.assertEqual(request.get_header("Content-type"), "application/json")

        from catalog import loader

        card = loader.load_actions()["max.messages.send"]
        self.assertEqual(card["source"], "max")
        self.assertIn("prepare", card["modes"])
        self.assertIn("execute", card["modes"])
        self.assertTrue(card["confirmation"]["required"])
        self.assertEqual(card["provider"]["method"], "messages_send")
        self.assertFalse(card["input_schema"]["additionalProperties"])

    def test_text_over_4000_is_invalid_input(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("network call")):
            with self.assertRaises(ProviderError) as caught:
                self.backend.read(
                    "max.messages.send",
                    {"chat_id": 42, "text": "a" * 4001},
                    context=CONTEXT,
                )
        self.assertEqual(caught.exception.code, "invalid_input")
        self.assertEqual(caught.exception.details["field"], "text")

    def test_edit_puts_text_by_message_id(self):
        out, urlopen = self.call(
            "max.messages.edit",
            {"message_id": "mid.0000000000001", "text": "новый"},
            responses=[_json({"success": True})],
        )
        self.assertTrue(out["edited"])
        self.assertTrue(out["success"])
        self.assertEqual(out["message_id"], "mid.0000000000001")
        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_method(), "PUT")
        self.assertEqual(urlparse(request.full_url).path, "/messages")
        self.assertEqual(_query(request)["message_id"], ["mid.0000000000001"])
        self.assertEqual(json.loads(request.data.decode("utf-8")), {"text": "новый"})

    def test_delete_uses_delete_method(self):
        out, urlopen = self.call(
            "max.messages.delete",
            {"message_id": "mid.0000000000001"},
            responses=[_json({"success": True})],
        )
        self.assertTrue(out["deleted"])
        self.assertTrue(out["success"])
        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_method(), "DELETE")
        self.assertEqual(urlparse(request.full_url).path, "/messages")
        self.assertEqual(_query(request)["message_id"], ["mid.0000000000001"])
        self.assertIsNone(request.data)

    def test_delete_accepts_empty_204(self):
        out, _ = self.call(
            "max.messages.delete",
            {"message_id": "mid.0000000000001"},
            responses=[FakeResponse("", status=204)],
        )
        self.assertTrue(out["deleted"])
        self.assertTrue(out["success"])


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
                    self.call("max.me.get", {}, responses=[_http_error(status)])
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(caught.exception.status, status)
                self.assertEqual(caught.exception.request_state, "sent")

    def test_429_keeps_retry_after(self):
        with self.assertRaises(ProviderError) as caught:
            self.call(
                "max.me.get",
                {},
                responses=[_http_error(429, headers={"Retry-After": "9"})],
            )
        self.assertEqual(caught.exception.code, "quota_exceeded")
        self.assertTrue(caught.exception.retryable)
        self.assertEqual(caught.exception.details["retry_after"], 9)

    def test_5xx_is_retryable(self):
        with self.assertRaises(ProviderError) as caught:
            self.call("max.me.get", {}, responses=[_http_error(502, body=b"")])
        self.assertEqual(caught.exception.code, "provider_error")
        self.assertTrue(caught.exception.retryable)

    def test_success_false_is_provider_error_without_provider_message(self):
        payload = {
            "success": False,
            "code": "message.not_found",
            "message": "SECRET-USER-TEXT-должен-остаться-в-провайдере",
        }
        with self.assertRaises(ProviderError) as caught:
            self.call(
                "max.messages.edit",
                {"message_id": "mid.1", "text": "x"},
                responses=[_json(payload)],
            )
        self.assertEqual(caught.exception.code, "provider_error")
        self.assertFalse(caught.exception.retryable)
        self.assertNotIn("SECRET-USER-TEXT", caught.exception.message)
        self.assertEqual(
            caught.exception.details["provider_code"], "message.not_found"
        )


class DispatchAndContextTest(BackendTestBase):
    def test_unknown_action_raises_key_error(self):
        with self.assertRaises(KeyError):
            self.backend.read("max.unknown.action", {}, context=CONTEXT)

    def test_explicit_context_wins_over_contextvars(self):
        from providers.yandex.live import ACTIVE_TOKEN_REF

        token = ACTIVE_TOKEN_REF.set("ambient-ref")
        try:
            out, _ = self.call(
                "max.me.get", {}, context=CONTEXT, responses=[_json({"user_id": 1})]
            )
        finally:
            ACTIVE_TOKEN_REF.reset(token)
        self.assertEqual(out["user_id"], 1)
        self.token.assert_called_once_with("max-token-ref")

    def test_ambient_context_is_used_without_explicit_context(self):
        from providers.yandex.live import ACTIVE_TOKEN_REF

        token = ACTIVE_TOKEN_REF.set("ambient-ref")
        try:
            with patch(
                "urllib.request.urlopen", return_value=_json({"user_id": 1})
            ) as urlopen:
                self.backend.read("max.me.get", {})
        finally:
            ACTIVE_TOKEN_REF.reset(token)
        self.token.assert_called_once_with("ambient-ref")
        self.assertEqual(urlopen.call_args.args[0].get_header("Authorization"), DUMMY)


class FixtureModeTest(unittest.TestCase):
    def test_fixture_mode_returns_typed_error_not_fake_data(self):
        from catalog import loader
        from mais_mcp.errors import ToolError
        from mais_mcp.handlers import call_provider

        card = loader.load_actions()["max.me.get"]
        with patch.dict("os.environ", {"MAIS_MCP_PROVIDER_BACKEND": "fixture"}):
            with self.assertRaises(ToolError) as caught:
                call_provider(card, {}, None)
        self.assertEqual(caught.exception.code, "provider_unavailable")
        self.assertIn("not registered", caught.exception.message)


if __name__ == "__main__":
    unittest.main()
