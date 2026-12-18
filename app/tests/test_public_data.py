"""Агрегаты статуса и данных интеграций (без HTTP)."""

from __future__ import annotations

import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from auth.secrets import generate_key
from reports import public_data, public_status
from storage import db


class PublicDataTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old = {k: os.environ.get(k) for k in (
            "MAIS_MCP_DB_PATH", "MAIS_MCP_TOKEN_ENCRYPTION_KEY", "MAIS_MCP_SKIP_LEGACY",
            "MAIS_MCP_LIVE_SOURCES", "MAIS_MCP_PROVIDER_BACKEND")}
        os.environ["MAIS_MCP_DB_PATH"] = "/tmp/opencode/test-public-data.sqlite3"
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
        os.environ["MAIS_MCP_PROVIDER_BACKEND"] = "fixture"
        os.environ["MAIS_MCP_LIVE_SOURCES"] = "metrica"
        for suffix in ("", "-wal", "-shm"):
            Path("/tmp/opencode/test-public-data.sqlite3" + suffix).unlink(missing_ok=True)
        now = datetime.now(timezone.utc)

        def ts(minutes_ago: int) -> str:
            return (now - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")

        rows = [
            (ts(50), "direct.campaigns.list", "ok"),
            (ts(45), "direct.reports.get", "ok"),
            (ts(40), "metrica.reports.get", "ok"),
            (ts(35), "callibri.calls.list", "ok"),
            (ts(30), "callibri.calls.list", "provider_unavailable"),
        ]
        for at, action, outcome in rows:
            db.execute("INSERT INTO audit_events(at,event,owner,tool,action_id,mode,connection_id,outcome,input_sha256)"
                       " VALUES(?,?,?,?,?,?,?,?,?)",
                       (at, "mcp_request", "demo-owner", "execute_action", action, "read", "", outcome, ""))
        # Live-источнику для operational нужен сохранённый credential.
        db.execute(
            "INSERT INTO connections(connection_id,source,owner,label,account_ref,site_id,"
            "token_ref,full_access) VALUES(?,?,?,?,?,?,?,?)",
            ("conn-metrica", "metrica", "demo-owner", "Metrica", "12345678", None,
             "metrica-test-ref", 0),
        )

    @classmethod
    def tearDownClass(cls):
        for suffix in ("", "-wal", "-shm"):
            Path("/tmp/opencode/test-public-data.sqlite3" + suffix).unlink(missing_ok=True)
        for key, value in cls.old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_data_aggregates(self):
        data = public_data.overview()
        self.assertEqual(data["totals"]["direct"], 2)
        self.assertEqual(data["totals"]["metrica"], 1)
        self.assertEqual(data["reliability"]["callibri"]["fail"], 1)
        self.assertEqual(data["active_actions"], 4)
        self.assertIn("Яндекс Директ", public_data.summary(data))
        self.assertGreaterEqual(len(data["days"]), 3)

    def test_status_states(self):
        db.execute("DELETE FROM audit_events WHERE outcome='provider_unavailable'")
        snap = public_status.overview()
        metrica = next(s for s in snap["sources"] if s["code"] == "metrica")
        self.assertEqual(metrica["state"], "operational")
        direct = next(s for s in snap["sources"] if s["code"] == "direct")
        # T-5.3: fixture-источник с успешными событиями в окне считается operational.
        # (Раньше был "demo" без учёта данных; "not_checked" допустим только без данных.)
        self.assertEqual(direct["state"], "operational")

    def test_status_blocked_without_credential(self):
        with patch.object(public_status, "_has_credential",
                          side_effect=lambda code: code != "metrica"):
            snap = public_status.overview()
        metrica = next(s for s in snap["sources"] if s["code"] == "metrica")
        self.assertEqual(metrica["state"], "blocked")
        self.assertIn("credential", metrica["note"])
        # T-5.3: общий уровень может быть degraded, если другой источник
        # реально деградировал в окне; важно, что metrica именно blocked.
        self.assertIn(snap["level"], {"blocked", "degraded"})

    def test_status_degraded_on_provider_error(self):
        db.execute("INSERT INTO audit_events(at,event,owner,tool,action_id,mode,connection_id,outcome,input_sha256)"
                   " VALUES(?,?,?,?,?,?,?,?,?)",
                   ((datetime.now(timezone.utc) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "mcp_request", "demo-owner", "execute_action",
                    "metrica.reports.get", "read", "", "provider_unavailable", ""))
        snap = public_status.overview()
        metrica = next(s for s in snap["sources"] if s["code"] == "metrica")
        self.assertEqual(metrica["state"], "degraded")
        self.assertEqual(snap["level"], "degraded")
        self.assertTrue(snap["recent"])

    def test_typed_provider_codes_are_failures(self):
        codes = ("reauth_required", "quota_exceeded", "forbidden", "conflict", "not_found")
        for code in codes:
            self.assertIn(code, public_status.FAILURES)
            self.assertIn(code, public_status.OUTCOME_LABELS)

        at = (datetime.now(timezone.utc) - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        db.execute("INSERT INTO audit_events(at,event,owner,tool,action_id,mode,connection_id,outcome,input_sha256)"
                   " VALUES(?,?,?,?,?,?,?,?,?)",
                   (at, "mcp_request", "demo-owner", "execute_action",
                    "metrica.reports.get", "read", "", "reauth_required", ""))
        try:
            snap = public_status.overview()
            metrica = next(s for s in snap["sources"] if s["code"] == "metrica")
            self.assertEqual(metrica["state"], "degraded")
        finally:
            db.execute("DELETE FROM audit_events WHERE outcome='reauth_required'")


class AdminsTest(unittest.TestCase):
    def test_env_list_and_admin_check(self):
        from auth import admins
        from storage import db
        old = os.environ.get("MAIS_MCP_ADMIN_OWNERS")
        old_db = os.environ.get("MAIS_MCP_DB_PATH")
        os.environ["MAIS_MCP_ADMIN_OWNERS"] = "demo-owner, mllenkov ; third.user"
        os.environ["MAIS_MCP_DB_PATH"] = "/tmp/opencode/test-admins.sqlite3"
        for suffix in ("", "-wal", "-shm"):
            Path("/tmp/opencode/test-admins.sqlite3" + suffix).unlink(missing_ok=True)
        db.reset_pool()
        db.reset_busy_retries()
        try:
            self.assertEqual(admins.env_owners(),
                             ["demo-owner", "mllenkov", "third.user"])
            self.assertTrue(admins.is_admin("mllenkov"))
            self.assertTrue(admins.is_admin("THIRD.USER"))
            self.assertFalse(admins.is_admin("plainuser"))
        finally:
            if old is None:
                os.environ.pop("MAIS_MCP_ADMIN_OWNERS", None)
            else:
                os.environ["MAIS_MCP_ADMIN_OWNERS"] = old
            if old_db is None:
                os.environ.pop("MAIS_MCP_DB_PATH", None)
            else:
                os.environ["MAIS_MCP_DB_PATH"] = old_db
            db.reset_pool()
            db.reset_busy_retries()


if __name__ == "__main__":
    unittest.main()
