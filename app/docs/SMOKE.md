# Smoke checklist (P0) — MAIS MCP

Цель: подтвердить, что сервис рабочий (см. `docs/SPEC.md` раздел 4).

## 1. Preflight (окружение)
- [ ] `MAIS_MCP_PUBLIC_BASE` задан
- [ ] `MAIS_MCP_SECRET_KEY` задан
- [ ] `MAIS_MCP_TOKEN_ENCRYPTION_KEY` задан
- [ ] DB доступна (`/srv/data/mcp/...` или `MAIS_MCP_DB_PATH`)
- [ ] `/healthz` возвращает 200

## 2. Auth / кабинет
- [ ] Логин в кабинет работает
- [ ] Создание MCP токена работает
- [ ] `/admin/*` доступен только админу
- [ ] Impersonation start/stop работает и пишет audit

## 3. MCP контракт (обязательно)
- [ ] `tools/list` возвращает ровно 4 инструмента
- [ ] `list_integrations` работает
- [ ] `search_actions` работает
- [ ] `get_action_knowledge` работает
- [ ] `execute_action` read-сценарий работает
- [ ] `knowledge_required` возвращается при пропуске knowledge (негативный тест)

## 4. Источники (live smoke по каждому)
Для каждого источника: `direct`, `metrica`, `wordstat`, `callibri`, `disk`, `audience`, `max`
- [ ] Подключение/наличие connection
- [ ] Статус без секрета в ответе
- [ ] 1 read action успешен (или `blocked` с причиной)
- [ ] Ошибка reauth/permission понятна

## 5. Безопасность / наблюдаемость
- [ ] В ответах/логах нет токенов/секретов
- [ ] audit_events пишутся
- [ ] usage_events пишутся (если включено)
- [ ] rate limit отрабатывает

## 6. Эксплуатация
- [ ] Backup создан
- [ ] Restore проверен
- [ ] systemd restart проверен
- [ ] runbook актуален

## Evidence (заполнить при прогоне)

### Run: 2026-12-18T10:24:15Z (C1, Wave C, live-read pilot evidence only)

- Дата: 2026-12-18T10:24:15Z
- Окружение: `/srv/mais/mcp` (repo `mlenkov/c7c48f`), service `mais-mcp.service` active; health probe local
- Версия/коммит: `135707f` (`origin/main`, Merge PR #31 feat/b3a-text-stdio-concurrency)
- Ограничения прогона: `MAIS_MCP_WRITE_ENABLED=false` (W0). No new features. No made-up green. Metrics recalculated from evidence only.

#### Environment evidence (real probes)

| Probe | Request | Response (redacted) | retrieved_at | request_id |
|---|---|---|---|---|
| healthz | `GET http://127.0.0.1:18773/healthz` | `HTTP 200 {"service":"mais-mcp","status":"ok","version":"0.1.0"}` | 2026-12-18T10:24:15Z | n/a (no request_id header captured) |
| MCP auth gate | `POST http://127.0.0.1:18773/mcp` body=`{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}` (no Bearer) | `HTTP 401 {"error":{"code":"unauthenticated","message":"Invalid or expired access token"}}` | 2026-12-18T10:24:15Z | n/a (unauthenticated error response) |

Credential/connection inspection (safe, no secrets leaked):
- Process env: no `MAIS_MCP*` / `YANDEX*` / `CALLIBRI*` / token-encryption vars present in agent shell (names checked only).
- Secrets dir: `/srv/mais/mcp/secrets` exists but is `mais:mais 0700` (permission denied for this session).
- DB: `/srv/data/mcp/` exists (`runs/` present, `mais`-owned); default `app/runs/mais-mcp.sqlite3` not readable. No readable DB/connection records accessible.
- systemd: `mais-mcp.service` uses `EnvironmentFile=-/etc/mais/mcp.env` (not readable; contents not inspected). No MCP bearer token available to this session.

#### Per-source live smoke (Direct / Metrica / Callibri) — strict

Status values: `done | not_done | confirmed_unavailable`.

| Source | Intended read action (MCP) | Status | Reason | Evidence |
|---|---|---|---|---|
| direct | `execute_action` for `direct.campaigns.list` (read) on owner-bound Direct connection | not_done | No accessible owner-bound Direct connection/credentials in this session (no MCP token, DB/env/secrets are mais-owned and not readable). Live read not attempted to avoid guessing/inventing credentials. | Request not issued (blocked by missing auth/material). Preflight evidence above: MCP `tools/list` without token -> `HTTP 401 unauthenticated` (2026-12-18T10:24:15Z, request_id n/a). Metrics: 0 read actions executed, 0 success, 0 fail (recalculated from evidence only). |
| metrica | `execute_action` for `metrica.counters.list` (read) on owner-bound Metrica connection | not_done | No accessible owner-bound Metrica connection/credentials in this session (no MCP token, DB/env/secrets are mais-owned and not readable). Live read not attempted. | Request not issued (blocked by missing auth/material). Preflight evidence above: MCP `tools/list` without token -> `HTTP 401 unauthenticated` (2026-12-18T10:24:15Z, request_id n/a). Metrics: 0 read actions executed, 0 success, 0 fail (recalculated from evidence only). |
| callibri | `execute_action` for `callibri.sites.list` (read) on owner-bound Callibri connection | not_done | No accessible owner-bound Callibri connection/credentials in this session (no MCP token, DB/env/secrets are mais-owned and not readable). Live read not attempted. | Request not issued (blocked by missing auth/material). Preflight evidence above: MCP `tools/list` without token -> `HTTP 401 unauthenticated` (2026-12-18T10:24:15Z, request_id n/a). Metrics: 0 read actions executed, 0 success, 0 fail (recalculated from evidence only). |

- Результат по источникам:
  - direct: `not_done` — no accessible owner-bound connection/credentials in session; live read not attempted.
  - metrica: `not_done` — no accessible owner-bound connection/credentials in session; live read not attempted.
  - wordstat: not in scope of this C1 run.
  - callibri: `not_done` — no accessible owner-bound connection/credentials in session; live read not attempted.
  - disk: not in scope of this C1 run.
  - audience: not in scope of this C1 run.
  - max: not in scope of this C1 run.
- Блокеры:
  - No MCP bearer token available to agent session; cannot call authenticated MCP tools.
  - DB (`/srv/data/mcp/runs/`) and env (`/etc/mais/mcp.env`) and secrets (`/srv/mais/mcp/secrets/`) are mais-owned / unreadable; cannot confirm connection presence without secret leakage risk.
  - Therefore no real owner-bound per-source read was executed; all three C1 sources recorded as `not_done` (not `confirmed_unavailable`).
