import sqlite3
from dataclasses import dataclass
from importlib import resources

from memora.database.connection import Database

LATEST_SCHEMA_VERSION = 6


@dataclass(frozen=True)
class MigrationResult:
    from_version: int
    to_version: int
    applied: bool


def get_schema_version(connection: sqlite3.Connection) -> int:
    return int(connection.execute("PRAGMA user_version").fetchone()[0])


def migrate_database(database: Database) -> MigrationResult:
    connection = database.connect()
    before = get_schema_version(connection)
    try:
        if before == 0:
            schema = resources.files("memora.database").joinpath("schema.sql").read_text("utf-8")
            try:
                connection.executescript(f"BEGIN IMMEDIATE;\n{schema}\nCOMMIT;")
            except Exception:
                if connection.in_transaction:
                    connection.rollback()
                raise

        version = get_schema_version(connection)
        if version > LATEST_SCHEMA_VERSION:
            raise RuntimeError(
                f"Database schema version {version} is newer than supported version "
                f"{LATEST_SCHEMA_VERSION}"
            )
        if version == 1:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute(
                    "ALTER TABLE memory_versions ADD COLUMN snapshot_json "
                    "TEXT NOT NULL DEFAULT '{}'"
                )
                connection.execute(
                    "ALTER TABLE memory_versions ADD COLUMN changed_fields "
                    "TEXT NOT NULL DEFAULT '[]'"
                )
                connection.execute("ALTER TABLE agents ADD COLUMN credential_hash TEXT")
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS memories_status_created_idx "
                    "ON memories(status, created_at)"
                )
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS memories_validity_idx "
                    "ON memories(valid_from, valid_until)"
                )
                connection.execute("PRAGMA user_version = 2")
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            version = 2
        if version == 2:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute(
                    "CREATE TRIGGER IF NOT EXISTS audit_events_no_update "
                    "BEFORE UPDATE ON audit_events BEGIN "
                    "SELECT RAISE(ABORT, 'audit_events are append-only'); END"
                )
                connection.execute(
                    "CREATE TRIGGER IF NOT EXISTS audit_events_no_delete "
                    "BEFORE DELETE ON audit_events BEGIN "
                    "SELECT RAISE(ABORT, 'audit_events are append-only'); END"
                )
                connection.execute("PRAGMA user_version = 3")
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            version = 3
        if version == 3:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute(
                    "CREATE TRIGGER IF NOT EXISTS memory_versions_no_update "
                    "BEFORE UPDATE ON memory_versions BEGIN "
                    "SELECT RAISE(ABORT, 'memory_versions are immutable'); END"
                )
                connection.execute("PRAGMA user_version = 4")
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            version = 4
        if version == 4:
            connection.execute("BEGIN IMMEDIATE")
            try:
                _apply_v5_migration(connection)
                connection.execute("PRAGMA user_version = 5")
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            version = 5
        if version == 5:
            connection.execute("BEGIN IMMEDIATE")
            try:
                _apply_v6_migration(connection)
                connection.execute("PRAGMA user_version = 6")
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        after = get_schema_version(connection)
        return MigrationResult(before, after, before != after)
    finally:
        connection.close()


def _apply_v5_migration(connection: sqlite3.Connection) -> None:
    """Add scoped entities, directed/undirected relationships, supersede links, and conflicts."""
    # Rebuild entities with scope columns so permissions are enforced in SQL without leakage.
    connection.execute(
        "CREATE TABLE entities_v5 ("
        "id TEXT PRIMARY KEY, "
        "name TEXT NOT NULL, "
        "entity_type TEXT NOT NULL, "
        "canonical_name TEXT NOT NULL, "
        "scope TEXT NOT NULL CHECK (scope IN ('personal', 'project', 'session')), "
        "scope_id TEXT NOT NULL, "
        "project_id TEXT, "
        "metadata TEXT NOT NULL DEFAULT '{}', "
        "created_by_agent_id TEXT REFERENCES agents(id) ON DELETE SET NULL, "
        "created_at TEXT NOT NULL, "
        "updated_at TEXT NOT NULL, "
        "UNIQUE(scope, scope_id, entity_type, canonical_name)"
        ")"
    )
    connection.execute(
        "INSERT INTO entities_v5 "
        "(id, name, entity_type, canonical_name, scope, scope_id, project_id, "
        "metadata, created_by_agent_id, created_at, updated_at) "
        "SELECT id, name, entity_type, canonical_name, 'personal', 'legacy', NULL, "
        "metadata, NULL, created_at, updated_at FROM entities"
    )
    connection.execute("DROP TABLE entities")
    connection.execute("ALTER TABLE entities_v5 RENAME TO entities")
    connection.execute("CREATE INDEX IF NOT EXISTS entities_scope_idx ON entities(scope, scope_id)")
    connection.execute(
        "CREATE INDEX IF NOT EXISTS entities_type_idx ON entities(entity_type, canonical_name)"
    )
    connection.execute("CREATE INDEX IF NOT EXISTS entities_project_idx ON entities(project_id)")

    # Enhance relationships with directed flag, updated_at, uniqueness, and type index.
    rel_columns = {row["name"] for row in connection.execute("PRAGMA table_info(relationships)")}
    if "directed" not in rel_columns:
        connection.execute(
            "ALTER TABLE relationships ADD COLUMN directed INTEGER NOT NULL DEFAULT 1 "
            "CHECK (directed IN (0, 1))"
        )
    if "updated_at" not in rel_columns:
        connection.execute("ALTER TABLE relationships ADD COLUMN updated_at TEXT")
        connection.execute(
            "UPDATE relationships SET updated_at = created_at WHERE updated_at IS NULL"
        )
    connection.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS relationships_edge_unique "
        "ON relationships(source_type, source_id, target_type, target_id, "
        "relationship_type, directed)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS relationships_type_idx ON relationships(relationship_type)"
    )

    # Enhance memories with supersede pointer and conflict-scan indexes.
    mem_columns = {row["name"] for row in connection.execute("PRAGMA table_info(memories)")}
    if "superseded_by_memory_id" not in mem_columns:
        connection.execute(
            "ALTER TABLE memories ADD COLUMN superseded_by_memory_id TEXT "
            "REFERENCES memories(id) ON DELETE SET NULL"
        )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS memories_subject_predicate_idx "
        "ON memories(subject, predicate, status)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS memories_superseded_by_idx ON memories(superseded_by_memory_id)"
    )

    # Rebuild conflict_candidates with canonical pair ordering and rich resolution metadata.
    connection.execute(
        "CREATE TABLE conflict_candidates_v5 ("
        "id TEXT PRIMARY KEY, "
        "memory_a_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE, "
        "memory_b_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE, "
        "candidate_type TEXT NOT NULL CHECK (candidate_type IN ('duplicate', 'conflict')), "
        "match_kind TEXT NOT NULL CHECK (match_kind IN "
        "('exact_duplicate', 'near_duplicate', 'subject_attribute_conflict')), "
        "reason TEXT NOT NULL, "
        "similarity REAL NOT NULL CHECK (similarity >= 0.0 AND similarity <= 1.0), "
        "details TEXT NOT NULL DEFAULT '{}', "
        "status TEXT NOT NULL DEFAULT 'open' "
        "CHECK (status IN ('open', 'resolved', 'dismissed')), "
        "resolution TEXT, "
        "resolution_action TEXT CHECK (resolution_action IS NULL OR resolution_action IN ("
        "'keep_both', 'keep_a', 'keep_b', 'supersede_a_with_b', 'supersede_b_with_a', "
        "'archive_a', 'archive_b', 'dismiss')), "
        "winning_memory_id TEXT REFERENCES memories(id) ON DELETE SET NULL, "
        "resolved_by_agent_id TEXT REFERENCES agents(id) ON DELETE SET NULL, "
        "resolved_at TEXT, "
        "created_at TEXT NOT NULL, "
        "updated_at TEXT NOT NULL, "
        "CHECK (memory_a_id < memory_b_id), "
        "UNIQUE(memory_a_id, memory_b_id, candidate_type, match_kind)"
        ")"
    )
    connection.execute(
        "INSERT INTO conflict_candidates_v5 "
        "(id, memory_a_id, memory_b_id, candidate_type, match_kind, reason, similarity, "
        "details, status, resolution, resolution_action, winning_memory_id, "
        "resolved_by_agent_id, resolved_at, created_at, updated_at) "
        "SELECT id, "
        "CASE WHEN memory_a_id < memory_b_id THEN memory_a_id ELSE memory_b_id END, "
        "CASE WHEN memory_a_id < memory_b_id THEN memory_b_id ELSE memory_a_id END, "
        "candidate_type, "
        "CASE "
        "WHEN candidate_type = 'duplicate' AND similarity >= 1.0 THEN 'exact_duplicate' "
        "WHEN candidate_type = 'duplicate' THEN 'near_duplicate' "
        "ELSE 'subject_attribute_conflict' END, "
        "reason, "
        "CASE WHEN similarity < 0.0 THEN 0.0 WHEN similarity > 1.0 THEN 1.0 ELSE similarity END, "
        "'{}', status, resolution, NULL, NULL, resolved_by_agent_id, resolved_at, "
        "created_at, COALESCE(resolved_at, created_at) "
        "FROM conflict_candidates WHERE memory_a_id != memory_b_id"
    )
    connection.execute("DROP TABLE conflict_candidates")
    connection.execute("ALTER TABLE conflict_candidates_v5 RENAME TO conflict_candidates")
    connection.execute(
        "CREATE INDEX IF NOT EXISTS conflict_candidates_status_idx "
        "ON conflict_candidates(status, candidate_type)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS conflict_candidates_a_idx ON conflict_candidates(memory_a_id)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS conflict_candidates_b_idx ON conflict_candidates(memory_b_id)"
    )


def _apply_v6_migration(connection: sqlite3.Connection) -> None:
    """Add optional local vector index metadata and memory embedding storage tables."""
    connection.execute(
        "CREATE TABLE IF NOT EXISTS vector_index_meta ("
        "id INTEGER PRIMARY KEY CHECK (id = 1), "
        "backend TEXT NOT NULL, "
        "provider TEXT, "
        "model TEXT, "
        "index_version TEXT NOT NULL, "
        "dimensions INTEGER CHECK (dimensions IS NULL OR dimensions > 0), "
        "rebuilt_at TEXT, "
        "updated_at TEXT NOT NULL"
        ")"
    )
    connection.execute(
        "CREATE TABLE IF NOT EXISTS memory_embeddings ("
        "memory_id TEXT PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE, "
        "content_hash TEXT NOT NULL, "
        "backend TEXT NOT NULL, "
        "provider TEXT NOT NULL, "
        "model TEXT NOT NULL, "
        "index_version TEXT NOT NULL, "
        "dimensions INTEGER NOT NULL CHECK (dimensions > 0), "
        "vector_blob BLOB NOT NULL, "
        "created_at TEXT NOT NULL, "
        "updated_at TEXT NOT NULL"
        ")"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS memory_embeddings_meta_idx "
        "ON memory_embeddings(backend, model, index_version)"
    )
