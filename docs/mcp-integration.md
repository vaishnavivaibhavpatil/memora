# MCP Integration

Memora exposes a FastMCP server over **STDIO** (default local transport, logs on `stderr`)
and optional authenticated **Streamable HTTP** (`127.0.0.1` loopback by default).

## Client Configuration Examples

First initialize the database (`uv run memora init`) and register a local agent credential
via `AgentRepository.register(...)`, granting least-privilege scopes before starting the
server.

### Claude Desktop (`claude_desktop_config.json`)

```json
{
  "mcpServers": {
    "memora": {
      "command": "uv",
      "args": ["run", "--directory", "/absolute/path/to/memora", "memora", "serve"],
      "env": {
        "MEMORA_AGENT_TOKEN": "your-registered-agent-token",
        "MEMORA_DATA_DIR": "/absolute/path/to/.memora"
      }
    }
  }
}
```

### Cursor (`.cursor/mcp.json`)

```json
{
  "mcpServers": {
    "memora": {
      "command": "uv",
      "args": ["run", "--directory", "/absolute/path/to/memora", "memora", "serve"],
      "env": {
        "MEMORA_AGENT_TOKEN": "your-registered-agent-token",
        "MEMORA_DATA_DIR": "/absolute/path/to/.memora"
      }
    }
  }
}
```

### Antigravity (`mcp_config.json`)

```json
{
  "mcpServers": {
    "memora": {
      "command": "uv",
      "args": ["run", "--directory", "/absolute/path/to/memora", "memora", "serve"],
      "env": {
        "MEMORA_AGENT_TOKEN": "your-registered-agent-token",
        "MEMORA_DATA_DIR": "/absolute/path/to/.memora"
      }
    }
  }
}
```

### Authenticated Streamable HTTP Mode

```bash
uv run memora serve \
  --transport http \
  --host 127.0.0.1 \
  --port 8765 \
  --http-auth-token "replace-with-long-random-secret" \
  --agent-token "your-registered-agent-token"
```

Or allow per-agent registered bearer tokens directly with `--agent-tokens-only`:

```bash
uv run memora serve --transport http --host 127.0.0.1 --port 8765 --agent-tokens-only
```

## Available MCP Tools (12)

| Tool | Purpose |
| --- | --- |
| `save_memory` | Create a persistent memory with scope, type, provenance, confidence, and optional temporal fields. |
| `search_memory` | Search permitted memories (`keyword`, `graph`, `semantic`, or `hybrid`) with score breakdowns and honest vector availability reporting. |
| `get_memory` | Fetch a single permitted memory by UUID, optionally including sources and version history. |
| `update_memory` | Partially update a memory while storing an immutable prior-version snapshot and updating FTS5. |
| `forget_memory` | Explicitly delete a memory, remove it from active search indexes, and drop incident edges. |
| `link_concepts` | Create a directed or undirected relationship between two accessible entities/memories. |
| `get_related_memories` | Traverse explicit relationships within permitted scopes. |
| `get_user_context` | Assemble a bounded, untrusted-data-framed context package with provenance, relationships, conflict/staleness warnings, and budget truncation info. |
| `list_memories` | List permitted memories with filters and pagination. |
| `resolve_conflict` | Explicitly resolve an open heuristic conflict/duplicate candidate with audit trail and preserved history. |
| `memory_feedback` | Record usefulness feedback (`useful: true/false`) used in deterministic retrieval ranking. |
| `export_memories` | Export authorized records (requiring both `READ` and `EXPORT`) as versioned JSON (`1.0`). |

## Read-Only Resources

- `memora://status` — Schema version, transport, caller's accessible active memory count, FTS5 parity, and optional vector availability.
- `memora://caller/scopes` — Authenticated agent metadata (no credentials) and permission grants.
- `memora://memories/{memory_id}` — Permitted memory detail with provenance, marked as `untrusted_reference_data`.
- `memora://entities/{entity_id}` — Permitted entity detail, marked as `untrusted_reference_data`.

## Prompts

- `grounded_memory_context` — Wraps matching permitted memories inside `<untrusted_memory_data>` with delimiter tag neutralization.
- `review_conflict_candidate` — Formats an accessible heuristic candidate pair for explicit human/agent review inside `<untrusted_memory_data>`.
