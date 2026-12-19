# AppMetrica integration (read-only MVP) report

## Status
- Implemented in `/home/opencode/int-appmetrica` on branch `feat/integration-appmetrica` (base `be1f54c`).
- Scope respected: read-only, OAuth web redirect, no secrets in code/logs/responses, `MAIS_MCP_WRITE_ENABLED` unchanged (false by default).

## What was done
- Updated `app/integrations/plugins/appmetrica/manifest.json` to a real OAuth integration:
  - `oauth: true`, `default_scopes: ["appmetrica:read", "login:info"]`
  - `auth.kind: oauth`, `auth.identity: login`, `auth.fields: []`
  - `available: true`, `requires_connection: true`
- Added canonical backend `app/integrations/plugins/appmetrica/backend.py` (`AppMetricaBackend`, `accepts_context=True`):
  - `appmetrica.apps.list` -> `GET https://api.appmetrica.yandex.ru/management/v1/applications`
  - `appmetrica.app.get` -> `GET https://api.appmetrica.yandex.ru/management/v1/application/{application_id}` (validates positive integer id)
  - `appmetrica.counters.list` -> same verified applications endpoint (alias, documented in limitations/evidence)
  - Token resolved from connection context (`context.token_ref`) / Yandex live token store, passed only as `Authorization: OAuth <token>`; evidence returned, no secrets.
- Added action cards: `app/integrations/plugins/appmetrica/actions/{appmetrica.apps.list,appmetrica.app.get,appmetrica.counters.list}.json` (read-only, `live_method: read`).
- Wired plugin/backend exposure: updated `app/integrations/plugins/appmetrica/plugin.py`, kept `units.json` (`{}`), added compat shim `app/providers/appmetrica/{__init__.py,live.py}`.
- Wired dispatch/registry:
  - `app/providers/registry.py`: added `appmetrica -> providers.appmetrica.live:AppMetricaBackend`.
  - `app/mais_mcp/handlers.py`: added `appmetrica` to `READ_DISPATCH_SOURCES` (required by integration standard invariant).
- OAuth wiring: added `appmetrica` to `auth/oauth_apps._WEB_REDIRECT_SOURCES` (same Yandex provider callback `https://mcp.mais.su/oauth/yandex-provider/callback`); scopes come from manifest/registry.
- Tests updated/added:
  - Updated hardcoded OAuth source expectations in `app/tests/test_plugin_registry_compat.py` and `app/tests/test_integration_registry.py` to include `appmetrica`.
  - Added `app/tests/test_appmetrica_live.py` covering registry/method wiring, endpoint paths, OAuth header usage, empty-list limitation, app.get validation, and no-token-leak.

## Commits
- `3f829aa` `feat(appmetrica): add read-only OAuth integration MVP`

## Tests
Ran from `/home/opencode/int-appmetrica/app` with `PYTHONPATH=. /srv/mais/mcp/.venv/bin/python -m unittest ...`:

1. `tests.test_integration_standard tests.test_plugin_registry_compat -v`
   - Result: `Ran 28 tests ... OK`
2. `tests.test_appmetrica_live -v` (new test)
   - Result: `Ran 8 tests ... OK`

## Concerns / notes
- `appmetrica.counters.list` is intentionally implemented as an alias to `/management/v1/applications` (AppMetrica uses applications; prompt allowed apps-equivalent endpoint when uncertain). This is read-only and evidence/limitations make the mapping explicit.
- `READ_DISPATCH_SOURCES` in `app/mais_mcp/handlers.py` required adding `appmetrica` for `test_integration_standard` invariant (`backended sources must be in READ_DISPATCH_SOURCES`); without it the requested standard test failed.
- Real OAuth app registration (client id/secret/scopes) must be configured in the target environment; code only wires scopes/redirect-source selection and uses existing SecretStore token flow.
- No live network calls were made; tests mock `urllib.request.urlopen`.
