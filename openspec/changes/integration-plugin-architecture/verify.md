# Verify

## Scope
- Checked integration-plugin-architecture implementation against code (P1-P4 as landed in main).
- Bridge compliance: design/plan/tasks live in this change folder; no new docs/superpowers specs/plans added for this change.

## Commands / evidence (final pass, 2026-12-20)
- `cd app && PYTHONPATH=. /srv/mais/mcp/.venv/bin/python -m unittest tests.test_plugin_contract tests.test_plugin_manager tests.test_plugin_runtime tests.test_plugin_registry_compat tests.test_integration_standard tests.test_integration_registry tests.test_p5_facade`
  - **Ran 95 tests, OK (skipped=1), FAIL=0, ERROR=0**.
- `cd app && PYTHONPATH=. /srv/mais/mcp/.venv/bin/python -m unittest tests.test_plugin_contract tests.test_plugin_manager tests.test_plugin_runtime tests.test_plugin_registry_compat tests.test_integration_standard tests.test_p5_facade` (core subagent, excluding env-fragile integration_registry DB setup)
  - **Ran 54 tests, OK (skipped=1)**.
- `cd app && PYTHONPATH=. /srv/mais/mcp/.venv/bin/python -m unittest tests.test_integration_settings tests.test_admin_oauth_apps tests.test_plugin_registry_compat tests.test_integration_standard` (P4 subagent)
  - **Ran 67 tests, OK**.
- `cd app && PYTHONPATH=. /srv/mais/mcp/.venv/bin/python -m unittest discover`
  - **Ran 1440 tests, skipped=1**. No code regressions observed. **1 failure + 27 errors = env-only**: `sqlite3.OperationalError: unable to open database file` for tests that create DB under `/tmp/opencode/*` (not writable in this sandbox). Reproduced on isolated affected tests.
- `cd /srv/mais/mcp && /srv/mais/mcp/.venv/bin/python -m ruff check app`
  - **All checks passed**.
- `cd /srv/mais/mcp && /srv/mais/mcp/.venv/bin/python -m mypy app`
  - **96 errors in 40 files** (pre-existing; no mass fix).

## Fixes / closures in this pass
- Fixed broken OpenSpec bridge references: `app/docs/integration-standard.md` and `app/docs/DECISIONS.md`.
- Fixed Direct Reports registry compat regression: `app/integrations/plugins/direct/backend.py` reads TTL/max via shim-aware module lookup (`test_direct_reports_live.ReportRegistryTest` green).
- Fixed env-fragile portability test: `app/tests/test_plugin_portability.py` ignores `__pycache__`/`.pyc`.
- Closed legacy-manifest tail: removed duplicate `app/integrations/manifests/*.json` (8); `app/integrations/manager.py` and `app/integrations/registry.py` tolerate empty legacy dir (plugin manifests source of truth; completeness fail-closed by public_order).
- Updated tests that hardcoded legacy manifests dir: `tests/test_plugin_contract.py`, `tests/test_plugin_manager.py`, `tests/test_plugin_runtime.py`, `tests/test_integration_registry.py`.
- P4 minimal tail: `app/integrations/settings.py` (TTL cache 30s, `clear_cache()`, `reset_setting()`, `effective_config_for_ui()`), `app/webapp/views/admin.py` (reset route + flash), `app/webapp/templates/admin/plugins.html` (effective config value/source/default/options + reset), `app/tests/test_integration_settings.py` and `app/tests/test_admin_oauth_apps.py` updated.
- Core bounded cleanup: `app/providers/registry.py` xmlriver/wordstat gate helpers + dispatch wiring; `app/mais_mcp/handlers.py` uses helpers / generic report-family limit key / data-driven source quota lookup; `app/billing/units.py` merges `cost_rub.json` from plugins; `app/integrations/plugins/wordstat/cost_rub.json` added.

## Remaining (not closed)
- Core still contains some source-specific special-cases (wordstat xmlriver credential-loading bounded in handlers, direct reports specifics, `READ_DISPATCH_SOURCES` constant) — intentional/bounded; needs separate safe refactor.
- oauth_apps non-secret compat migration done (secret_enc remains in oauth_apps; full table removal still a separate decision).
- mypy debt (96 errors / 40 files) — grouped as tech debt; not mass-fixed.
