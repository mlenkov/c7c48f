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

## T-2.2 / WP-2 — MCPServer from official MCP SDK v2

- **Scope (owned):** `app/mais_mcp/server.py` (new), `app/mais_mcp/http.py`, `app/mais_mcp/stdio.py`, `app/tests/test_mcp_sdk_server.py`, `DECISIONS.md`. No behavior changes to handlers/validators/billing/provider logic; legacy `protocol.dispatch` kept for compatibility (existing tests and callers).
- **SDK v2 server:** `mais_mcp.server.create_server()` builds `mcp.server.mcpserver.MCPServer` (official SDK v2, `mcp>=2,<3`) with 4 tools registered via `@mcp.tool()`: `list_integrations`, `search_actions`, `get_action_knowledge`, `execute_action`.
- **Pydantic inputs:** each tool uses Pydantic-typed parameters mirroring `TOOL_DEFINITIONS` (same names/constraints; `extra="forbid"` semantics preserved by explicit params/models for nested `confirmation`). Tool handlers delegate to existing `HANDLERS` + `validate_tool_input`, so structuredContent remains byte-compatible with the current contract.
- **Bearer auth (SDK mechanism):** `MaisTokenVerifier(TokenVerifier)` verifies bearer tokens against existing `auth.api_tokens.verify_api_token_info` (agent_tokens/api_tokens + env preview). Wired via `MCPServer(token_verifier=..., auth=AuthSettings(...))` (`validate_token_resource=False`; issuer/resource configurable by env, defaults to atlas-mcp.ru). HTTP wrapper also preserves the existing 401 JSON body for invalid/missing bearer.
- **Middleware:** `OriginCheckMiddleware` (SDK `ServerMiddleware` protocol) rejects cross-origin `Origin` headers not in allowlist (default allows localhost/127.0.0.1; prod via `MAIS_MCP_ALLOWED_ORIGINS`). `RateLimitMiddleware` applies existing per-owner `LIMITER` to `execute_action` on the SDK path. Transport security (`TransportSecuritySettings`, DNS rebinding protection) also enforces host/origin on HTTP.
- **HTTP transport:** `mais_mcp.http:app` remains the uvicorn ASGI entrypoint; it preserves extra_usage gate + audit log, then delegates to SDK `streamable_http_app(/mcp)`. Supports MCP streamable HTTP (Inspector/real HTTP clients).
- **Stdio transport:** `serve_stdio()` keeps env guard (`MAIS_MCP_API_TOKEN` + `MAIS_MCP_OWNER`) and runs SDK stdio transport (`mcp.run(transport="stdio")`).
- **Safety:** `MAIS_MCP_WRITE_ENABLED` default remains false (unchanged). No secret/token logging added.
- **Evidence (gates):** `test_contract_parity` green (22 tests) and `test_protocol` green (14 tests). New negative/positive SDK HTTP tests green (3): invalid bearer -> 401, `Origin: evil.com` -> 403 refusal, valid bearer initialize over streamable HTTP -> `mais-mcp` initialize result. Stdio smoke: initialize + tools/list over SDK stdio returns 4 tools. `test_billing_mcp` green (54). Red-on-parent: `app/mais_mcp/server.py` absent on origin/main.

## T-2.5/T-2.6 — Validator (jsonschema Draft 2020-12) + search_actions discovery

- **Validator:** `mais_mcp.validators.validate_schema` now validates via `jsonschema.Draft202012Validator` (Draft 2020-12) with deterministic error ordering; preserves `validate_schema`/`validate_tool_input` API and execute_action mode/field guards.
- **Depth limit:** nested depth > 50 (value or schema) is rejected as a validation violation (`nesting depth exceeds limit (50)`), preventing deep-nesting DoS.
- **Discovery/search:** `search_actions` matches and ranks deterministically over `action_id`, `title`, `summary`, `tags`, and `aliases` (alias query finds action). Stable cursor pagination preserved (offset over stable ranked list; tie-break by `action_id`).
- **xmlriver off-flag:** `wordstat.xmlriver.*` actions remain hidden from `search_actions` when `MAIS_MCP_WORDSTAT_BACKEND != "xmlriver"` (A3 guard preserved; no regression).
- **Safety:** `MAIS_MCP_WRITE_ENABLED` default remains false (unchanged).
