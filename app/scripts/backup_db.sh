#!/usr/bin/env bash
# Резервная копия SQLite и зашифрованных секретов.
# Содержимое файлов не печатается; копия базы и архив — 600, внутри архива
# каталоги остаются проходимыми (u+rwX,go-rwx).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEST="${1:-$ROOT/runs/backups}"
DB="${MAIS_MCP_DB_PATH:-runs/mais-mcp.sqlite3}"
SECRETS="$ROOT/.secrets"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"

[[ "$DB" = /* ]] || DB="$ROOT/$DB"

umask 077
mkdir -p "$DEST"
DEST="$(cd "$DEST" && pwd)"

if [[ ! -f "$DB" ]]; then
    echo "база не найдена: $DB" >&2
    exit 1
fi

if ! command -v sqlite3 >/dev/null 2>&1; then
    echo "нужен sqlite3" >&2
    exit 1
fi

DB_OUT="$DEST/mais-mcp-$STAMP.sqlite3"
sqlite3 "$DB" ".backup '$DB_OUT'"
chmod 600 "$DB_OUT"
echo "backup базы: $DB_OUT (600)"

if [[ -d "$SECRETS" ]]; then
    SECRETS_OUT="$DEST/secrets-$STAMP.tar.gz"
    tar -czf "$SECRETS_OUT" -C "$ROOT" --mode='u+rwX,go-rwx' .secrets
    chmod 600 "$SECRETS_OUT"
    echo "backup секретов: $SECRETS_OUT (600)"
else
    echo "каталог .secrets отсутствует — пропущено"
fi
