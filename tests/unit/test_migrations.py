from memora.database.connection import Database
from memora.database.migrations import get_schema_version, migrate_database


def test_fresh_database_migrates(tmp_database: Database) -> None:
    result = migrate_database(tmp_database)
    assert result.applied
    assert result.from_version == 0
    assert result.to_version == 6

    connection = tmp_database.connect()
    try:
        assert get_schema_version(connection) == 6
        tables = {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_schema WHERE type IN ('table', 'view')"
            )
        }
        assert {
            "memories",
            "entities",
            "relationships",
            "agents",
            "memory_fts",
            "conflict_candidates",
            "vector_index_meta",
            "memory_embeddings",
        } <= tables
        agent_columns = {row["name"] for row in connection.execute("PRAGMA table_info(agents)")}
        version_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(memory_versions)")
        }
        entity_columns = {row["name"] for row in connection.execute("PRAGMA table_info(entities)")}
        rel_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(relationships)")
        }
        memory_columns = {row["name"] for row in connection.execute("PRAGMA table_info(memories)")}
        conflict_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(conflict_candidates)")
        }
        assert "credential_hash" in agent_columns
        assert {"snapshot_json", "changed_fields"} <= version_columns
        assert {"scope", "scope_id", "project_id", "created_by_agent_id"} <= entity_columns
        assert {"directed", "updated_at"} <= rel_columns
        assert "superseded_by_memory_id" in memory_columns
        assert {"match_kind", "resolution_action", "winning_memory_id", "details"} <= (
            conflict_columns
        )
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    finally:
        connection.close()


def test_migration_is_safe_to_rerun(tmp_database: Database) -> None:
    first = migrate_database(tmp_database)
    second = migrate_database(tmp_database)
    assert first.applied
    assert not second.applied


def test_migration_upgrades_a_phase_one_database(tmp_database: Database) -> None:
    from importlib import resources

    schema = resources.files("memora.database").joinpath("schema.sql").read_text("utf-8")
    connection = tmp_database.connect()
    try:
        connection.executescript(schema)
        connection.execute("DROP TRIGGER audit_events_no_update")
        connection.execute("DROP TRIGGER audit_events_no_delete")
        connection.execute("DROP TRIGGER memory_versions_no_update")
    finally:
        connection.close()

    result = migrate_database(tmp_database)
    assert result.from_version == 1
    assert result.to_version == 6
    assert result.applied


def test_v2_database_is_upgraded_with_append_only_audit_triggers(
    tmp_database: Database,
) -> None:
    from importlib import resources

    schema = resources.files("memora.database").joinpath("schema.sql").read_text("utf-8")
    connection = tmp_database.connect()
    try:
        connection.executescript(schema)
        connection.execute("DROP TRIGGER audit_events_no_update")
        connection.execute("DROP TRIGGER audit_events_no_delete")
        connection.execute("DROP TRIGGER memory_versions_no_update")
        connection.execute("PRAGMA user_version = 2")
        connection.commit()
    finally:
        connection.close()

    result = migrate_database(tmp_database)
    assert result.from_version == 2
    assert result.to_version == 6
    assert result.applied
    connection = tmp_database.connect()
    try:
        triggers = {
            row["name"]
            for row in connection.execute("SELECT name FROM sqlite_schema WHERE type = 'trigger'")
        }
        assert {
            "audit_events_no_update",
            "audit_events_no_delete",
            "memory_versions_no_update",
        } <= triggers
    finally:
        connection.close()


def test_v4_database_upgrades_legacy_entities_and_conflicts_safely(
    tmp_database: Database,
) -> None:
    import sqlite3
    from importlib import resources

    import pytest

    schema = resources.files("memora.database").joinpath("schema.sql").read_text("utf-8")
    connection = tmp_database.connect()
    try:
        connection.executescript(schema)
        connection.execute(
            "ALTER TABLE memory_versions ADD COLUMN snapshot_json TEXT NOT NULL DEFAULT '{}'"
        )
        connection.execute(
            "ALTER TABLE memory_versions ADD COLUMN changed_fields TEXT NOT NULL DEFAULT '[]'"
        )
        connection.execute("ALTER TABLE agents ADD COLUMN credential_hash TEXT")
        connection.execute(
            "INSERT INTO entities (id, name, entity_type, canonical_name, metadata, "
            "created_at, updated_at) VALUES ('e1', 'SQLite', 'tool', 'sqlite', '{}', "
            "'2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
        )
        connection.execute(
            "INSERT INTO entities (id, name, entity_type, canonical_name, metadata, "
            "created_at, updated_at) VALUES ('e2', 'FTS5', 'tool', 'fts5', '{}', "
            "'2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
        )
        connection.execute(
            "INSERT INTO relationships (id, source_type, source_id, target_type, target_id, "
            "relationship_type, metadata, created_at) "
            "VALUES ('r1', 'entity', 'e1', 'entity', 'e2', 'supports', '{}', "
            "'2026-01-01T00:00:00Z')"
        )
        connection.execute(
            "INSERT INTO memories (id, content, normalized_content_hash, memory_type, scope, "
            "scope_id, source_type, confidence, status, sensitivity, created_at, updated_at, "
            "metadata) VALUES ('m-a', 'Fact A', 'ha', 'fact', 'project', 'p1', 'agent', 1.0, "
            "'active', 'normal', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z', '{}')"
        )
        connection.execute(
            "INSERT INTO memories (id, content, normalized_content_hash, memory_type, scope, "
            "scope_id, source_type, confidence, status, sensitivity, created_at, updated_at, "
            "metadata) VALUES ('m-b', 'Fact B', 'hb', 'fact', 'project', 'p1', 'agent', 1.0, "
            "'active', 'normal', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z', '{}')"
        )
        # Reversed pair order (m-b > m-a) should be canonicalized by v5 migration.
        connection.execute(
            "INSERT INTO conflict_candidates (id, memory_a_id, memory_b_id, candidate_type, "
            "reason, similarity, status, created_at) "
            "VALUES ('c1', 'm-b', 'm-a', 'duplicate', 'legacy dup', 0.9, 'open', "
            "'2026-01-01T00:00:00Z')"
        )
        connection.execute(
            "INSERT INTO audit_events (id, event_type, details, created_at) "
            "VALUES ('a1', 'test.event', '{}', '2026-01-01T00:00:00Z')"
        )
        connection.execute("PRAGMA user_version = 4")
        connection.commit()
    finally:
        connection.close()

    result = migrate_database(tmp_database)
    assert result.from_version == 4
    assert result.to_version == 6
    assert result.applied
    connection = tmp_database.connect()
    try:
        row = connection.execute("SELECT * FROM entities WHERE id = 'e1'").fetchone()
        assert row["scope"] == "personal"
        assert row["scope_id"] == "legacy"

        rel = connection.execute("SELECT * FROM relationships WHERE id = 'r1'").fetchone()
        assert rel["directed"] == 1
        assert rel["updated_at"] == rel["created_at"]

        cand = connection.execute("SELECT * FROM conflict_candidates WHERE id = 'c1'").fetchone()
        assert cand["memory_a_id"] == "m-a"
        assert cand["memory_b_id"] == "m-b"
        assert cand["match_kind"] == "near_duplicate"

        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute("UPDATE audit_events SET event_type = 'tampered' WHERE id = 'a1'")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute("DELETE FROM audit_events WHERE id = 'a1'")
    finally:
        connection.close()


def test_v5_database_upgrades_with_vector_tables(tmp_database: Database) -> None:
    first = migrate_database(tmp_database)
    assert first.to_version == 6

    connection = tmp_database.connect()
    try:
        connection.execute("DROP TABLE memory_embeddings")
        connection.execute("DROP TABLE vector_index_meta")
        connection.execute("PRAGMA user_version = 5")
        connection.commit()
    finally:
        connection.close()

    upgraded = migrate_database(tmp_database)
    assert upgraded.from_version == 5
    assert upgraded.to_version == 6
    assert upgraded.applied

    connection = tmp_database.connect()
    try:
        tables = {
            row["name"]
            for row in connection.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")
        }
        assert {"vector_index_meta", "memory_embeddings"} <= tables
        emb_cols = {
            row["name"] for row in connection.execute("PRAGMA table_info(memory_embeddings)")
        }
        assert {
            "memory_id",
            "content_hash",
            "backend",
            "provider",
            "model",
            "index_version",
            "dimensions",
            "vector_blob",
        } <= emb_cols
    finally:
        connection.close()
