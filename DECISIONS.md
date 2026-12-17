# Decisions

## T-6.1 / A14 — CSP nonce + security headers (webapp)

- **Scope (owned only):** `app/webapp/__init__.py`, `app/webapp/templates/*` (nonce on inline scripts + remove inline handlers), `app/static/ui.js` (minimal handler wiring for modal/reload), `app/tests/test_webapp_security.py`, `DECISIONS.md`. No view business logic, providers, mcp, billing, oauth flow changes.
- **CSP:** per-request nonce stored on `flask.g` and exposed as `csp_nonce` template context. `Content-Security-Policy` set on every response.
  - `script-src`: strict mode (`MAIS_MCP_CSP_STRICT=1`) = `'self' 'nonce-<nonce>'` (no `unsafe-inline`). Transitional fallback (flag off, default) = `'self' 'unsafe-inline'` for staged rollout.
  - `style-src 'self' 'unsafe-inline'` kept temporarily (tech debt) — inline style attributes/tags not inventoried for nonce migration in this task; follow-up can move to nonces/hashes.
  - Also set: `default-src 'self'`, `img-src 'self' data: https:`, `font-src 'self' data:`, `connect-src 'self'`, `frame-ancestors 'none'`, `base-uri 'self'`, `form-action 'self'`, `object-src 'none'`.
- **Headers aligned:** `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` (consistent with `frame-ancestors 'none'`), `Referrer-Policy: strict-origin-when-cross-origin`, minimal `Permissions-Policy: geolocation=(), microphone=(), camera=()`.
- **Inline scripts:** all existing inline `<script>` blocks in templates carry `nonce="{{ csp_nonce }}"` (layouts theme bootstrap, `public/setup_yandex.html`, `admin/oauth_apps.html`).
- **Inline handlers removed:** `onclick` handlers in `public/login.html` and `cabinet/activity.html` replaced with `id`/`data-action` attributes; small delegated handlers added in `static/ui.js` (no business logic).
- **Rollout:** set `MAIS_MCP_CSP_STRICT=1` in env to enforce nonce-only script-src; default off keeps transitional script-src for safe staged rollout.
- **Evidence:** negative tests red on parent (origin/main) for missing nonce/CSP/unsafe-inline guard; green on head. See PR body for logs.
