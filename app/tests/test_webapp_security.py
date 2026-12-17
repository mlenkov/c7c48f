"""T-6.1 / A14: CSP nonce + security headers."""

from __future__ import annotations

import os
import re
import unittest

from tests.db_isolation import TemporaryDatabaseTest
from webapp import create_app


class WebappSecurityHeadersTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self._old = {k: os.environ.get(k) for k in ("MAIS_MCP_CSP_STRICT", "MAIS_MCP_ADMIN_OWNERS")}
        os.environ["MAIS_MCP_ADMIN_OWNERS"] = "admin"
        os.environ["MAIS_MCP_CSP_STRICT"] = "1"
        self.app = create_app()
        self.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        self.client = self.app.test_client()

    def tearDown(self):
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        super().tearDown()

    def _csp(self, response):
        return response.headers.get("Content-Security-Policy", "")

    def _nonce_from_csp(self, csp: str) -> str | None:
        m = re.search(r"'nonce-([^']+)'", csp)
        return m.group(1) if m else None

    def test_html_response_has_csp_with_nonce(self):
        response = self.client.get("/login?skip_setup=1")
        self.assertEqual(response.status_code, 200)
        csp = self._csp(response)
        self.assertIn("script-src", csp)
        nonce = self._nonce_from_csp(csp)
        self.assertTrue(nonce, f"no nonce in CSP: {csp!r}")
        body = response.get_data(as_text=True)
        # inline theme bootstrap must carry the same nonce
        self.assertIn(f'<script nonce="{nonce}">', body)

    def test_nonce_is_unique_per_request(self):
        r1 = self.client.get("/login?skip_setup=1")
        r2 = self.client.get("/login?skip_setup=1")
        n1 = self._nonce_from_csp(self._csp(r1))
        n2 = self._nonce_from_csp(self._csp(r2))
        self.assertTrue(n1 and n2)
        self.assertNotEqual(n1, n2)

    def test_strict_script_src_has_no_unsafe_inline(self):
        # Mutation guard: "return unsafe-inline in script-src" must fail.
        response = self.client.get("/login?skip_setup=1")
        csp = self._csp(response)
        script = [p.strip() for p in csp.split(";") if p.strip().startswith("script-src")]
        self.assertTrue(script, f"no script-src directive: {csp!r}")
        self.assertNotIn("'unsafe-inline'", script[0])

    def test_security_headers_present_and_consistent(self):
        response = self.client.get("/login?skip_setup=1")
        h = response.headers
        self.assertEqual(h.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(h.get("X-Frame-Options"), "DENY")
        self.assertEqual(h.get("Referrer-Policy"), "strict-origin-when-cross-origin")
        self.assertIn("geolocation=()", h.get("Permissions-Policy", ""))
        csp = self._csp(response)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertIn("default-src 'self'", csp)
        self.assertIn("object-src 'none'", csp)
        self.assertIn("base-uri 'self'", csp)
        # style-src keeps unsafe-inline temporarily (tech debt, documented in DECISIONS)
        style = [p.strip() for p in csp.split(";") if p.strip().startswith("style-src")]
        self.assertTrue(style)
        self.assertIn("'unsafe-inline'", style[0])

    def test_transitional_mode_keeps_unsafe_inline_when_flag_off(self):
        os.environ["MAIS_MCP_CSP_STRICT"] = "0"
        app = create_app()
        app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        client = app.test_client()
        csp = self._csp(client.get("/login?skip_setup=1"))
        script = [p.strip() for p in csp.split(";") if p.strip().startswith("script-src")]
        self.assertTrue(script, f"no script-src directive: {csp!r}")
        self.assertIn("'unsafe-inline'", script[0])


class WebappSecuritySmokeTest(TemporaryDatabaseTest, unittest.TestCase):
    """Regression smoke: key pages render and no inline handlers remain."""

    def setUp(self):
        super().setUp()
        self._old = {k: os.environ.get(k) for k in ("MAIS_MCP_CSP_STRICT", "MAIS_MCP_ADMIN_OWNERS")}
        os.environ["MAIS_MCP_ADMIN_OWNERS"] = "admin"
        os.environ["MAIS_MCP_CSP_STRICT"] = "1"
        self.app = create_app()
        self.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)

    def tearDown(self):
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        super().tearDown()

    def test_login_page_renders_without_inline_handlers(self):
        response = self.app.test_client().get("/login?skip_setup=1")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertNotIn("onclick=", body)
        # key JS is served (smoke for modal/reload handlers)
        ui = self.app.test_client().get("/static/ui.js")
        self.assertEqual(ui.status_code, 200)
        js = ui.get_data(as_text=True)
        self.assertIn("setup-modal-open", js)
        self.assertIn("setup-modal-close", js)
        self.assertIn("reload-page", js)

    def test_cabinet_page_renders_without_inline_handlers(self):
        client = self.app.test_client()
        with client.session_transaction() as sess:
            sess["owner"] = "admin"
            sess.permanent = True
        response = client.get("/activity")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertNotIn("onclick=", body)
        nonce = re.search(r"'nonce-([^']+)'", response.headers.get("Content-Security-Policy", ""))
        self.assertTrue(nonce)
        # cabinet layout inline bootstrap is nonced
        self.assertIn(f'<script nonce="{nonce.group(1)}">', body)

    def test_setup_page_renders_with_nonce_and_no_inline_handlers(self):
        # Setup/login-adjacent auth page must render with CSP nonce and no inline handlers.
        response = self.app.test_client().get("/setup")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertNotIn("onclick=", body)
        csp = response.headers.get("Content-Security-Policy", "")
        nonce = re.search(r"'nonce-([^']+)'", csp)
        self.assertTrue(nonce, f"no nonce in CSP: {csp!r}")
        self.assertIn(f'<script nonce="{nonce.group(1)}">', body)


if __name__ == "__main__":
    unittest.main()
