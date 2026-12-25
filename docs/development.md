# Development Guide

## Prerequisites

- Python 3.12+ and [`uv`](https://docs.astral.sh/uv/)
- Node.js 20+ and `npm` (for the React dashboard)

## Setup

```bash
uv python install 3.12
uv sync --extra dev
cd dashboard && npm install
```

## Running quality checks

Run all backend and frontend checks in one command:

```bash
./scripts/check.sh
```

Or run individually:

```bash
# Backend
uv run ruff check .
uv run ruff format --check .
uv run mypy src
uv run pytest

# Frontend
cd dashboard
npm run lint
npm run typecheck
npm test -- --run
npm run build
```

## Dashboard development workflow

Set `MEMORA_AGENT_TOKEN` to a registered local agent credential and run:

```bash
./scripts/dev.sh
```

This starts the FastAPI management API on `http://127.0.0.1:8765` and the Vite dev
server on `http://127.0.0.1:5173` (proxying `/api` to `127.0.0.1:8765`).

To build and serve the production bundle directly from FastAPI:

```bash
cd dashboard && npm run build
cd ..
uv run memora dashboard --agent-tokens-only
```

## Backup and restore (SQLite)

Because SQLite is Memora's authoritative source of truth, back up the database safely
using SQLite's online backup command rather than copying a live file mid-write:

```bash
# Backup
sqlite3 ~/.memora/memora.db ".backup '/path/to/memora-backup.db'"

# Verify backup integrity
sqlite3 /path/to/memora-backup.db "PRAGMA integrity_check;"

# Restore (stop running Memora server/API processes first)
cp /path/to/memora-backup.db ~/.memora/memora.db
uv run memora doctor
```

For portable, cross-database transfers or selective scope backups, use versioned JSON
export/import:

```bash
uv run memora export --agent-token "$MEMORA_AGENT_TOKEN" --include-history -o backup.json
uv run memora import --agent-token "$MEMORA_AGENT_TOKEN" -i backup.json --dry-run
uv run memora import --agent-token "$MEMORA_AGENT_TOKEN" -i backup.json
```

## Rebuilding derived indexes

```bash
uv run memora reindex
```

If an optional local vector backend is enabled, rebuild its derived vectors from active
SQLite rows via `RetrievalService.rebuild_vector_index()`.
