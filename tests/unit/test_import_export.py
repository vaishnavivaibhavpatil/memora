import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from memora.cli import app
from memora.database.connection import Database
from memora.database.migrations import migrate_database
from memora.models.entity import EntityCreate
from memora.models.memory import MemoryCreate, MemoryUpdate, PermissionOperation, Scope
from memora.models.relationship import NodeType, RelationshipCreate
from memora.repositories.agents import AgentRepository
from memora.repositories.permissions import AccessDenied
from memora.services.graph_service import GraphService
from memora.services.import_export import (
    CollisionStrategy,
    ExportOptions,
    ExportService,
    ImportCollisionError,
    ImportOptions,
    ImportService,
)
from memora.services.memory_service import MemoryService

runner = CliRunner()


def _init_agent_db(path: Path):
    db = Database(path)
    migrate_database(db)
    agents = AgentRepository(db)
    owner = agents.register("owner")
    for scope in Scope:
        for op in PermissionOperation:
            agents.set_permission(owner.agent.id, scope, op)
    return db, agents, owner


def test_export_import_roundtrip_dry_run_and_collision_handling(tmp_path: Path) -> None:
    src_db, _src_agents, src_owner = _init_agent_db(tmp_path / "src.db")
    dst_db, dst_agents, dst_owner = _init_agent_db(tmp_path / "dst.db")

    src_mem_svc = MemoryService(src_db)
    src_graph_svc = GraphService(src_db)

    mem = src_mem_svc.create_memory(
        src_owner.token,
        MemoryCreate(
            content="Memora exports portable versioned JSON.",
            memory_type="fact",
            scope=Scope.PROJECT,
            scope_id="alpha",
            project_id="alpha",
            source_name="docs",
        ),
    )
    src_mem_svc.update_memory(
        src_owner.token,
        mem.id,
        MemoryUpdate(
            content="Memora exports and imports portable versioned JSON.",
            change_reason="Include import",
        ),
    )
    ent = src_graph_svc.create_entity(
        src_owner.token,
        EntityCreate(
            name="JSON",
            entity_type="format",
            scope=Scope.PROJECT,
            scope_id="alpha",
            project_id="alpha",
        ),
    )
    rel, _ = src_graph_svc.link_nodes(
        src_owner.token,
        RelationshipCreate(
            source_type=NodeType.ENTITY,
            source_id=ent.id,
            target_type=NodeType.MEMORY,
            target_id=mem.id,
            relationship_type="describes",
        ),
    )

    bundle = ExportService(src_db).export_authorized(
        src_owner.token,
        ExportOptions(include_history=True),
    )
    assert bundle.schema_version == "1.0"
    assert len(bundle.memories) == 1
    assert len(bundle.memories[0].versions) == 1
    assert len(bundle.entities) == 1
    assert len(bundle.relationships) == 1

    importer = ImportService(dst_db)

    # 1. Dry-run previews accurately without modifying destination SQLite.
    preview = importer.import_bundle(dst_owner.token, bundle, ImportOptions(dry_run=True))
    assert preview.dry_run is True
    assert preview.memories_created == 1
    assert preview.entities_created == 1
    assert preview.relationships_created == 1
    conn = dst_db.connect()
    try:
        assert conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 0
    finally:
        conn.close()

    # 2. Commit imports all records, history, provenance, and indexes FTS5.
    committed = importer.import_bundle(dst_owner.token, bundle, ImportOptions(dry_run=False))
    assert committed.memories_created == 1
    assert committed.entities_created == 1
    assert committed.relationships_created == 1
    assert committed.collisions == []

    dst_mem_svc = MemoryService(dst_db)
    imported_mem = dst_mem_svc.get_memory(dst_owner.token, mem.id)
    assert imported_mem.content == "Memora exports and imports portable versioned JSON."
    assert len(dst_mem_svc.get_versions(dst_owner.token, mem.id)) == 1
    assert dst_mem_svc.get_sources(dst_owner.token, mem.id)[0].source_name == "docs"
    assert GraphService(dst_db).get_relationship(dst_owner.token, rel.id).id == rel.id
    hits = dst_mem_svc.search_memories(dst_owner.token, "portable")
    assert [h.memory.id for h in hits] == [mem.id]

    # 3. Re-import with SKIP detects collisions without overwriting.
    skipped = importer.import_bundle(
        dst_owner.token,
        bundle,
        ImportOptions(collision_strategy=CollisionStrategy.SKIP),
    )
    assert skipped.memories_created == 0
    assert skipped.memories_skipped == 1
    assert skipped.entities_skipped == 1
    assert skipped.relationships_skipped == 1
    assert len(skipped.collisions) == 3

    # 4. Re-import with FAIL raises ImportCollisionError and rolls back atomically.
    with pytest.raises(ImportCollisionError, match="collision"):
        importer.import_bundle(
            dst_owner.token,
            bundle,
            ImportOptions(collision_strategy=CollisionStrategy.FAIL),
        )

    # 5. Unsupported schema_version and malformed JSON rejected before writes.
    with pytest.raises(ValueError, match="Unsupported import schema_version"):
        importer.import_bundle(dst_owner.token, '{"schema_version": "9.9"}')
    with pytest.raises(ValueError, match="Invalid import JSON"):
        importer.import_bundle(dst_owner.token, "{not-json")

    # 6. Scoped peer without write permission in alpha cannot import alpha memory.
    peer = dst_agents.register("read-only")
    dst_agents.set_permission(
        peer.agent.id, Scope.PROJECT, PermissionOperation.READ, scope_id="alpha"
    )
    with pytest.raises(AccessDenied):
        importer.import_bundle(peer.token, bundle)

    # 7. CLI export & import --dry-run roundtrip against a third DB.
    export_file = tmp_path / "export.json"
    exp_res = runner.invoke(
        app,
        [
            "export",
            "--data-dir",
            str(tmp_path),
            "--agent-token",
            src_owner.token,
            "--include-history",
            "--output",
            str(export_file),
        ],
    )
    # Use explicit database name check by initializing a subdir
    cli_src = tmp_path / "cli_src"
    cli_dst = tmp_path / "cli_dst"
    assert runner.invoke(app, ["init", "--data-dir", str(cli_src)]).exit_code == 0
    assert runner.invoke(app, ["init", "--data-dir", str(cli_dst)]).exit_code == 0
    cli_src_agents = AgentRepository(Database(cli_src / "memora.db"))
    cli_src_owner = cli_src_agents.register("cli-owner")
    for scope in Scope:
        for op in PermissionOperation:
            cli_src_agents.set_permission(cli_src_owner.agent.id, scope, op)
    MemoryService(Database(cli_src / "memora.db")).create_memory(
        cli_src_owner.token,
        MemoryCreate(
            content="CLI export item", memory_type="fact", scope=Scope.PERSONAL, scope_id="u1"
        ),
    )
    cli_dst_agents = AgentRepository(Database(cli_dst / "memora.db"))
    cli_dst_owner = cli_dst_agents.register("cli-dst-owner")
    for scope in Scope:
        for op in PermissionOperation:
            cli_dst_agents.set_permission(cli_dst_owner.agent.id, scope, op)

    assert exp_res.exit_code == 1  # tmp_path itself has no memora.db

    exp_ok = runner.invoke(
        app,
        [
            "export",
            "--data-dir",
            str(cli_src),
            "--agent-token",
            cli_src_owner.token,
            "--output",
            str(export_file),
        ],
    )
    assert exp_ok.exit_code == 0, exp_ok.output
    parsed_export = json.loads(export_file.read_text("utf-8"))
    assert parsed_export["schema_version"] == "1.0"

    imp_dry = runner.invoke(
        app,
        [
            "import",
            "--data-dir",
            str(cli_dst),
            "--agent-token",
            cli_dst_owner.token,
            "--input",
            str(export_file),
            "--dry-run",
        ],
    )
    assert imp_dry.exit_code == 0, imp_dry.output
    assert "Dry-run preview" in imp_dry.output
    assert "1 memories created" in imp_dry.output

    imp_real = runner.invoke(
        app,
        [
            "import",
            "--data-dir",
            str(cli_dst),
            "--agent-token",
            cli_dst_owner.token,
            "--input",
            str(export_file),
        ],
    )
    assert imp_real.exit_code == 0, imp_real.output
    assert "Imported (schema 1.0): 1 memories created" in imp_real.output

    # Audit events omit raw memory content.
    conn = dst_db.connect()
    try:
        rows = conn.execute(
            "SELECT details FROM audit_events "
            "WHERE event_type IN ('memory.imported', 'memory.exported')"
        ).fetchall()
        serialized = json.dumps([dict(r) for r in rows])
        assert "portable versioned JSON" not in serialized
    finally:
        conn.close()
