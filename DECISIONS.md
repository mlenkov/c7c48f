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

## T-1.2-retention-full / ADR-06-cleanup / T-0.2-hardening — debt cleanup (WP-1/WP-2)

- **Retention (T-1.2-retention-full):** `retention.prune()` now also cleans `oauth_codes` (TTL `MAIS_MCP_RETENTION_OAUTH_CODES_MINUTES`, default 15, by `created_at`) and `agent_tokens` that are revoked/expired long ago (TTL `MAIS_MCP_RETENTION_AGENT_TOKENS_DAYS`, default 90). `agent_tokens` deletion rule: `revoked_at < cutoff` OR `expires_at < cutoff` (grace window after revocation/expiry; active tokens with future/no expiry and no revocation are never touched). Both groups are included in dry-run/counts and covered by tests (red on parent: KeyError / not cleaned; green on head).
- **ADR-06 cleanup (xmlriver):** removed the XmlRiver block from `app/.env.example`. Discovery (`search_actions`) hides `wordstat.xmlriver.*` actions when `MAIS_MCP_WORDSTAT_BACKEND != "xmlriver"` (minimal guard consistent with existing invoke-time guard). Invoke behavior unchanged.
- **CI hardening (T-0.2):** mypy is blocking in CI for changed Python files (no `continue-on-error`); the workflow checks changed-file diff lines to avoid breaking on pre-existing baseline errors outside the PR diff. Ruff select expanded from `E9,F63,F7,F82` to `E7,E9,F` with `F401,F841` ignored; existing violations fixed mechanically (no behavior changes).
- **Safety:** `MAIS_MCP_WRITE_ENABLED=false` default preserved; no provider/runtime behavior changes beyond discovery filtering for off-flag xmlriver.
