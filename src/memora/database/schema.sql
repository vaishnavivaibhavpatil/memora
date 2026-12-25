PRAGMA foreign_keys = ON;
PRAGMA user_version = 1;

CREATE TABLE IF NOT EXISTS agents (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT,
    identity_type TEXT NOT NULL DEFAULT 'local',
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_permissions (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    scope TEXT NOT NULL CHECK (scope IN ('personal', 'project', 'session')),
    scope_id TEXT,
    operation TEXT NOT NULL CHECK (operation IN ('read', 'write', 'update', 'delete', 'export')),
    granted INTEGER NOT NULL DEFAULT 1 CHECK (granted IN (0, 1)),
    created_at TEXT NOT NULL,
    UNIQUE(agent_id, scope, scope_id, operation)
);

CREATE TABLE IF NOT EXISTS memories (
    id TEXT PRIMARY KEY,
    content TEXT NOT NULL,
    normalized_content_hash TEXT NOT NULL,
    memory_type TEXT NOT NULL,
    scope TEXT NOT NULL CHECK (scope IN ('personal', 'project', 'session')),
    scope_id TEXT NOT NULL,
    project_id TEXT,
    source_agent_id TEXT REFERENCES agents(id) ON DELETE SET NULL,
    source_type TEXT NOT NULL CHECK (source_type IN ('user', 'agent', 'import', 'system')),
    confidence REAL NOT NULL CHECK (confidence >= 0.0 AND confidence <= 1.0),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'archived', 'superseded', 'deleted')),
    sensitivity TEXT NOT NULL DEFAULT 'normal',
    valid_from TEXT,
    valid_until TEXT,
    expires_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{}',
    subject TEXT,
    predicate TEXT,
    object TEXT,
    idempotency_key TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS memories_idempotency_key_unique
    ON memories(idempotency_key) WHERE idempotency_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS memories_scope_idx ON memories(scope, scope_id, status);
CREATE INDEX IF NOT EXISTS memories_project_idx ON memories(project_id, status);
CREATE INDEX IF NOT EXISTS memories_type_idx ON memories(memory_type, status);
CREATE INDEX IF NOT EXISTS memories_hash_idx ON memories(normalized_content_hash, status);
CREATE INDEX IF NOT EXISTS memories_expiry_idx ON memories(expires_at);
CREATE INDEX IF NOT EXISTS memories_timestamps_idx ON memories(created_at, updated_at);

CREATE TABLE IF NOT EXISTS memory_versions (
    id TEXT PRIMARY KEY,
    memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    content TEXT NOT NULL,
    memory_type TEXT,
    scope TEXT,
    scope_id TEXT,
    confidence REAL,
    sensitivity TEXT,
    valid_from TEXT,
    valid_until TEXT,
    expires_at TEXT,
    metadata TEXT,
    changed_by_agent_id TEXT REFERENCES agents(id) ON DELETE SET NULL,
    changed_at TEXT NOT NULL,
    change_reason TEXT,
    UNIQUE(memory_id, version)
);

CREATE TRIGGER IF NOT EXISTS memory_versions_no_update
BEFORE UPDATE ON memory_versions
BEGIN
    SELECT RAISE(ABORT, 'memory_versions are immutable');
END;

CREATE TABLE IF NOT EXISTS entities (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    canonical_name TEXT NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(entity_type, canonical_name)
);

CREATE TABLE IF NOT EXISTS relationships (
    id TEXT PRIMARY KEY,
    source_type TEXT NOT NULL CHECK (source_type IN ('entity', 'memory')),
    source_id TEXT NOT NULL,
    target_type TEXT NOT NULL CHECK (target_type IN ('entity', 'memory')),
    target_id TEXT NOT NULL,
    relationship_type TEXT NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{}',
    created_by_agent_id TEXT REFERENCES agents(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS relationships_source_idx
    ON relationships(source_type, source_id);
CREATE INDEX IF NOT EXISTS relationships_target_idx
    ON relationships(target_type, target_id);

CREATE TABLE IF NOT EXISTS memory_sources (
    id TEXT PRIMARY KEY,
    memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    source_type TEXT NOT NULL,
    source_name TEXT,
    source_reference TEXT,
    imported_at TEXT,
    metadata TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS feedback (
    id TEXT PRIMARY KEY,
    memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    agent_id TEXT REFERENCES agents(id) ON DELETE SET NULL,
    useful INTEGER NOT NULL CHECK (useful IN (0, 1)),
    reason TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_events (
    id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    actor_agent_id TEXT REFERENCES agents(id) ON DELETE SET NULL,
    memory_id TEXT,
    entity_id TEXT,
    relationship_id TEXT,
    details TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS audit_events_type_idx ON audit_events(event_type, created_at);
CREATE INDEX IF NOT EXISTS audit_events_actor_idx ON audit_events(actor_agent_id, created_at);

CREATE TRIGGER IF NOT EXISTS audit_events_no_update
BEFORE UPDATE ON audit_events
BEGIN
    SELECT RAISE(ABORT, 'audit_events are append-only');
END;

CREATE TRIGGER IF NOT EXISTS audit_events_no_delete
BEFORE DELETE ON audit_events
BEGIN
    SELECT RAISE(ABORT, 'audit_events are append-only');
END;

CREATE TABLE IF NOT EXISTS conflict_candidates (
    id TEXT PRIMARY KEY,
    memory_a_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    memory_b_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    candidate_type TEXT NOT NULL CHECK (candidate_type IN ('duplicate', 'conflict')),
    reason TEXT NOT NULL,
    similarity REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'resolved', 'dismissed')),
    resolution TEXT,
    resolved_by_agent_id TEXT REFERENCES agents(id) ON DELETE SET NULL,
    resolved_at TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(memory_a_id, memory_b_id, candidate_type)
);

CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
    content,
    memory_id UNINDEXED,
    memory_type UNINDEXED,
    scope UNINDEXED,
    scope_id UNINDEXED
);

CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories
WHEN NEW.status = 'active'
BEGIN
    INSERT INTO memory_fts(content, memory_id, memory_type, scope, scope_id)
    VALUES (NEW.content, NEW.id, NEW.memory_type, NEW.scope, NEW.scope_id);
END;

CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories
BEGIN
    DELETE FROM memory_fts WHERE memory_id = OLD.id;
END;

CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE OF content, memory_type,
    scope, scope_id, status ON memories
BEGIN
    DELETE FROM memory_fts WHERE memory_id = OLD.id;
    INSERT INTO memory_fts(content, memory_id, memory_type, scope, scope_id)
    SELECT NEW.content, NEW.id, NEW.memory_type, NEW.scope, NEW.scope_id
    WHERE NEW.status = 'active';
END;
