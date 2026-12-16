"""Токен провайдера не расшифровывается на каждом вызове."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from auth.secrets import generate_key
from providers.yandex import live


class TokenCacheTest(unittest.TestCase):
    def setUp(self):
        live.clear_token_cache()
        self.key = generate_key()

    def tearDown(self):
        live.clear_token_cache()

    def test_second_read_is_cached(self):
        with patch.object(live, "_key", return_value=self.key), \
             patch.object(live.SecretStore, "get", return_value="tok") as get:
            self.assertEqual(live._token("cache-test"), "tok")
            self.assertEqual(live._token("cache-test"), "tok")
        self.assertEqual(get.call_count, 1)

    def test_changed_file_is_reread(self):
        with patch.object(live, "_key", return_value=self.key), \
             patch.object(live.SecretStore, "get", return_value="tok") as get, \
             patch.object(live.time, "monotonic", side_effect=[0, 1, 2]), \
             patch.object(live.time, "time", return_value=1), \
             patch("providers.yandex.live._TOKEN_TTL_SECONDS", 60), \
             patch.object(live.Path, "stat") as stat:
            stat.return_value.st_mtime = 100.0
            live._token("cache-test")
            stat.return_value.st_mtime = 200.0
            live._token("cache-test")
        self.assertEqual(get.call_count, 2)


if __name__ == "__main__":
    unittest.main()
