#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

echo "==> Backend lint & format"
uv run ruff check .
uv run ruff format --check .

echo "==> Backend typecheck"
uv run mypy src

echo "==> Backend tests"
uv run pytest

echo "==> Frontend lint, typecheck, tests, and build"
cd "$ROOT_DIR/dashboard"
npm run lint
npm run typecheck
npm test -- --run
npm run build

echo "==> All quality checks passed."
