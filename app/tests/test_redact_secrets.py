"""T-1.5/A13: redact credential params in URLs/errors."""

from __future__ import annotations

import unittest

from providers.yandex.common import redact


class RedactSecretsTest(unittest.TestCase):
    def test_fake_key_in_url_query_does_not_survive(self):
        """Negative on parent: key=... not redacted."""
        secret = "FAKE_KEY_abc123_DO_NOT_LEAK"
        text = f"provider error: GET https://api.example.test/v1?key={secret}&lang=ru failed"
        out = redact(text)
        self.assertNotIn(secret, out)
        self.assertIn("key=***", out)
        self.assertIn("lang=ru", out)

    def test_user_param_in_url_query_does_not_survive(self):
        secret = "alice_secret_login"
        text = f"https://api.example.test/v1?user={secret}&page=1"
        out = redact(text)
        self.assertNotIn(secret, out)
        self.assertIn("user=***", out)

    def test_token_param_in_url_query_does_not_survive(self):
        secret = "tok_super_secret"
        text = f"https://api.example.test/v1?token={secret}&id=1"
        out = redact(text)
        self.assertNotIn(secret, out)
        self.assertIn("token=***", out)

    def test_existing_authorization_redaction_still_works(self):
        out = redact("Authorization: Bearer very-secret-token")
        self.assertNotIn("very-secret-token", out)


if __name__ == "__main__":
    unittest.main()
