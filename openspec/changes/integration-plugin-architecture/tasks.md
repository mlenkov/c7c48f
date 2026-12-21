# Tasks

## P1a — ядро контракта (done)
- [x] `app/integrations/plugin.py`: `PluginInfo` (pydantic, frozen, extra=forbid), `Provider` Protocol, `IntegrationPlugin` ABC, `validate_plugin_info`, `validate_manifest_dict`.
- [x] `app/integrations/manager.py`: `DiscoverySource`, `ManifestDirDiscovery`/plugin discovery, `PluginManager.load()` (discover→validate→topo→register→freeze), `IntegrationRegistry` (read-only), fail-closed ошибки с путём/кодом.
- [x] `app/integrations/runtime.py`: `init_registry/get_registry/reset_registry` (lazy singleton; default legacy manifests when plugin dir absent; safe init).
- [x] Тесты: `tests/test_plugin_contract.py`, `tests/test_plugin_manager.py`, `tests/test_plugin_runtime.py`.

## P1b — адаптеры/единый реестр (done, compat)
- [x] Потребители переведены на compat-shims/registry: `integrations/registry.py`, `providers/registry.py`, `billing/units.py`, `auth/oauth_apps.py`, `mais_mcp/handlers.py` (byte-compat цель соблюдена).
- [x] `WORDSTAT_EXPECTED_COST_RUB` вынесен в `billing.units.EXPECTED_COST_RUB`; guard `tests/test_plugin_core_isolation.py`.
- [x] Тесты: `tests/test_plugin_registry_compat.py`, обновлён `tests/test_integration_standard.py` (частично).

## P2 — пилот max (done)
- [x] `app/integrations/plugins/max/*` (manifest/plugin/backend/actions/units).
- [x] Loader агрегирует plugin actions + legacy fallback; runtime мерджит plugin manifests с legacy.
- [x] `tests/test_plugin_portability.py`.

## P3 — миграция интеграций (mostly done)
- [x] Мигрированы в plugin folders: direct, metrica, wordstat, callibri, disk, audience, max, vk_ads, webmaster, appmetrica, market, mediametrica, tovary, spravochnik, eda (+ stubs/realizations по статусу).
- [x] Actions перенесены в plugin actions (глобальный `app/catalog/actions/` очищен, остался README).
- [x] Provider shims сохранены для compat; registry/dispatch покрывают backended sources.
- [x] Legacy `app/integrations/manifests/*.json` дубли удалены; `ManifestDirDiscovery`/`load_manifests()` толерантны к пустому legacy dir, plugin manifests — source of truth (fail-closed completeness сохраняется через `PluginManager.load(public_order=SOURCE_ORDER)`).
- [~] Source-specific ветки в ядре уменьшены безопасно: xmlriver gate/selection централизован в `providers/registry.py`, лимит отчётов обобщён по `{source}:reports`, wordstat quota проверяется data-driven, expected-cost вынесен в plugin `cost_rub.json`. Остались bounded special-cases (xmlriver credential-loading в handlers, direct reports specifics, `READ_DISPATCH_SOURCES` constant).

## P4 — настройки/админка (minimal+)
- [x] `integration_settings` migration + `app/integrations/settings.py` (per-key, non-secret, allowlist).
- [x] `oauth_flow` effective (env > DB > default), `auth/oauth_apps.web_redirect()` использует setting.
- [x] Admin UI: `/admin/oauth-apps` показывает/сохраняет `oauth_flow`; `/admin/plugins` добавлен.
- [x] `tests/test_integration_settings.py`.
- [x] Минимальный P4-хвост закрыт: `/admin/plugins` показывает effective config (value/source/default/options) и reset-to-default для DB override; `integration_settings` имеет in-process TTL cache (30s) + `clear_cache()`; тесты admin/settings обновлены.
- [x] Compat-migration `oauth_apps` → `integration_settings` для non-secret config (client_id/scopes/enabled) с fallback на legacy/env; secret_enc остаётся в `oauth_apps` (без дублирования секретов в integration_settings). Полный удаление legacy таблицы — отдельное решение.

## Evidence (2026-12-20, final pass)
- `cd app && PYTHONPATH=. /srv/mais/mcp/.venv/bin/python -m unittest tests.test_plugin_contract tests.test_plugin_manager tests.test_plugin_runtime tests.test_plugin_registry_compat tests.test_integration_standard tests.test_integration_registry tests.test_p5_facade` → 95 tests, OK (1 skipped), FAIL=0, ERROR=0.
- `cd app && PYTHONPATH=. /srv/mais/mcp/.venv/bin/python -m unittest discover` → 1434 tests, OK (skipped=1) по фактическим регрессиям; 1 failure + 27 errors — env-only (`sqlite3.OperationalError: unable to open database file` для тестов, создающих БД в `/tmp/opencode/*`, недоступном для записи в этом sandbox). Воспроизводится на тех же тестах изолированно.
- `cd /srv/mais/mcp && /srv/mais/mcp/.venv/bin/python -m ruff check app` → All checks passed.
- `cd /srv/mais/mcp && /srv/mais/mcp/.venv/bin/python -m mypy app` → 96 errors in 40 files (pre-existing).

## Remaining risks / follow-up
- Закрыть legacy manifest дубли и сделать единый plugin-only source of truth.
- Дожать P4 (full admin plugins / TTL cache / reset).
- Убрать оставшиеся source-specific ветки в core где безопасно.
- Привести brittle count/parity тесты к менее хрупкой форме (техдолг, проявился при добавлении интеграций).
