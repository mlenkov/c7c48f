#!/usr/bin/env bash
# Бесшовное обновление MAIS MCP.
#
# Слушающий сокет принадлежит systemd (mais-mcp.socket), поэтому во время
# перезапуска новые соединения стоят в очереди ядра, а не получают отказ.
# Старый процесс по SIGTERM дорабатывает текущие запросы.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ "${SKIP_CHECKS:-0}" != "1" ]; then
  ./.venv/bin/python scripts/build_css.py --check
  ./scripts/lint_css.sh
fi

sudo systemctl restart mais-mcp

for _ in $(seq 1 30); do
  if curl -fsS http://127.0.0.1:18773/healthz >/dev/null 2>&1; then
    echo "mais-mcp is healthy"
    exit 0
  fi
  sleep 1
done

echo "mais-mcp did not become healthy after restart" >&2
exit 1
