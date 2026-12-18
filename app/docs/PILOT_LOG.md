# Pilot log (live-read evidence only)

Purpose: factual record of pilot smoke runs. No made-up green. Status values only: `done | not_done | confirmed_unavailable`.

## Run log

| Date (UTC) | Wave / Agent | Scope (sources) | Statuses | Incidents / notes | Evidence ref |
|---|---|---|---|---|---|
| 2026-12-18T10:24:15Z | C1 (Wave C) | direct, metrica, callibri (read-only) | direct=`not_done`; metrica=`not_done`; callibri=`not_done` | No incidents. No live read executed: no accessible MCP bearer token / owner-bound connections in session; DB+env+secrets are mais-owned and unreadable. Service healthz=200 and MCP auth gate=401 confirmed. | `app/docs/SMOKE.md` → "Run: 2026-12-18T10:24:15Z (C1, Wave C, live-read pilot evidence only)" |

## Incidents

| Date (UTC) | Source | Severity | Description | Impact | Resolution / next action |
|---|---|---|---|---|---|
| 2026-12-18T10:24:15Z | direct/metrica/callibri | blocker (evidence access) | Agent session cannot access owner-bound credentials/connections (no MCP token; `/srv/data/mcp/`, `/etc/mais/mcp.env`, `/srv/mais/mcp/secrets/` not readable). | Live per-source read smoke cannot be executed from this session; statuses remain `not_done`. | Re-run C1 from an authorized operator context with a valid MCP bearer token (or readable owner-bound connection material) and capture real `execute_action` request/response + request_id per source. |

## How to append

- Add one row per run with UTC timestamp, exact scope, per-source status (`done`/`not_done`/`confirmed_unavailable`), and a concrete reason.
- Link evidence (request, redacted response, retrieved_at, request_id). Metrics must be recalculated from evidence only.
- Never mark `confirmed_unavailable` when the blocker is missing credentials/access; use `not_done`.
