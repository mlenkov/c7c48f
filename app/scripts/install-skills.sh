#!/usr/bin/env bash
set -euo pipefail
# Installs MAIS agent skills into app/.agents/skills (local, not tracked).
# Source of truth: separate repository mais-agent-skills (ADR-10).
# Usage: ./app/scripts/install-skills.sh [TARGET_DIR]

TARGET_DIR="${1:-$(cd "$(dirname "$0")/.." && pwd)/.agents/skills}"
REPO_URL="${MAIS_AGENT_SKILLS_REPO:-https://github.com/mlenkov/mais-agent-skills.git}"

if [ -d "$TARGET_DIR/.git" ]; then
  echo "Updating skills in $TARGET_DIR"
  git -C "$TARGET_DIR" pull --ff-only
else
  mkdir -p "$(dirname "$TARGET_DIR")"
  echo "Cloning skills into $TARGET_DIR"
  git clone "$REPO_URL" "$TARGET_DIR"
fi

echo "Skills installed. Keep skill licenses from the source repository."
