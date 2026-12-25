# Data model (implemented Phases 1–5)

SQLite is Memora's source of truth. Timestamps are ISO-8601 UTC strings with a
`Z` suffix. The current schema version is 6. Migrations are forward-only and
idempotent; `memora init` upgrades existing Phase 1–4 schemas.

## Tables

- `memories` stores content, type, scope and scope ID, project association,
  source agent/type, confidence, lifecycle status (`active`, `archived`,
  `superseded`, `deleted`), sensitivity, validity (`valid_from`, `valid_until`)
  and expiration (`expires_at`) timestamps, `superseded_by_memory_id` pointer,
  metadata, normalized-content hash, optional `subject`/`predicate`/`object`,
  and timestamps.
- `memory_versions` stores the complete JSON snapshot from immediately before
  each meaningful update or lifecycle transition, the changed field names,
  actor, time, and optional reason. Version rows cannot be updated and are
  removed only when their memory is explicitly forgotten.
- `memory_sources` stores source type, optional source name/reference, import
  time, metadata, and record time. Source records are removed when their memory
  is forgotten.
- `entities` stores scope-aware named concepts (`scope`, `scope_id`, optional
  `project_id`, `entity_type`, `name`, `canonical_name`, `metadata`,
  `created_by_agent_id`, timestamps) unique per
  `(scope, scope_id, entity_type, canonical_name)`. Legacy v4 entity rows, if
  present, are placed in `('personal', 'legacy')` so they fail closed.
- `relationships` stores directed or undirected (`directed IN (0, 1)`) links
  between entities and/or memories with `relationship_type`, `metadata`,
  `created_by_agent_id`, and timestamps. Undirected edges are canonicalized by
  endpoint order and deduplicated by a unique index.
- `conflict_candidates` stores deterministic heuristic duplicate/conflict
  candidate pairs (`memory_a_id < memory_b_id`) with `candidate_type`
  (`duplicate` or `conflict`), `match_kind` (`exact_duplicate`,
  `near_duplicate`, or `subject_attribute_conflict`), explainable `reason`,
  `similarity`, `details`, `status` (`open`, `resolved`, `dismissed`),
  explicit `resolution`, `resolution_action`, `winning_memory_id`,
  `resolved_by_agent_id`, and timestamps.
- `agents` stores stable IDs, descriptive information, active status, and a
  SHA-256 hash of a generated high-entropy local identity credential. The
  credential itself is returned only during local registration.
- `agent_permissions` grants or denies an operation for a scope. A null scope
  ID is an explicit grant over every ID in that scope; an exact-scope denial
  overrides a broader grant.
- `audit_events` records agent registration, permission changes, memory
  lifecycle/CRUD events, entity and relationship events, and conflict
  resolutions. Event details omit raw memory content. Database triggers reject
  updates and deletes, and no foreign key cascades into `audit_events`.
- `memory_fts` is a derived FTS5 index synchronized transactionally by SQLite
  triggers. Only `active` memories are indexed. It can be rebuilt from active
  rows using `memora reindex` or `MemoryService.rebuild_search_index()`.
- `vector_index_meta` (schema v6) stores a singleton metadata row (`backend`,
  `provider`, `model`, `index_version`, `dimensions`, `rebuilt_at`,
  `updated_at`) for an optional local vector index.
- `memory_embeddings` (schema v6) stores optional derived little-endian float32
  vectors keyed by `memory_id` with `ON DELETE CASCADE` so forgetting a memory
  removes its vector immediately. It can be completely rebuilt from active rows
  in `memories` via `VectorBackend.rebuild_from_sqlite()` or
  `RetrievalService.rebuild_vector_index()`.

## Retention, lifecycle, and tombstones

- Expired active memories (`expires_at <= reference_time`) are transitioned to
  `archived` during idempotent `LifecycleService.run_cleanup()` runs, keeping
  their version history and provenance intact while immediately removing them
  from active FTS search.
- Superseded memories retain their content, version snapshot, and a
  `superseded_by_memory_id` pointer alongside a directed `supersedes`
  relationship from the replacement memory.
- Forgetting (`MemoryService.forget_memory`) hard-deletes the memory, version
  history, provenance rows, conflict candidate rows referencing it, and its
  incident relationships, while preserving a minimal append-only audit event
  containing only the memory ID, actor, event type, and timestamp.
- If tombstone rows (`status = 'deleted'`) exist, `run_cleanup()` can purge
  rows older than an explicit cutoff while recording `memory.tombstone_purged`
  audit events.

## Authorization boundary

Memory, graph, lifecycle, and conflict service calls accept an agent
credential, not an asserted agent ID. The credential is resolved to an active
registered agent before operations. Every read/search/list/traversal query
filters scope access in SQLite:

- Entities require `READ` permission in their own scope (and `WRITE`/`UPDATE`/
  `DELETE` for mutations).
- Relationships and conflict candidates require `READ` permission on **both**
  endpoints. Graph traversal skips inaccessible neighbors and edges completely
  and never bridges through an unauthorized node.
- Mutating conflict resolutions (`keep_a`, `keep_b`, `archive_a`, `archive_b`,
  `supersede_*`) require `UPDATE` permission on mutated memories and preserve
  version history snapshots.
