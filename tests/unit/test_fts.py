from memora.database.connection import Database
from memora.database.migrations import migrate_database


def test_fts_table_exists(tmp_database: Database) -> None:
    migrate_database(tmp_database)
    connection = tmp_database.connect()
    try:
        connection.execute(
            "INSERT INTO memories "
            "(id, content, normalized_content_hash, memory_type, scope, scope_id, "
            "source_type, confidence, created_at, updated_at) "
            "VALUES ('m1', 'Python 3.12 release', 'hash', 'fact', 'personal', 'me', "
            "'user', 0.9, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
        )
        connection.commit()
        row = connection.execute(
            "SELECT memory_id FROM memory_fts WHERE memory_fts MATCH 'Python'"
        ).fetchone()
        assert row["memory_id"] == "m1"
    finally:
        connection.close()
