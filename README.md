# Memora

> **Your AI can change. Your memory shouldn't.**

Memora is a local-first, provider-independent long-term memory server for
MCP-compatible AI agents. It stores persistent, structured memory in SQLite
with strict scope-based permissions, provenance, version history, conflict
candidates, hybrid retrieval, a FastMCP server, a loopback-first FastAPI
management API, and an accessible React dashboard.

## Features (Phases 1–8 Complete)

- **Local-first SQLite source of truth (schema v6):** Foreign keys, forward-only
  idempotent migrations, immutable `memory_versions` snapshots, `memory_sources`
  provenance, `feedback`, and append-only `audit_events`.
- **Core memory & lifecycle:** Create, read, update, forget (hard delete across
  SQLite, FTS5, vectors, and incident edges), archive, restore, supersede with
  lineage links, temporal validity (`valid_from`, `valid_until`), expiration
  cleanup, and idempotency keys.
- **Knowledge graph & deterministic conflicts:** Scope-aware entities, directed
  and undirected relationships, dual-endpoint permission-checked BFS traversal,
  heuristic duplicate/conflict detection (no LLM, no silent auto-merge), and
  explicit auditable resolution.
- **Retrieval & bounded context (`src/memora/search/`):** Permission-first FTS5
  keyword search with parity checks, graph expansion, replaceable optional local
  vector backend interface (disabled by default with honest unavailability
  reporting), deterministic explainable ranking, and prompt-injection-safe
  context assembly with char/token budgets and truncation flags.
- **FastMCP server:** All 12 tools, 4 read-only resources, 2 untrusted-data
  prompts, clean STDIO transport (logs on `stderr`), and authenticated
  Streamable HTTP transport.
- **Local management API & versioned import/export:** Loopback-only (`127.0.0.1`)
  FastAPI server exposing `/api/health`, `/api/stats`, `/api/memories`,
  `/api/entities`, `/api/graph`, `/api/agents`, `/api/activity`,
  `/api/conflicts`, `/api/settings`, `/api/import`, `/api/export`, and
  `/api/maintenance/reindex` with restrictive CORS and atomic JSON import/export
  (including `--dry-run` preview).
- **Web Dashboard (`dashboard/`):** React, TypeScript, Vite, and Tailwind CSS
  with all 8 pages: Overview, Memories, Knowledge Graph (`@xyflow/react` +
  accessible table toggle), Timeline, Agents, Conflicts, Activity, and Settings.

## Requirements

- Python 3.12+ and [`uv`](https://docs.astral.sh/uv/)
- Node.js 20+ and `npm` (for building/developing the dashboard)

## Installation

```bash
uv python install 3.12
uv sync --extra dev
cd dashboard && npm install && npm run build
cd ..
```

## Quick Start & CLI Commands

```bash
uv run memora init                 # Create SQLite database & apply migrations
uv run memora status               # Report DB, schema, FTS5 parity, and vector status
uv run memora doctor               # Check config, integrity, migrations, FTS5, vector health
uv run memora reindex              # Rebuild FTS5 index from active SQLite memories
uv run memora serve                # Start MCP server (STDIO default; or --transport http)
uv run memora dashboard            # Start FastAPI management API (+ built dashboard/dist)
uv run memora export -o out.json   # Export authorized data as versioned JSON (v1.0)
uv run memora import -i out.json --dry-run  # Preview validated import without writing
```

Memora stores data under `~/.memora/memora.db` by default. Override via
`MEMORA_DATA_DIR` or `MEMORA_DATABASE_PATH`.

## Known Limitations

- No local ML embedding package is bundled by default; `MEMORA_VECTOR_BACKEND`
  defaults to `disabled`. Attach a custom `EmbeddingProvider` to
  `SQLiteVectorBackend` (or install `sqlite-vec` with an adapter) for semantic
  similarity.
- Token budgets use a deterministic character heuristic (`ceil(len / 4)`).
- Dashboard authentication stores the bearer token in browser `sessionStorage`
  (no cookie-based session flow yet).
- TLS termination is not built into Uvicorn; keep HTTP bound to `127.0.0.1` or
  place it behind a TLS reverse proxy if remote access is explicitly enabled.

## Documentation

- [`docs/architecture.md`](docs/architecture.md) — Component boundaries and data flow
- [`docs/configuration.md`](docs/configuration.md) — Environment variables and defaults
- [`docs/mcp-integration.md`](docs/mcp-integration.md) — MCP client setup, tools, resources, prompts
- [`docs/security.md`](docs/security.md) — Threat model, scope enforcement, prompt-injection safety
- [`docs/data-model.md`](docs/data-model.md) — SQLite schema, indexes, and migrations
- [`docs/development.md`](docs/development.md) — Setup, tests, dashboard dev, backup & restore

## License

Apache License 2.0 — see [`LICENSE`](LICENSE).
