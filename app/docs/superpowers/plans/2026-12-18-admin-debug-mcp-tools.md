# Admin Debug MCP Tools Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add hidden admin/owner-only MCP tools for debugging another user's account state (`target_owner`) without exposing tool existence or secrets to regular users.

**Architecture:** Extend MCP tool registry with an admin-only tool set and role-aware visibility helpers. `tools/list` filters by caller admin role; `tools/call` treats hidden admin tools as `tool_not_found` for non-admins. Handlers resolve `target_owner` after admin gate and return safe read-only projections, with audit events.

**Tech Stack:** Python 3.11, stdlib unittest, existing MCP JSON-RPC/handlers, SQLite stores (`auth.users`, `auth.admins`, `storage.cabinet`, `auth.store`).

**Spec:** `docs/superpowers/specs/2026-12-18-admin-debug-mcp-tools-design.md`

## Global Constraints

- Non-admin callers must not see admin tools in `tools/list` and must get `tool_not_found` on direct call (no existence leak).
- Server-side gate only: `auth.admins.is_admin(owner)`; never trust schema/description.
- Read-only tools only; no write/execute-as-user.
- No secrets in responses/logs/audit details: no `password_hash`, no token values, no `token_ref`, no OAuth secrets/codes.
- Reuse existing owner-scoped data access; target selection only after admin gate.
- Keep existing 4 public tools unchanged.

## Review Focus

- Non-admin direct call by name: returns `tool_not_found` (not `forbidden` / not `invalid_input`) so tool existence is not leaked.
- `tools/list` for non-admin: contains only 4 public tools; no `admin_*` names.
- Admin tool response: contains no `token_ref`, `password_hash`, `access_token`, `refresh_token`, `secret`.
- Unknown `target_owner`: predictable validation/not-found error only after admin gate.

---

### Task 1: Tool visibility gating (protocol + tool registry)

**Files:**
- Modify: `app/mcp/tools.py`
- Modify: `app/mcp/protocol.py`
- Test: `app/tests/test_admin_debug_tools.py`

**Interfaces:**
- Consumes: `auth.admins.is_admin(owner)`; existing `TOOL_DEFINITIONS`/`TOOLS_BY_NAME`.
- Produces: `ADMIN_TOOL_DEFINITIONS`, `definitions_for_owner(owner)`, `get_visible_tool(name, owner)`, protocol behavior hiding admin tools.

- [ ] **Step 1: Write the failing test**

```python
def test_tools_list_hides_admin_tools_for_regular_user(self):
    body = {"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}
    res = protocol.dispatch(body, owner="mllenkov")
    names = [t["name"] for t in res["result"]["tools"]]
    self.assertEqual(names, ["list_integrations","search_actions","get_action_knowledge","execute_action"])

def test_admin_tool_call_is_hidden_for_regular_user(self):
    body = {"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"admin_list_accounts","arguments":{}}}
    res = protocol.dispatch(body, owner="mllenkov")
    err = res["result"]["structuredContent"]["error"]
    self.assertEqual(err["code"], "tool_not_found")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /tmp/opencode/wt-admin-mcp/app && PYTHONPATH=. /srv/mais/mcp/.venv/bin/python -m unittest tests.test_admin_debug_tools -v`
Expected: FAIL (module/test missing or admin tools not hidden yet)

- [ ] **Step 3: Implement minimal visibility layer**

In `tools.py` add admin tool defs (names `admin_list_accounts`, `admin_get_account`, `admin_list_integrations`) and helpers:
```python
def definitions_for_owner(owner: str | None) -> list[dict]: ...
def get_visible_tool(name: str, owner: str | None) -> dict | None: ...  # returns def or None
```
`get_visible_tool` returns admin def only when `is_admin(owner)`.
In `protocol.py` use `definitions_for_owner(owner)` for `tools/list`; in `_call_tool` use `get_visible_tool` and raise `tool_not_found` when None.

- [ ] **Step 4: Run test to verify it passes**

Run: same command
Expected: PASS

- [ ] **Step 5: Commit**

```bash
cd /tmp/opencode/wt-admin-mcp && git add app/mcp/tools.py app/mcp/protocol.py app/tests/test_admin_debug_tools.py && git commit -m "feat(mcp): hide admin debug tools from non-admin users"
```

### Task 2: Admin account list/get handlers (safe, audited)

**Files:**
- Modify: `app/mcp/handlers.py`
- Modify: `app/mcp/tools.py` (schemas if needed)
- Test: `app/tests/test_admin_debug_tools.py`

**Interfaces:**
- Consumes: `auth.admins.is_admin`, `auth.users.list_users/get/normalize_login/count_users`, `storage.db` counts, `mcp.audit`.
- Produces: `admin_list_accounts`, `admin_get_account` handlers.

- [ ] **Step 1: Write failing tests**

```python
def test_admin_can_list_accounts_without_secrets(self):
    # seed regular user mllenkov and owner admin
    res = call("admin_list_accounts", {}, owner="admin-owner")
    accounts = res["accounts"]
    self.assertTrue(any(a["owner"] == "mllenkov" for a in accounts))
    dumped = json.dumps(res)
    assert "password_hash" not in dumped and "token_ref" not in dumped

def test_admin_get_account_unknown_target(self):
    with self.assertRaises(ToolError) as e:
        handlers.admin_get_account({"target_owner":"nope"}, {"owner":"admin-owner"})
    self.assertIn(e.exception.code, ("not_found","invalid_input"))

def test_non_admin_get_account_hidden(self):
    res = protocol.dispatch({"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"admin_get_account","arguments":{"target_owner":"mllenkov"}}}, owner="mllenkov")
    self.assertEqual(res["result"]["structuredContent"]["error"]["code"], "tool_not_found")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /tmp/opencode/wt-admin-mcp/app && PYTHONPATH=. /srv/mais/mcp/.venv/bin/python -m unittest tests.test_admin_debug_tools -v`
Expected: FAIL

- [ ] **Step 3: Implement handlers**

Add helpers: `_require_admin(ctx)`, `_resolve_target_owner(value)`.
`admin_list_accounts`: admin gate; return safe rows from `users.list_users()` plus counts (`connections`, `projects`, `agent_tokens`) via db queries; no `password_hash`/email.
`admin_get_account`: admin gate; resolve target; return account safe fields + counts; audit.

- [ ] **Step 4: Run tests**

Run: same command
Expected: PASS

- [ ] **Step 5: Commit**

```bash
cd /tmp/opencode/wt-admin-mcp && git add app/mcp/handlers.py app/mcp/tools.py app/tests/test_admin_debug_tools.py && git commit -m "feat(mcp): add admin account debug tools"
```

### Task 3: Admin act-as integrations view (target_owner) + audit + regression

**Files:**
- Modify: `app/mcp/handlers.py`
- Test: `app/tests/test_admin_debug_tools.py`

**Interfaces:**
- Consumes: existing `list_integrations` projection logic / `STORE.connections_for`; `cabinet.connections_by_source` not required.
- Produces: `admin_list_integrations(target_owner, ...)` same shape as `list_integrations` plus `target_owner`.

- [ ] **Step 1: Write failing tests**

```python
def test_admin_can_list_integrations_for_target_user(self):
    # seed target user mllenkov with one direct connection owned by mllenkov
    res = call("admin_list_integrations", {"target_owner":"mllenkov"}, owner="admin-owner")
    self.assertEqual(res["target_owner"], "mllenkov")
    direct = [i for i in res["integrations"] if i["integration_id"]=="direct"][0]
    self.assertEqual(len(direct["connections"]), 1)
    dumped = json.dumps(res)
    assert "token_ref" not in dumped

def test_non_admin_cannot_list_integrations_for_target_user(self):
    res = protocol.dispatch({"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"admin_list_integrations","arguments":{"target_owner":"mllenkov"}}}, owner="mllenkov")
    self.assertEqual(res["result"]["structuredContent"]["error"]["code"], "tool_not_found")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /tmp/opencode/wt-admin-mcp/app && PYTHONPATH=. /srv/mais/mcp/.venv/bin/python -m unittest tests.test_admin_debug_tools -v`
Expected: FAIL

- [ ] **Step 3: Implement handler**

`admin_list_integrations`: admin gate; resolve target; call internal helper reused from `list_integrations` (extract core into `_list_integrations_for_owner(owner, params, actor_owner=None, target_owner=None)` or pass owner override) and return payload + `"target_owner": target`. Audit actor+target.

- [ ] **Step 4: Run tests**

Run:
- `cd /tmp/opencode/wt-admin-mcp/app && PYTHONPATH=. /srv/mais/mcp/.venv/bin/python -m unittest tests.test_admin_debug_tools -v`
- `cd /tmp/opencode/wt-admin-mcp/app && PYTHONPATH=. /srv/mais/mcp/.venv/bin/python -m unittest tests.test_mcp_protocol tests.test_mcp_auth -v` (regression)

Expected: PASS

- [ ] **Step 5: Commit**

```bash
cd /tmp/opencode/wt-admin-mcp && git add app/mcp/handlers.py app/mcp/tools.py app/mcp/protocol.py app/tests/test_admin_debug_tools.py && git commit -m "feat(mcp): add admin act-as integration debug tool"
```
