# Admin Debug MCP Tools (hidden) — Design

## Intent
Give platform admins/owners a safe MCP debug surface to inspect another user's MAIS MCP state (e.g. `mllenkov`) from their own admin token, without exposing these tools to regular users.

## Goals
- Admin/owner can list accounts and inspect a target account's MCP-visible integration state.
- Tools are invisible to non-admin users.
- No secret/token leakage; auditable.

## Non-goals / Anti-goals
- No admin write/execute-as-user actions.
- No secret/token values, password hashes, OAuth payloads, or encrypted fields in responses.
- No existence leak to non-admin callers.

## Constraints
- MCP auth identity is token owner (`mcp/protocol.py` context). Admin check uses `auth.admins.is_admin(owner)`.
- Existing 4 public tools remain unchanged.

## Approach (chosen)
Add 3 hidden read-only tools, server-gated by admin role:
- `admin_list_accounts` — list safe account rows (owner, login, name, role, status, created_at, has_password; no email).
- `admin_get_account` — `target_owner` required; returns safe account profile + counts (connections, projects, agent_tokens).
- `admin_list_integrations` — `target_owner` required + same pagination params as `list_integrations`; returns same shape as `list_integrations` for target owner.

Alternatives considered:
- Reuse existing tools with `target_owner` param: rejected (leaks capability into public schema; easy to misuse).
- `forbidden` on non-admin call: rejected (reveals tool existence). Chosen `tool_not_found`.
- Full execute-as-user: rejected for now (high risk; separate follow-up).

## Design
- `mcp/tools.py`: define admin tool schemas/definitions; keep public list separate. Add role-aware helpers (`definitions_for_owner`, `get_tool_def`, `is_tool_visible`).
- `mcp/protocol.py`: `tools/list` returns only visible tools for caller owner; `tools/call` resolves tool by name but enforces visibility (non-admin calling admin tool => `tool_not_found`).
- `mcp/handlers.py`: implement handlers; resolve/validate `target_owner` (normalize lower/trim, must exist in users table) after admin gate; reuse connection projections for integrations; never return `token_ref`, secrets, password hashes.
- Audit: log tool-specific event with actor owner, target_owner, outcome, no secrets.

## Security/Privacy
- Server-side admin gate on both list and call.
- Non-admin: hidden + `tool_not_found`.
- Responses exclude secrets (`token_ref`, secret refs/values, password_hash, oauth tokens/codes).
- Read-only annotations/hints.

## Testing
- Non-admin: tools absent from `tools/list`; direct call => `tool_not_found`.
- Admin/owner: can list accounts, get target account, list target integrations.
- Unknown target_owner => predictable error (after admin gate).
- No secret fields in payload.
- Audit event recorded.
