"""Callibri: проверка доступа и выбор site_id в кабинете."""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest.mock import patch

from auth.secrets import generate_key
from providers.callibri.live import ProviderUnavailable
from storage import cabinet, db
from webapp import create_app

SITES = [
    {"site_id": 83901, "sitename": "Берит", "domains": "berit.ru", "active": "true"},
    {"site_id": 33489, "sitename": "Теплит", "domains": "twinblock.ru", "active": "true"},
]


class CallibriFlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old = {k: os.environ.get(k) for k in (
            "MAIS_MCP_DB_PATH", "MAIS_MCP_TOKEN_ENCRYPTION_KEY", "MAIS_MCP_SKIP_LEGACY")}
        os.environ["MAIS_MCP_DB_PATH"] = "/tmp/opencode/test-callibri-flow.sqlite3"
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
        for suffix in ("", "-wal", "-shm"):
            Path("/tmp/opencode/test-callibri-flow.sqlite3" + suffix).unlink(missing_ok=True)
        cls.app = create_app()
        cls.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        cls.client = cls.app.test_client()
        with cls.client.session_transaction() as sess:
            sess["owner"] = "analytics.mais"

    def setUp(self):
        db.execute("DELETE FROM account_meta WHERE connection_id IN"
                   " (SELECT connection_id FROM connections WHERE source='callibri')")
        db.execute("DELETE FROM connections WHERE source='callibri'")
        db.execute("DELETE FROM pending_callibri")

    @classmethod
    def tearDownClass(cls):
        for suffix in ("", "-wal", "-shm"):
            Path("/tmp/opencode/test-callibri-flow.sqlite3" + suffix).unlink(missing_ok=True)
        for key, value in cls.old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def verify(self):
        with patch("providers.callibri.live.fetch_sites", return_value=SITES):
            response = self.client.post("/api/callibri/verify", json={
                "email": "teplit-ads@yandex.ru", "token": "secret-token",
                "label": "Callibri",
            })
        return response

    def test_verify_returns_projects_without_token(self):
        response = self.verify()
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["sites"][0]["site_id"], 83901)
        self.assertNotIn("secret-token", response.get_data(as_text=True))
        self.assertTrue(data["token_ref"].startswith("callibri-"))
        pending = cabinet.callibri_pending("analytics.mais", data["token_ref"])
        self.assertEqual(pending["email"], "teplit-ads@yandex.ru")
        row = db.query_one("SELECT payload_enc FROM secrets WHERE ref=?", (data["token_ref"],))
        self.assertIsNotNone(row)
        self.assertNotIn("secret-token", row["payload_enc"])

    def test_connect_creates_connection_with_site(self):
        token_ref = self.verify().get_json()["token_ref"]
        response = self.client.post("/api/callibri/connect",
                                    json={"token_ref": token_ref, "site_id": 33489})
        self.assertEqual(response.status_code, 200)
        conns = cabinet.connections("analytics.mais")
        row = next(c for c in conns if c["connection_id"] == response.get_json()["id"])
        self.assertEqual(row["site_id"], 33489)
        self.assertEqual(row["source"], "callibri")
        self.assertEqual(row["account_ref"], "teplit-ads@yandex.ru")
        self.assertEqual(row["token_ref"], token_ref)
        self.assertIsNone(cabinet.callibri_pending("analytics.mais", token_ref))

    def test_delete_connection_removes_secret(self):
        token_ref = self.verify().get_json()["token_ref"]
        created = self.client.post("/api/callibri/connect",
                                   json={"token_ref": token_ref, "site_id": 33489})
        cid = created.get_json()["id"]
        self.assertIsNotNone(db.query_one("SELECT 1 FROM secrets WHERE ref=?", (token_ref,)))
        response = self.client.delete(f"/api/integrations/{cid}")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(db.query_one("SELECT 1 FROM secrets WHERE ref=?", (token_ref,)))
        self.assertIsNone(db.query_one(
            "SELECT connection_id FROM connections WHERE connection_id=?", (cid,)))

    def test_connect_rejects_unknown_site(self):
        token_ref = self.verify().get_json()["token_ref"]
        response = self.client.post("/api/callibri/connect",
                                    json={"token_ref": token_ref, "site_id": 999999})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(db.query_one("SELECT COUNT(*) n FROM connections WHERE source='callibri'")["n"], 0)

    def test_connect_rejects_foreign_owner(self):
        token_ref = self.verify().get_json()["token_ref"]
        other = self.app.test_client()
        with other.session_transaction() as sess:
            sess["owner"] = "other.user"
        response = other.post("/api/callibri/connect",
                              json={"token_ref": token_ref, "site_id": 83901})
        self.assertEqual(response.status_code, 400)

    def test_verify_failure_returns_502_and_no_pending(self):
        with patch("providers.callibri.live.fetch_sites",
                   side_effect=ProviderUnavailable("Callibri HTTP 401")):
            response = self.client.post("/api/callibri/verify", json={
                "email": "teplit-ads@yandex.ru", "token": "bad", "label": "Callibri"})
        self.assertEqual(response.status_code, 502)
        self.assertIn("401", response.get_json()["error"])
        self.assertEqual(db.query_one("SELECT COUNT(*) n FROM pending_callibri")["n"], 0)

    def test_verify_typed_provider_error_returns_502(self):
        from providers.yandex.common import ProviderError

        with patch(
            "providers.callibri.live.fetch_sites",
            side_effect=ProviderError(
                "reauth_required", "Callibri token expired", retryable=False, status=401
            ),
        ):
            response = self.client.post("/api/callibri/verify", json={
                "email": "teplit-ads@yandex.ru", "token": "bad", "label": "Callibri"})
        self.assertEqual(response.status_code, 502)
        self.assertIn("Callibri token expired", response.get_json()["error"])
        self.assertEqual(db.query_one("SELECT COUNT(*) n FROM pending_callibri")["n"], 0)


if __name__ == "__main__":
    unittest.main()
