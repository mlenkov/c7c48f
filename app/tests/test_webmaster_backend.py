import unittest
from unittest.mock import patch

from integrations.plugins.webmaster.backend import WebmasterBackend


class WebmasterBackendTest(unittest.TestCase):
    def setUp(self):
        self.backend = WebmasterBackend(token="test-token")

    def test_user_get_returns_evidence(self):
        payload = {"user_id": 123, "login": "demo"}
        with patch("integrations.plugins.webmaster.backend.request_json", return_value=payload) as req:
            result = self.backend.read("webmaster.user.get", {})
        req.assert_called_once_with(
            "https://api.webmaster.yandex.net/v4/user",
            token="test-token",
            auth_header="OAuth",
            params=None,
            data=None,
        )
        self.assertEqual(result["user"], payload)
        self.assertEqual(result["evidence"]["url"], "https://api.webmaster.yandex.net/v4/user")
        self.assertIn("retrieved_at", result["evidence"])
        self.assertEqual(result["evidence"]["source"], "live://yandex-webmaster")

    def test_hosts_list_requires_user_id(self):
        with self.assertRaises(Exception) as ctx:
            self.backend.read("webmaster.hosts.list", {})
        self.assertEqual(getattr(ctx.exception, "code", ""), "invalid_input")

    def test_hosts_list_calls_api(self):
        payload = {"hosts": [{"host_id": "https:example.com:443"}]}
        with patch("integrations.plugins.webmaster.backend.request_json", return_value=payload) as req:
            result = self.backend.read("webmaster.hosts.list", {"user_id": 42})
        req.assert_called_once_with(
            "https://api.webmaster.yandex.net/v4/user/42/hosts",
            token="test-token",
            auth_header="OAuth",
            params=None,
            data=None,
        )
        self.assertEqual(result["user_id"], 42)
        self.assertEqual(result["items"], payload["hosts"])
        self.assertEqual(result["evidence"]["url"], "https://api.webmaster.yandex.net/v4/user/42/hosts")

    def test_host_info_requires_host_id(self):
        with self.assertRaises(Exception) as ctx:
            self.backend.read("webmaster.host.info", {"user_id": 42})
        self.assertEqual(getattr(ctx.exception, "code", ""), "invalid_input")

    def test_host_info_encodes_host_id(self):
        payload = {"host_id": "https:example.com:443", "verified": True}
        with patch("integrations.plugins.webmaster.backend.request_json", return_value=payload) as req:
            result = self.backend.read(
                "webmaster.host.info",
                {"user_id": 42, "host_id": "https:example.com:443"},
            )
        req.assert_called_once_with(
            "https://api.webmaster.yandex.net/v4/user/42/hosts/https:example.com:443",
            token="test-token",
            auth_header="OAuth",
            params=None,
            data=None,
        )
        self.assertEqual(result["host"], payload)
        self.assertEqual(result["host_id"], "https:example.com:443")
        self.assertIn("retrieved_at", result["evidence"])

    def test_unknown_action_raises_key_error(self):
        with self.assertRaises(KeyError):
            self.backend.read("webmaster.unknown", {})


if __name__ == "__main__":
    unittest.main()
