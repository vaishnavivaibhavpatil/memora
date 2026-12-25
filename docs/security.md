# Security

Memora enforces security, least-privilege access control, and untrusted-data boundaries
on the server side across MCP, the local FastAPI management API, and CLI workflows.

## Local-first defaults

- SQLite data resides under `~/.memora/memora.db` (overridable via `MEMORA_DATA_DIR` or
  `MEMORA_DATABASE_PATH`).
- Both HTTP MCP and the FastAPI management API bind strictly to loopback (`127.0.0.1`)
  by default. Non-loopback bindings emit explicit warnings.
- No telemetry, analytics, or external cloud embedding/LLM calls are performed.

## Authentication and identity

- Agents are issued high-entropy local credentials at registration. Only SHA-256 hashes
  are stored in SQLite (`agents.credential_hash`).
- STDIO MCP requires `MEMORA_AGENT_TOKEN` / `--agent-token`.
- HTTP MCP and the FastAPI management API fail closed without explicit auth configuration
  (`MEMORA_HTTP_AUTH_TOKEN` bound to `MEMORA_AGENT_TOKEN`, or `--agent-tokens-only` for
  direct per-agent bearer tokens).
- Spoofed `agent_id` fields in request bodies or tool payloads are never trusted.
- Deactivating an agent (`is_active = 0`) immediately revokes access across all paths.

## Scope and permission enforcement

- Every read, search, list, stats, graph traversal, conflict query, update, delete,
  import, and export enforces explicit SQLite permission predicates (`personal`,
  `project`, `session` × `read`, `write`, `update`, `delete`, `export`).
- Exact-scope denials override broader (`scope_id IS NULL`) grants.
- Relationships and conflict candidates require `READ` on **both** endpoints; traversal
  never bridges through unauthorized nodes.
- Non-admin agents cannot modify agent permissions via `PUT /api/agents/{id}/permissions`,
  see other agents in `GET /api/agents`, or inspect other agents' audit events in
  `GET /api/activity`.

## CORS and secret redaction

- `CORSMiddleware` allows only explicit origins listed in `MEMORA_CORS_ALLOWED_ORIGINS`
  (default `["http://127.0.0.1:5173"]`). Wildcard `"*"` is rejected at startup.
- `GET /api/settings` omits all tokens and returns only boolean configured flags.
- `GET /api/agents` never returns `credential_hash` or tokens.
- `GET /api/activity` defensively redacts secret-like keys, and `audit_events` are
  protected by append-only SQLite triggers.

## Retrieved memory is untrusted data

- Tool responses, API search/detail responses, context packages, and MCP prompts label
  stored memory content as `untrusted_reference_data`.
- Delimiter tags such as `</untrusted_memory_data>` are neutralized before embedding
  retrieved content in prompt-ready context blocks.
