# Configuration

Memora is configured via environment variables prefixed with `MEMORA_` (or a local `.env`
file). See `.env.example` for safe defaults.

## Core storage and logging

| Variable | Default | Description |
| --- | --- | --- |
| `MEMORA_DATA_DIR` | `~/.memora` | Directory containing `memora.db`. |
| `MEMORA_DATABASE_PATH` | `None` | Optional explicit SQLite database path overriding `MEMORA_DATA_DIR`. |
| `MEMORA_LOG_LEVEL` | `INFO` | Logging level (logs write to `stderr` so STDIO MCP transport stays clean). |
| `MEMORA_RETENTION_DAYS` | `None` | Optional retention policy value for maintenance workflows. |

## MCP and HTTP transport

| Variable | Default | Description |
| --- | --- | --- |
| `MEMORA_MCP_TRANSPORT` | `stdio` | MCP transport: `stdio` or `http` (`streamable-http`). |
| `MEMORA_AGENT_TOKEN` | `None` | Registered local agent credential bound to STDIO or shared HTTP auth. |
| `MEMORA_HTTP_HOST` | `127.0.0.1` | Bind host for HTTP transport (loopback by default). |
| `MEMORA_HTTP_PORT` | `8765` | Bind port for HTTP transport. |
| `MEMORA_HTTP_AUTH_TOKEN` | `None` | Bearer token required for HTTP transport unless `--agent-tokens-only` is enabled. |
| `MEMORA_CORS_ALLOWED_ORIGINS` | `["http://127.0.0.1:5173"]` | Restrictive CORS origins for the future local dashboard. |

## Retrieval, context, and optional vector search

| Variable | Default | Description |
| --- | --- | --- |
| `MEMORA_VECTOR_BACKEND` | `disabled` | Optional vector backend: `disabled`, `sqlite` (requires an attached local `EmbeddingProvider`), or `sqlite-vec` (optional package). |
| `MEMORA_VECTOR_PROVIDER` | `None` | Optional embedding provider label recorded with vector metadata. |
| `MEMORA_EMBEDDING_MODEL` | `None` | Optional embedding model identifier recorded with vector metadata. |
| `MEMORA_VECTOR_INDEX_VERSION` | `1` | Version string for derived vector index entries; changing it isolates rebuilt vectors. |
| `MEMORA_CONTEXT_DEFAULT_MAX_CHARS` | `8000` | Default character budget for context assembly (`256–64000`). |
| `MEMORA_CONTEXT_DEFAULT_MAX_TOKENS` | `None` | Optional default estimated token budget (`ceil(chars / 4)`, `64–32000`). |

## Honest vector-disabled behavior

Memora does not require any paid API, hosted embedding service, or optional vector
dependency. When `MEMORA_VECTOR_BACKEND=disabled` (the default) or when a configured
backend lacks its provider or package, `memora status`, `memora doctor`,
`memora://status`, `search_memory`, and `get_user_context` report vector search as
unavailable and never pretend semantic retrieval executed.
