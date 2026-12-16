#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [ -x node_modules/.bin/stylelint ]; then
  exec node_modules/.bin/stylelint "static/css/**/*.css"
fi
exec npx --yes stylelint@16 "static/css/**/*.css"
