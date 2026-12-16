#!/usr/bin/env bash
# Публичный HTTPS через Tailscale Funnel (весь продукт).
set -euo pipefail
cd "$(dirname "$0")/.."
export MAIS_MCP_OWNER="${MAIS_MCP_OWNER:-analytics.mais}"
export MAIS_MCP_API_TOKEN="$(cat /srv/mais/mcp/secrets/preview-token.txt)"
export MAIS_MCP_COOKIE_SECURE="${MAIS_MCP_COOKIE_SECURE:-1}"
export MAIS_MCP_ADMIN_OWNERS="${MAIS_MCP_ADMIN_OWNERS:-analytics.mais,mllenkov}"
export MAIS_MCP_LIVE_SOURCES="${MAIS_MCP_LIVE_SOURCES:-metrica,callibri}"
export MAIS_MCP_PUBLIC_BASE="${MAIS_MCP_PUBLIC_BASE:-https://ocs-vps.tailde2bf2.ts.net}"
export MAIS_MCP_ALLOWED_ORIGINS="${MAIS_MCP_ALLOWED_ORIGINS:-ocs-vps.tailde2bf2.ts.net}"
export MAIS_MCP_DIRECT_BASE="${MAIS_MCP_DIRECT_BASE:-https://api.direct.yandex.com/json/v5/}"
export MAIS_MCP_DAILY_REQUESTS="${MAIS_MCP_DAILY_REQUESTS:-1000}"
export MAIS_MCP_WEEKLY_REQUESTS="${MAIS_MCP_WEEKLY_REQUESTS:-5000}"
export MAIS_MCP_MONTHLY_REQUESTS="${MAIS_MCP_MONTHLY_REQUESTS:-15000}"
export MAIS_MCP_DAILY_COST_RUB="${MAIS_MCP_DAILY_COST_RUB:-0}"
export MAIS_MCP_WRITE_ENABLED="${MAIS_MCP_WRITE_ENABLED:-false}"
exec /srv/mais/mcp/venv/bin/waitress-serve --host 127.0.0.1 --port 18773 --threads 16 app:app
