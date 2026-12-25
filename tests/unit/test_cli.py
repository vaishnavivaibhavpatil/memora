from typer.testing import CliRunner

from memora.cli import app
from memora.database.connection import Database
from memora.database.migrations import LATEST_SCHEMA_VERSION, get_schema_version

runner = CliRunner()


def test_phase_one_cli_init_status_and_doctor_regression(tmp_path) -> None:
    init_result = runner.invoke(app, ["init", "--data-dir", str(tmp_path)])
    assert init_result.exit_code == 0, init_result.output

    status_result = runner.invoke(app, ["status", "--data-dir", str(tmp_path)])
    assert status_result.exit_code == 0, status_result.output
    assert f"Schema version: {LATEST_SCHEMA_VERSION}" in status_result.output
    assert "FTS5: available" in status_result.output

    doctor_result = runner.invoke(app, ["doctor", "--data-dir", str(tmp_path)])
    assert doctor_result.exit_code == 0, doctor_result.output
    assert "Database integrity: OK" in doctor_result.output

    connection = Database(tmp_path / "memora.db").connect()
    try:
        assert get_schema_version(connection) == LATEST_SCHEMA_VERSION
    finally:
        connection.close()


def test_phase_one_status_returns_failure_before_init(tmp_path) -> None:
    result = runner.invoke(app, ["status", "--data-dir", str(tmp_path)])
    assert result.exit_code == 1
    assert "not initialized" in result.output


def test_reindex_cli_rebuilds_real_fts_rows(tmp_path) -> None:
    init_result = runner.invoke(app, ["init", "--data-dir", str(tmp_path)])
    assert init_result.exit_code == 0, init_result.output

    database = Database(tmp_path / "memora.db")
    connection = database.connect()
    try:
        connection.execute(
            "INSERT INTO memories "
            "(id, content, normalized_content_hash, memory_type, scope, scope_id, "
            "source_type, confidence, created_at, updated_at) "
            "VALUES ('cli-memory', 'Reindex persisted content', 'hash', 'fact', "
            "'personal', 'owner', 'user', 1.0, '2026-01-01T00:00:00Z', "
            "'2026-01-01T00:00:00Z')"
        )
        connection.execute("DELETE FROM memory_fts")
        connection.commit()
    finally:
        connection.close()

    result = runner.invoke(app, ["reindex", "--data-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "with 1 active memories" in result.output

    connection = database.connect()
    try:
        indexed = connection.execute(
            "SELECT memory_id FROM memory_fts WHERE memory_fts MATCH 'persisted'"
        ).fetchone()
        assert indexed["memory_id"] == "cli-memory"
    finally:
        connection.close()
