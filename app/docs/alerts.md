# Alerts (T-6.4 / A14)

Minimal alert rules for production monitoring. Source of truth for metrics: `GET /metrics` (Prometheus text).

## Metrics

- `mcp_requests_total{tool,source,outcome}` — counter of MCP requests by tool/outcome.
- `mcp_request_latency_ms_sum` / `mcp_request_latency_ms_count` — latency accumulator.
- `mcp_provider_errors_total{source,code}` — provider errors (HTTP/transport).
- `mcp_auth_failures_total` — auth failures.
- `mcp_rate_limited_total` — rate-limited requests.
- `mcp_db_busy_total` — SQLite busy/locked errors.

## Alert rules

| Alert | Condition (example) | Severity | Action |
|---|---|---|---|
| 5xx / internal error rate | `rate(mcp_requests_total{outcome="internal_error"}[5m]) / rate(mcp_requests_total[5m]) > 0.02` for 10m | high | Check app logs by `correlation_id`, inspect deploy/DB/locks |
| Auth failures spike | `increase(mcp_auth_failures_total[5m]) > 20` | medium | Check token misuse/expiry, suspicious clients, auth config |
| Provider timeout spike | `increase(mcp_provider_errors_total{code="provider_unavailable"}[5m]) > 10` | medium | Check provider status/network, retry/backoff, timeouts |
| Provider 5xx spike | `increase(mcp_provider_errors_total{code="provider_error"}[5m]) > 10` | medium | Check provider upstream and error logs |
| DB busy | `increase(mcp_db_busy_total[5m]) > 0` | high | Check SQLite lock contention, long transactions, writer queue |
| Backup stale | backup age > 24h (from backup job/monitoring, not /metrics) | high | Check backup job logs/storage, run manual backup |

## Notes

- `/metrics` must not expose secrets/PII (no tokens, emails, credentials).
- Correlate spikes with structured JSON logs (`event`, `request_id`, `correlation_id`, `outcome`).
- Alert thresholds are initial defaults; tune after production baseline.
