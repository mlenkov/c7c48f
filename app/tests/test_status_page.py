"""T-5.3: per-source status/SLO page.

Negative/security cases:
- status page must not leak secrets/tokens/owner-specific connection_id/account_ref;
- when there is no data, source state is unknown/not_checked (not "ok");
- provider error is reflected as degraded/error with error class.
"""

from __future__ import annotations

import os
import unittest
from datetime import datetime, timezone

from auth.secrets import generate_key
from storage import db
from storage import telemetry_health
from tests.db_isolation import TemporaryDatabaseTest
from webapp import create_app


class StatusPageTest(TemporaryDatabaseTest, unittest.TestCase):
    ENV_KEYS = (
        "MAIS_MCP_TOKEN_ENCRYPTION_KEY",
        "MAIS_MCP_PROVIDER_BACKEND",
        "MAIS_MCP_LIVE_SOURCES",
        "YANDEX_FOLDER_ID",
    )

    def setUp(self):
        super().setUp()
        self.old_env = {key: os.environ.get(key) for key in self.ENV_KEYS}
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        os.environ["MAIS_MCP_PROVIDER_BACKEND"] = "fixture"
        os.environ.pop("MAIS_MCP_LIVE_SOURCES", None)
        os.environ.pop("YANDEX_FOLDER_ID", None)
        self.app = create_app()
        self.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        self.client = self.app.test_client()

    def tearDown(self):
        for key, value in self.old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        super().tearDown()

    def _insert_connection(self, *, owner: str, source: str, connection_id: str,
                           token_ref: str = "", account_ref: str = "",
                           auth_type: str = "manual"):
        # Вставка через SQL: проверяем именно то, что страница не выдаёт
        # owner/connection_id/account_ref/token_ref.
        db.execute(
            """
            INSERT INTO connections(
                connection_id, source, owner, label, account_ref, site_id, token_ref, full_access
            ) VALUES(?,?,?,?,?,NULL,?,0)
            """,
            (connection_id, source, owner, f"label-{owner}", account_ref, token_ref),
        )
        # auth_type живёт в схеме не везде одинаково; обновляем только если колонка есть.
        try:
            db.execute("UPDATE connections SET auth_type=? WHERE connection_id=?",
                       (auth_type, connection_id))
        except Exception:
            pass

    def _insert_audit(self, *, owner: str, action_id: str, outcome: str, at: str):
        db.execute(
            """
            INSERT INTO audit_events(at, event, owner, tool, action_id, mode, connection_id, outcome, input_sha256)
            VALUES(?,?,?,?,?,?,?,?,?)
            """,
            (at, "tool_call", owner, "execute_action", action_id, "read", "conn-internal", outcome, "deadbeef"),
        )

    def test_status_page_does_not_expose_secrets_or_owner_connection_ids(self):
        # Чужие owner-данные и секретоподобные значения не должны попасть в HTML.
        secret_token = "sk_live_SUPERSECRET_TOKEN_12345"
        self._insert_connection(
            owner="victim-owner@example.com",
            source="direct",
            connection_id="conn-LEAK-999",
            token_ref=secret_token,
            account_ref="acct-OWNER-PRIVATE-777",
            auth_type="oauth",
        )
        # Ошибка тоже не должна тащить секреты/идентификаторы.
        self._insert_audit(
            owner="victim-owner@example.com",
            action_id="direct.campaigns.list",
            outcome="provider_error",
            at=datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        )

        resp = self.client.get("/status")
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)

        forbidden = [
            "conn-LEAK-999",
            "sk_live_SUPERSECRET_TOKEN_12345",
            "acct-OWNER-PRIVATE-777",
            "victim-owner@example.com",
            "conn-internal",
            "SUPERSECRET",
        ]
        for marker in forbidden:
            self.assertNotIn(marker, body, f"status page leaked: {marker}")

        # Страница статуса должна показывать агрегированные поля (без секретов).
        self.assertIn("backend_mode", body)
        self.assertIn("last_error_class", body)
        self.assertIn("oauth_config_state", body)
        self.assertIn("Режим:", body)

    def test_no_data_shows_not_checked_not_ok(self):
        resp = self.client.get("/status")
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)

        rows = telemetry_health.source_statuses(window_hours=24)
        self.assertTrue(rows)
        for row in rows:
            self.assertIn(row["health_state"], {"unknown", "not_checked"},
                          f"{row['source']} should be unknown/not_checked when no data")
            self.assertNotEqual(row["health_state"], "ok")
            self.assertNotEqual(row["health_state"], "operational")

        # В UI не должно быть "успешно/ok" для источников без наблюдений.
        self.assertIn("not_checked", body)
        # Пер-источниковые строки должны быть не проверены.
        for code in ("direct", "metrica", "wordstat", "callibri"):
            self.assertRegex(body, rf'data-source-row="{code}"[\s\S]*?status-state-(unknown|not_checked)')
        # Источники без данных не должны выглядеть как ok.
        self.assertNotRegex(body, r'data-source-row="(direct|metrica|wordstat|callibri)"[\s\S]*?status-state-ok[" ]')

    def test_provider_error_reflected_as_degraded_or_error(self):
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        # Один источник с ошибкой, без успешных чтений в окне.
        self._insert_audit(owner="o1", action_id="direct.campaigns.list",
                           outcome="provider_error", at=now)

        rows = {r["source"]: r for r in telemetry_health.source_statuses(window_hours=24)}
        self.assertIn(rows["direct"]["health_state"], {"degraded", "error"})
        self.assertEqual(rows["direct"]["last_error_class"], "provider_error")
        self.assertIsNone(rows["direct"]["last_successful_read_at"])

        resp = self.client.get("/status")
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)
        self.assertRegex(body, r'data-source-row="direct"[\s\S]*?status-state-(degraded|error)')
        self.assertIn("provider_error", body)


if __name__ == "__main__":
    unittest.main()
