#!/usr/bin/env bash
# Поднимает preview mais-mcp на Tailscale-IP хаба.
set -euo pipefail
cd "$(dirname "$0")/.."
export MAIS_MCP_OWNER="${MAIS_MCP_OWNER:-analytics.mais}"
export MAIS_MCP_API_TOKEN="$(cat /srv/mais/mcp/secrets/preview-token.txt)"
export MAIS_MCP_COOKIE_SECURE="${MAIS_MCP_COOKIE_SECURE:-0}"
export MAIS_MCP_ADMIN_OWNERS="${MAIS_MCP_ADMIN_OWNERS:-analytics.mais,mllenkov}"
export MAIS_MCP_LIVE_SOURCES="${MAIS_MCP_LIVE_SOURCES:-metrica,callibri}"
export MAIS_MCP_ALLOWED_ORIGINS="${MAIS_MCP_ALLOWED_ORIGINS:-100.75.118.96}"
exec /srv/mais/mcp/venv/bin/waitress-serve --host 100.75.118.96 --port 18773 --threads 16 app:app
