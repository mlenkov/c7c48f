"""Task 6: карточка пользователя для администратора."""

from __future__ import annotations

import os
import re
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jinja2 import StrictUndefined

from auth import users as user_store
from auth.secrets import generate_key
from storage import cabinet as store
from storage import db
from tests.db_isolation import TemporaryDatabaseTest
from webapp import create_app

_ISOLATED_ENV = (
    "MAIS_MCP_TOKEN_ENCRYPTION_KEY",
    "MAIS_MCP_ADMIN_OWNERS",
    "MAIS_MCP_OWNER",
)


class AdminUsersTest(TemporaryDatabaseTest, unittest.TestCase):
    ADMIN = "users.admin"
    PLAIN = "plain.user"

    def setUp(self):
        super().setUp()
        self._old_env = {key: os.environ.get(key) for key in _ISOLATED_ENV}
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        os.environ["MAIS_MCP_ADMIN_OWNERS"] = self.ADMIN
        # Секреты подключений — только во временном каталоге, не в реальном .secrets/.
        root = Path(self._temp_db_dir.name)
        (root / ".secrets").mkdir(mode=0o700, exist_ok=True)
        self._old_root = store.ROOT
        store.ROOT = root
        self.app = create_app()
        self.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        self.app.jinja_env.undefined = StrictUndefined
        self.guest = self.app.test_client()
        self.admin = self._client(self.ADMIN)
        self.plain = self._client(self.PLAIN)

    def tearDown(self):
        store.ROOT = self._old_root
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        super().tearDown()

    def _client(self, owner: str):
        client = self.app.test_client()
        with client.session_transaction() as sess:
            sess["owner"] = owner
            sess.permanent = True
        return client

    @staticmethod
    def _row(page: str, owner: str) -> str:
        match = re.search(
            r"<tr>(?:(?!</tr>).)*?" + re.escape(owner) + r"(?:(?!</tr>).)*?</tr>",
            page, re.S,
        )
        if match is None:
            raise AssertionError(f"нет строки пользователя {owner}")
        return match.group(0)

    @staticmethod
    def _integration_row(page: str, label: str) -> str:
        match = re.search(
            r"<tr>(?:(?!</tr>).)*?" + re.escape(label) + r"(?:(?!</tr>).)*?</tr>",
            page, re.S,
        )
        if match is None:
            raise AssertionError(f"нет строки интеграции {label}")
        return match.group(0)

    @staticmethod
    def _recent_at() -> str:
        """Вчерашний момент: не выпадает из rolling-окна 30 дней."""
        moment = datetime.now(timezone.utc) - timedelta(days=1)
        return moment.replace(microsecond=0).isoformat().replace("+00:00", "Z")

    @staticmethod
    def _cells(row: str) -> list[str]:
        """Текст ячеек строки таблицы (без вложенной разметки)."""
        return [
            re.sub(r"<[^>]+>", "", cell).strip()
            for cell in re.findall(r"<td>(.*?)</td>", row, re.S)
        ]

    @contextmanager
    def _count_queries(self):
        """Считать SQL-выражения, выполненные на соединениях во время запроса.

        `db.connect` подменяется прокси: миграции/схема внутри самого
        `connect()` не учитываются, считаются только запросы страницы.
        """
        original = db.connect
        statements: list[str] = []

        class _Spy:
            def __init__(self, con):
                self._con = con

            def execute(self, sql, params=()):
                statements.append(sql)
                return self._con.execute(sql, params)

            def __getattr__(self, name):
                return getattr(self._con, name)

        def connect():
            return _Spy(original())

        db.connect = connect
        try:
            yield statements
        finally:
            db.connect = original

    def test_users_list_shows_plan_connections_and_last_activity(self):
        owner = "list.user"
        at = self._recent_at()
        user_store.upsert(owner)
        store.add_oauth_connection(owner, "direct", "client", "access", "refresh", "")
        db.execute(
            "INSERT INTO usage_events(owner,at,action_id,source,units,cost_rub,outcome)"
            " VALUES(?,?,?,?,?,?,?)",
            (owner, at, "direct.campaigns.list", "direct", 1, 0.0, "ok"),
        )
        response = self.admin.get("/admin/users")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("Cache-Control"), "no-store")
        page = response.get_data(as_text=True)
        self.assertIn("Всего пользователей", page)
        row = self._row(page, owner)
        self.assertIn("Free", row)
        self.assertIn("<td>1</td>", row)
        self.assertIn(at, row)
        self.assertIn(f'href="/admin/users/{owner}"', row)
        self.assertIn("Открыть", row)

    def test_users_list_query_count_is_constant(self):
        """Число SQL-запросов не зависит от числа пользователей (нет N+1)."""
        for i in range(2):
            user_store.upsert(f"count.user{i}")
        with self._count_queries() as two:
            response = self.admin.get("/admin/users")
        self.assertEqual(response.status_code, 200)
        for i in range(2, 8):
            user_store.upsert(f"count.user{i}")
        with self._count_queries() as eight:
            response = self.admin.get("/admin/users")
        self.assertEqual(response.status_code, 200)
        self.assertIn("count.user7", response.get_data(as_text=True))
        self.assertEqual(
            len(two), len(eight),
            f"2 пользователя: {len(two)} запросов, 8 пользователей: {len(eight)}",
        )

    def test_users_list_columns_match_expected(self):
        """Строки таблицы: те же колонки и значения, что и до оптимизации."""
        at = self._recent_at()
        first, second = "table.a", "table.b"
        user_store.upsert(first, "a@example.com", "Алиса")
        user_store.upsert(second)
        store.add_oauth_connection(first, "direct", "client", "a", "r", "")
        db.execute(
            "INSERT INTO usage_events(owner,at,action_id,source,units,cost_rub,outcome)"
            " VALUES(?,?,?,?,?,?,?)",
            (second, at, "direct.campaigns.list", "direct", 1, 0.0, "ok"),
        )
        page = self.admin.get("/admin/users").get_data(as_text=True)
        created_first = user_store.get(first)["created_at"]
        created_second = user_store.get(second)["created_at"]
        self.assertEqual(
            self._cells(self._row(page, first)),
            [first, "a@example.com", "Пользователь", "active", "Free", "1", "—",
             created_first, "Открыть"],
        )
        self.assertEqual(
            self._cells(self._row(page, second)),
            [second, "—", "Пользователь", "active", "Free", "0", at,
             created_second, "Открыть"],
        )

    def test_users_list_free_without_subscription_row(self):
        """Пользователь без подписки виден как Free, строка в БД не создаётся."""
        owner = "nosub.user"
        user_store.upsert(owner)
        before = db.query_one("SELECT COUNT(*) AS n FROM subscriptions")["n"]
        page = self.admin.get("/admin/users").get_data(as_text=True)
        after = db.query_one("SELECT COUNT(*) AS n FROM subscriptions")["n"]
        self.assertIn("Free", self._row(page, owner))
        self.assertEqual(before, after)

    def test_users_list_paid_subscription_plan(self):
        """Оплаченный тариф берётся из подписок, а не подменяется Free."""
        from billing import service as billing

        owner = "paid.user"
        user_store.upsert(owner)
        billing.subscribe(owner, "pro")
        row = self._row(self.admin.get("/admin/users").get_data(as_text=True), owner)
        self.assertIn("Про", row)
        self.assertTrue(db.query_one(
            "SELECT COUNT(*) AS n FROM subscriptions WHERE owner=? AND status='active'",
            (owner,),
        )["n"])

    def test_user_detail_shows_integrations_without_secrets(self):
        owner = "detail.user"
        user_store.upsert(owner)
        cid = store.add_oauth_connection(owner, "direct", "client", "access-secret-token", "refresh", "")
        token_ref = db.query_one(
            "SELECT token_ref FROM connections WHERE connection_id=?", (cid,)
        )["token_ref"]
        response = self.admin.get(f"/admin/users/{owner}")
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn(owner, page)
        row = self._integration_row(page, "client")
        self.assertIn("<td>Яндекс Директ</td>", row)
        self.assertIn("<td>OAuth</td>", row)
        self.assertNotIn("access-secret-token", page)
        self.assertNotIn("refresh_token", page)
        self.assertNotIn(cid, page)
        self.assertNotIn(token_ref, page)

    def test_user_detail_shows_subscription_and_usage(self):
        owner = "detail.user"
        at = self._recent_at()
        user_store.upsert(owner)
        db.execute(
            "INSERT INTO usage_events(owner,at,action_id,source,units,cost_rub,outcome)"
            " VALUES(?,?,?,?,?,?,?)",
            (owner, at, "direct.campaigns.list", "direct", 3, 0.0, "ok"),
        )
        page = self.admin.get(f"/admin/users/{owner}").get_data(as_text=True)
        self.assertIn("Подписка", page)
        self.assertIn("Free", page)
        self.assertIn("Использование за 30 дней", page)
        self.assertIn(at, page)
        self.assertIn("Яндекс Директ", page)

    def test_user_detail_read_only(self):
        owner = "detail.user"
        user_store.upsert(owner)
        page = self.admin.get(f"/admin/users/{owner}").get_data(as_text=True)
        # Единственное действие — контролируемый вход админа как пользователь.
        self.assertIn(f'action="/admin/users/{owner}/impersonate"', page)
        self.assertNotIn('name="token"', page.lower())
        self.assertNotIn("connection_id", page.lower())
        self.assertEqual(
            self.admin.post(f"/admin/users/{owner}").status_code, 405
        )

    def test_user_detail_unknown_is_404(self):
        self.assertEqual(self.admin.get("/admin/users/nobody").status_code, 404)

    def test_user_detail_non_admin_is_forbidden(self):
        user_store.upsert("detail.user")
        self.assertEqual(
            self.plain.get("/admin/users/detail.user").status_code, 403
        )

    def test_user_detail_guest_is_redirected(self):
        response = self.guest.get("/admin/users/detail.user")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].startswith("/login?next="))

    def test_users_list_guest_is_redirected(self):
        response = self.guest.get("/admin/users")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].startswith("/login?next="))

    def test_navigation_admin_section(self):
        page = self.admin.get("/integrations").get_data(as_text=True)
        self.assertIn("Администрирование", page)
        self.assertIn('href="/admin/users"', page)
        self.assertIn('href="/admin/oauth-apps"', page)
        self.assertIn('href="/admin/data"', page)

    def test_navigation_hides_admin_section_from_plain_user(self):
        page = self.plain.get("/integrations").get_data(as_text=True)
        self.assertNotIn("Администрирование", page)
        self.assertNotIn('href="/admin/users"', page)
        self.assertNotIn('href="/admin/oauth-apps"', page)
        self.assertNotIn('href="/admin/data"', page)


if __name__ == "__main__":
    unittest.main()
