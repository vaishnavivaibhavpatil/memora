# Architecture

Memora is a local-first, provider-independent persistent memory server built around
SQLite as the single source of truth.

## Component boundaries

```text
MCP Server (STDIO / Streamable HTTP) | FastAPI Management API | CLI (Typer)
                  \                             |                  /
                   v                            v                 v
              Domain Services (transport-independent)
  - MemoryService        - RetrievalService     - ContextService
  - GraphService         - ConflictService      - LifecycleService
  - ExportService        - ImportService        - Permissions helpers
                  |
                  v
         Modular Search Stack (src/memora/search/)
  - base.py      Protocols & typed DTOs
  - keyword.py   SQLite FTS5 keyword retriever + health/parity checks
  - vector.py    Optional replaceable local vector backend interface
  - ranking.py   Deterministic, explainable scoring & decay
                  |
                  v
            Repositories & Security
  - AgentRepository / IdentityResolver / TokenVerifier
  - MemoryRepository / EntityRepository / RelationshipRepository
  - Append-only audit_events
                  |
                  v
        SQLite (source of truth, schema v6)
  - memories, memory_versions, memory_sources, entities, relationships
  - conflict_candidates, feedback, agents, agent_permissions, audit_events
  - memory_fts (derived FTS5 index)
  - vector_index_meta, memory_embeddings (optional derived vector index)
```

## Retrieval flow (Phase 5)

1. **Identity and authorization first:** Every retrieval call validates the caller's
   credential and injects SQLite scope/permission predicates *before* any candidate is
   scored, enriched, or returned. Ranking signals (recency, confidence, feedback,
   vector similarity) can never bypass access control.
2. **Retrieval modes:**
   - `keyword`: SQLite FTS5 `MATCH` with `bm25(memory_fts)` for active memories (and
     explicit permission-filtered SQLite term matching when querying non-active statuses).
   - `graph`: Permission-filtered entity lookup and bounded BFS traversal (`max_depth`)
     tracking minimum hop distance.
   - `semantic`: Optional vector similarity via a replaceable `VectorBackend` and
     `EmbeddingProvider`. Disabled by default; never pretends to run when unavailable.
   - `hybrid`: Fuses all available signals deterministically.
3. **Deterministic ranking (`src/memora/search/ranking.py`):**
   - Text relevance (normalized FTS5 BM25: `m / (1 + m)` for `m = max(0, -bm25)`).
   - Graph relevance (`1 / hop_distance`).
   - Optional semantic relevance (cosine similarity mapped to `[0, 1]`).
   - Recency half-life decay: `0.5 ** (age_days / half_life_days)` (default 30 days).
   - Confidence (`0.0–1.0`).
   - Scope/project filter alignment (`0.5–1.0`).
   - Laplace-smoothed feedback adjustment from the `feedback` table:
     `(useful - not_useful) / (useful + not_useful + smoothing)` (default smoothing `2.0`).
   - Temporal validity multiplier (`1.0` valid active, `0.35` expired/outside window,
     `0.25` non-active).
   - Active positive signal weights re-normalize automatically when optional signals
     such as semantic search are disabled.
   - Ties break deterministically by `(-score, -updated_at, memory_id)`.
4. **Bounded context assembly (`ContextService`):**
   - Packs highest-ranked permitted memories within `max_chars` and optional
     `max_tokens` (deterministic estimate: `ceil(len(content) / 4)`).
   - Reports `truncated`, `omitted_count`, `total_candidates`, provenance sources,
     ranking explanations, and related graph entities/relationships.
   - Emits explicit warnings for heuristic conflict candidates, superseded records,
     temporal validity issues, staleness (`updated_at >= stale_after_days`),
     unavailable semantic backends, and budget truncation.
   - **Untrusted data boundary:** All stored memory text is labeled
     `untrusted_reference_data` and wrapped inside `<untrusted_memory_data>` with
     delimiter tag neutralization so stored content cannot impersonate executable
     instructions or break out of the wrapper.
