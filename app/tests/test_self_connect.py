"""T-5.1: self-connect UX + docs (5 minutes to first call).

Negative tests first (red on parent):
- direct (web_redirect=false) does NOT render browser-OAuth CTA "Войти через Яндекс"
  and DOES show explicit code-flow limitation (no browser OAuth promise).
- docs/connecting-agents.md exists with safe MCP configs (/mcp, Authorization: Bearer,
  no real tokens/secrets).
- "Проверить подключение" is available for a connected source; missing connection_id
  verify returns predictable error, not 500.
"""

from __future__ import annotations

import os
import re
import tempfile
import unittest
from pathlib import Path

from auth.secrets import generate_key
from storage import cabinet, db
from webapp import create_app

OWNER = "demo-owner"
ROOT = Path(__file__).resolve().parents[2]


class SelfConnectUxTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old = {k: os.environ.get(k) for k in (
            "MAIS_MCP_DB_PATH", "MAIS_MCP_TOKEN_ENCRYPTION_KEY",
            "MAIS_MCP_SKIP_LEGACY", "MAIS_MCP_OWNER", "MAIS_MCP_SECRET_KEY",
            "YANDEX_DIRECT_CLIENT_ID", "YANDEX_DIRECT_CLIENT_SECRET")}
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="mais-mcp-selfconnect-")
        root = Path(cls._tmpdir.name)
        (root / ".secrets").mkdir(mode=0o700, exist_ok=True)
        cls._old_cabinet_root = cabinet.ROOT
        cabinet.ROOT = root
        os.environ["MAIS_MCP_DB_PATH"] = str(root / "selfconnect.sqlite3")
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
        os.environ["MAIS_MCP_OWNER"] = OWNER
        os.environ["MAIS_MCP_SECRET_KEY"] = "test-key"
        # Make Direct OAuth "configured" so the connect button renders; Direct is
        # code-flow (web_redirect=false) so it must NOT promise browser OAuth.
        os.environ["YANDEX_DIRECT_CLIENT_ID"] = "direct-client-id"
        os.environ["YANDEX_DIRECT_CLIENT_SECRET"] = "direct-client-secret"
        cls.app = create_app()
        cls.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        cls.client = cls.app.test_client()
        with cls.client.session_transaction() as sess:
            sess["owner"] = OWNER

    @classmethod
    def tearDownClass(cls):
        cabinet.ROOT = cls._old_cabinet_root
        cls._tmpdir.cleanup()
        for key, value in cls.old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def setUp(self):
        db.execute("DELETE FROM account_meta")
        db.execute("DELETE FROM connections")

    def _body(self, path="/integrations"):
        resp = self.client.get(path)
        self.assertEqual(resp.status_code, 200)
        return resp.get_data(as_text=True)

    def _direct_source_block(self, body: str) -> str:
        # source-grid option for direct
        marker = 'data-source-pick="direct"'
        self.assertIn(marker, body)
        # slice around the direct option; fallback to full body for assertions
        idx = body.find(marker)
        start = max(0, idx - 500)
        end = min(len(body), idx + 500)
        return body[start:end]

    def test_direct_code_flow_no_browser_oauth_cta_and_explicit_limitation(self):
        cabinet.add_connection(OWNER, "direct", "Директ", {"login": "demo", "token": "t"})
        body = self._body()

        # Contract: for web_redirect=false source (Direct) UI must NOT render
        # "Войти через Яндекс" as browser OAuth action for Direct.
        direct_block = self._direct_source_block(body)
        self.assertNotIn("Войти через Яндекс", direct_block)
        # Must show code-flow action instead.
        self.assertIn("Подключить по коду", direct_block)

        # Explicit limitation / no browser OAuth promise for Direct.
        self.assertRegex(body, re.compile(r"Direct.{0,120}код|код подтверждени", re.I | re.S))
        self.assertRegex(body, re.compile(r"без browser OAuth|не browser OAuth|не через browser OAuth", re.I))

    def test_quickstart_block_has_safe_mcp_configs(self):
        body = self._body()
        # 5-minute self-connect block
        self.assertIn("Подключить за 5 минут", body)
        for step in ("Создайте токен", "Скопируйте конфиг", "list_integrations"):
            self.assertIn(step, body)

        # Configs for clients (current names) + correct endpoint/auth form.
        self.assertIn("Claude Desktop", body)
        self.assertIn("Cursor", body)
        self.assertIn("OpenCode", body)
        self.assertIn("/mcp", body)
        self.assertIn("Authorization", body)
        self.assertIn("Bearer", body)

        # No real secrets/tokens leaked in rendered page.
        self.assertNotIn("direct-client-secret", body)
        self.assertNotIn("YANDEX_DIRECT_CLIENT_SECRET", body)
        # No example that looks like a real issued token prefix+secret.
        self.assertNotRegex(body, re.compile(r"mais_mcp_[A-Za-z0-9_-]{20,}"))

    def test_verify_connection_button_present_after_connect(self):
        cabinet.add_connection(OWNER, "direct", "Директ", {"login": "demo", "token": "t"})
        body = self._body()
        # Per-row safe read probe action after connect.
        self.assertIn("Проверить подключение", body)
        self.assertIn("data-verify-connection", body)

    def test_verify_missing_connection_returns_predictable_error_not_500(self):
        resp = self.client.post("/api/integrations/missing-connection-id/verify")
        self.assertNotEqual(resp.status_code, 500)
        self.assertEqual(resp.status_code, 400)
        data = resp.get_json()
        self.assertFalse(data.get("ok"))
        self.assertIn("not found", (data.get("error") or "").lower())


class ConnectingAgentsDocTest(unittest.TestCase):
    def test_doc_exists_with_safe_configs_and_troubleshooting(self):
        doc = ROOT / "docs" / "connecting-agents.md"
        self.assertTrue(doc.exists(), f"missing {doc}")
        text = doc.read_text(encoding="utf-8")

        # Correct endpoint and auth header form.
        self.assertIn("/mcp", text)
        self.assertRegex(text, re.compile(r"Authorization\:\s*Bearer", re.I))

        # Client configs present.
        for name in ("Claude Desktop", "Cursor", "OpenCode"):
            self.assertIn(name, text)

        # Troubleshooting present.
        self.assertRegex(text, re.compile(r"troubleshoot|ошибк|проблем", re.I))

        # Direct limitation: code-flow, no browser OAuth promise.
        self.assertIn("Direct", text)
        self.assertRegex(text, re.compile(r"код|code flow|code-flow", re.I))
        self.assertRegex(text, re.compile(r"без browser OAuth|не browser OAuth|no browser OAuth", re.I))

        # No real secrets/tokens.
        self.assertNotIn("direct-client-secret", text)
        self.assertNotRegex(text, re.compile(r"mais_mcp_[A-Za-z0-9_-]{20,}"))
        self.assertNotRegex(text, re.compile(r"(?i)(api[_-]?key|secret|password)\s*[:=]\s*[\"']?(?!<|YOUR_|your_|xxx|example)[A-Za-z0-9_\-]{16,}"))


if __name__ == "__main__":
    unittest.main()
