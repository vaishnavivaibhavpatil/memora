#!/usr/bin/env bash
set -euo pipefail

# Start the local Memora management API and Vite dashboard dev server.
# Requires MEMORA_AGENT_TOKEN (and optionally MEMORA_HTTP_AUTH_TOKEN).

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if [[ -z "${MEMORA_AGENT_TOKEN:-}" ]]; then
  echo "Error: MEMORA_AGENT_TOKEN must be set to a registered local agent token." >&2
  exit 1
fi

uv run memora init
uv run memora dashboard --agent-tokens-only &
API_PID=$!

cleanup() {
  kill "$API_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

cd "$ROOT_DIR/dashboard"
npm run dev
