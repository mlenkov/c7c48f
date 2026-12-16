"""ConnectionContext выставляет и сбрасывает контекст провайдера."""

from __future__ import annotations

import unittest

from providers.base import ConnectionContext
from providers.callibri.live import ACTIVE_SITE_ID, ACTIVE_USER_EMAIL
from providers.yandex.live import ACTIVE_CLIENT_LOGIN, ACTIVE_TOKEN_REF


class ConnectionContextTest(unittest.TestCase):
    def test_marks_are_set_and_reset(self):
        token_before = ACTIVE_TOKEN_REF.get()
        ctx = ConnectionContext(source="direct", account_ref="client", token_ref="tok")
        with ctx.apply():
            self.assertEqual(ACTIVE_TOKEN_REF.get(), "tok")
            self.assertEqual(ACTIVE_CLIENT_LOGIN.get(), "client")
        self.assertEqual(ACTIVE_TOKEN_REF.get(), token_before)
        self.assertEqual(ACTIVE_CLIENT_LOGIN.get(), "")

    def test_marks_are_reset_on_error(self):
        ctx = ConnectionContext(source="direct", token_ref="tok")
        with self.assertRaises(RuntimeError):
            with ctx.apply():
                raise RuntimeError("boom")
        self.assertNotEqual(ACTIVE_TOKEN_REF.get(), "tok")

    def test_callibri_context(self):
        ctx = ConnectionContext(source="callibri", connection_id="c1",
                                account_ref="a@b.ru", token_ref="tok", site_id=42)
        with ctx.apply():
            self.assertEqual(ACTIVE_USER_EMAIL.get(), "a@b.ru")
            self.assertEqual(ACTIVE_SITE_ID.get(), 42)

    def test_from_connection(self):
        ctx = ConnectionContext.from_connection(
            "metrica", {"owner": "o", "connection_id": "c", "account_ref": "123",
                        "token_ref": "t", "site_id": "7"})
        self.assertEqual((ctx.source, ctx.owner, ctx.account_ref, ctx.site_id),
                         ("metrica", "o", "123", 7))


if __name__ == "__main__":
    unittest.main()
