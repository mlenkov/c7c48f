"""A4: списковые запросы кабинета не читают тела ``context_md``.

Списку подключений и проектов нужны только метаданные. Полный текст контекста
читается точечно — ``connection_context()`` / ``project()`` — когда открывается
карточка или форма редактирования.
"""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest.mock import patch

from auth import users
from auth.secrets import generate_key
from storage import cabinet, db
from tests.db_isolation import TemporaryDatabaseTest
from webapp import create_app

OWNER = "projection.owner"
OTHER_OWNER = "projection.other"
CONNECTION_CONTEXT = "Ниша: стоматология. " + "к" * 30000
PROJECT_CONTEXT = "Цели: лиды и записи. " + "п" * 30000


def _sql_of(mock) -> str:
    return " ".join(call.args[0] for call in mock.call_args_list)


def _project_queries(mock) -> list[str]:
    return [call.args[0] for call in mock.call_args_list
            if "FROM projects" in call.args[0]]


class _ProjectionAssertions:
    def assert_list_projection(self, sql: str) -> None:
        """Список не читает тела: ни ``context_md``, ни wildcard-выборки."""
        lowered = sql.lower()
        self.assertNotIn("context_md", lowered)
        self.assertNotRegex(lowered, r"select\s+(?:c\.)?\*")


class CabinetProjectionTest(_ProjectionAssertions, TemporaryDatabaseTest, unittest.TestCase):
    """SQL списков и точечное чтение полного текста."""

    def setUp(self):
        super().setUp()
        self._skip_legacy = patch.dict(os.environ, {"MAIS_MCP_SKIP_LEGACY": "1"})
        self._skip_legacy.start()

    def tearDown(self):
        self._skip_legacy.stop()
        super().tearDown()

    def _connection(self, label: str = "Direct") -> str:
        connection_id = cabinet.add_connection(OWNER, "direct", label, {})
        cabinet.update_connection(
            OWNER, connection_id,
            {"context_md": CONNECTION_CONTEXT, "goals": ["лиды", "записи"],
             "shared_account_id": "12345678"},
        )
        return connection_id

    def test_connections_list_sql_has_no_context_body(self):
        connection_id = self._connection()
        with patch.object(db, "query", wraps=db.query) as query:
            rows = cabinet.connections(OWNER)
        sql = _sql_of(query)
        self.assertIn("FROM connections", sql)
        self.assert_list_projection(sql)

        row = next(r for r in rows if r["connection_id"] == connection_id)
        self.assertNotIn("context_md", row)
        for key in (
            "connection_id", "source", "label", "account_ref", "site_id", "token_ref",
            "auth_type", "expires_at", "validation_state", "validation_message",
            "checked_at", "shared_account_id", "goals", "full_access",
            "source_label", "category", "letter",
        ):
            self.assertIn(key, row)
        self.assertEqual(row["goals"], ["лиды", "записи"])
        self.assertEqual(row["shared_account_id"], "12345678")
        self.assertEqual(row["auth_type"], "manual")

    def test_connection_context_reads_full_body_and_checks_owner(self):
        connection_id = self._connection()
        full = cabinet.connection_context(OWNER, connection_id)
        self.assertEqual(full["connection_id"], connection_id)
        self.assertEqual(full["context_md"], CONNECTION_CONTEXT[:20000])
        self.assertEqual(full["goals"], ["лиды", "записи"])
        self.assertEqual(full["shared_account_id"], "12345678")
        self.assertEqual(full["label"], "Direct")
        self.assertNotIn("token_ref", full)

        with self.assertRaises(ValueError):
            cabinet.connection_context(OTHER_OWNER, connection_id)

    def test_projects_list_sql_has_no_context_body(self):
        connection_id = self._connection()
        project_id = cabinet.create_project(
            OWNER, "Клиника", "Стоматология", PROJECT_CONTEXT, [connection_id])
        with patch.object(db, "query", wraps=db.query) as query:
            rows = cabinet.projects(OWNER)
        sql = _sql_of(query)
        self.assertIn("FROM projects", sql)
        self.assert_list_projection(sql)

        project = next(p for p in rows if p["project_id"] == project_id)
        self.assertNotIn("context_md", project)
        self.assertEqual(project["account_ids"], [connection_id])
        self.assertEqual(project["name"], "Клиника")

        full = cabinet.project(OWNER, project_id)
        self.assertEqual(full["context_md"], PROJECT_CONTEXT)
        self.assertEqual(full["account_ids"], [connection_id])
        with self.assertRaises(ValueError):
            cabinet.project(OTHER_OWNER, project_id)

    def test_project_update_keeps_full_body_behind_point_read(self):
        project_id = cabinet.create_project(OWNER, "Клиника", "Стоматология", "", [])
        cabinet.update_project(
            OWNER, project_id, {"name": "Новая клиника", "context_md": PROJECT_CONTEXT})
        listed = next(p for p in cabinet.projects(OWNER) if p["project_id"] == project_id)
        self.assertEqual(listed["name"], "Новая клиника")
        self.assertNotIn("context_md", listed)
        self.assertEqual(cabinet.project(OWNER, project_id)["context_md"], PROJECT_CONTEXT)

    def test_owner_context_does_not_read_project_bodies(self):
        from mais_mcp.handlers import _owner_context

        connection_id = self._connection()
        cabinet.create_project(OWNER, "Клиника", "Стоматология", PROJECT_CONTEXT,
                               [connection_id])
        with patch.object(db, "query", wraps=db.query) as query:
            context = _owner_context(OWNER)
        project_sql = _project_queries(query)
        self.assertTrue(project_sql)
        for sql in project_sql:
            self.assert_list_projection(sql)
        self.assertEqual(context["projects"][0]["goals"], ["лиды", "записи"])
        # include_context по публичному контракту отдаёт context_md аккаунта,
        # поэтому его читает только явный запрос контекста, а не список.
        self.assertEqual(
            context["account_context"]["accounts"][0]["context_md"],
            CONNECTION_CONTEXT[:20000],
        )


class EditingProjectionTest(unittest.TestCase):
    """Формы редактирования получают полный текст точечным API-запросом."""

    @classmethod
    def setUpClass(cls):
        cls.old = {k: os.environ.get(k) for k in (
            "MAIS_MCP_DB_PATH", "MAIS_MCP_TOKEN_ENCRYPTION_KEY", "MAIS_MCP_SKIP_LEGACY",
            "MAIS_MCP_OWNER", "MAIS_MCP_SECRET_KEY")}
        cls.db_path = "/tmp/opencode/test-list-projection.sqlite3"
        for suffix in ("", "-wal", "-shm"):
            Path(cls.db_path + suffix).unlink(missing_ok=True)
        os.environ["MAIS_MCP_DB_PATH"] = cls.db_path
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
        os.environ["MAIS_MCP_OWNER"] = OWNER
        os.environ["MAIS_MCP_SECRET_KEY"] = "test-key"
        users.upsert(OWNER, "projection@example.com", "Projection")
        cls.app = create_app()
        cls.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        cls.client = cls.app.test_client()
        with cls.client.session_transaction() as sess:
            sess["owner"] = OWNER
            sess.permanent = True

    @classmethod
    def tearDownClass(cls):
        for suffix in ("", "-wal", "-shm"):
            Path(cls.db_path + suffix).unlink(missing_ok=True)
        for key, value in cls.old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def setUp(self):
        db.execute("DELETE FROM account_meta")
        db.execute("DELETE FROM connections")
        db.execute("DELETE FROM projects")

    def test_edit_connection_page_and_api_roundtrip(self):
        connection_id = cabinet.add_connection(OWNER, "direct", "Direct", {})
        cabinet.update_connection(
            OWNER, connection_id,
            {"context_md": CONNECTION_CONTEXT, "goals": ["лиды"]},
        )

        page = self.client.get("/integrations")
        self.assertEqual(page.status_code, 200)
        # Список не тянет 20-30 КБ тела в HTML карточки.
        self.assertNotIn(CONNECTION_CONTEXT[:200], page.get_data(as_text=True))

        response = self.client.get(f"/api/integrations/{connection_id}")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["context_md"], CONNECTION_CONTEXT[:20000])
        self.assertEqual(data["label"], "Direct")
        self.assertNotIn("token_ref", data)

        response = self.client.patch(
            f"/api/integrations/{connection_id}",
            json={"name": "Direct обновлён", "context_md": "Новый контекст", "goals": []},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            cabinet.connection_context(OWNER, connection_id)["context_md"], "Новый контекст")
        self.assertEqual(
            next(r for r in cabinet.connections(OWNER)
                 if r["connection_id"] == connection_id)["label"],
            "Direct обновлён",
        )

    def test_project_card_endpoint_reads_full_text(self):
        project_id = cabinet.create_project(
            OWNER, "Клиника", "Стоматология", PROJECT_CONTEXT, [])

        listing = self.client.get("/api/projects")
        self.assertEqual(listing.status_code, 200)
        project = next(p for p in listing.get_json()["projects"]
                       if p["project_id"] == project_id)
        self.assertNotIn("context_md", project)

        response = self.client.get(f"/api/projects/{project_id}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["context_md"], PROJECT_CONTEXT)
        self.assertEqual(self.client.get("/api/projects/missing").status_code, 404)


if __name__ == "__main__":
    unittest.main()
