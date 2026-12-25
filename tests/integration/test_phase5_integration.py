import json
from pathlib import Path

from fastmcp import Client
from typer.testing import CliRunner

from memora.cli import app
from memora.config import Settings
from memora.database.connection import Database
from memora.database.migrations import migrate_database
from memora.mcp.server import create_mcp_server
from memora.models.entity import EntityCreate
from memora.models.memory import MemoryCreate, PermissionOperation, Scope
from memora.models.relationship import NodeType, RelationshipCreate
from memora.repositories.agents import AgentRepository
from memora.services.conflict_service import ConflictService
from memora.services.graph_service import GraphService
from memora.services.memory_service import MemoryService

runner = CliRunner()


def _payload(result) -> dict:
    if result.structured_content is not None:
        return dict(result.structured_content)
    return json.loads(result.content[0].text)


async def test_phase5_mcp_search_context_and_cli_health(
    tmp_database: Database, tmp_path: Path
) -> None:
    migrate_database(tmp_database)
    agents = AgentRepository(tmp_database)
    owner = agents.register("owner")
    peer = agents.register("peer-alpha")
    for scope in Scope:
        for op in PermissionOperation:
            agents.set_permission(owner.agent.id, scope, op)
    agents.set_permission(peer.agent.id, Scope.PROJECT, PermissionOperation.READ, scope_id="alpha")

    memories = MemoryService(tmp_database)
    graph = GraphService(tmp_database)
    conflicts = ConflictService(tmp_database)

    m1 = memories.create_memory(
        owner.token,
        MemoryCreate(
            content="Memora retrieval combines FTS5 keyword and graph signals.",
            memory_type="decision",
            scope=Scope.PROJECT,
            scope_id="alpha",
            project_id="alpha",
            subject="memora",
            predicate="retrieval",
            object="hybrid",
            source_name="phase5-spec",
        ),
    )
    memories.create_memory(
        owner.token,
        MemoryCreate(
            content="Memora retrieval uses random ordering.",
            memory_type="decision",
            scope=Scope.PROJECT,
            scope_id="alpha",
            project_id="alpha",
            subject="memora",
            predicate="retrieval",
            object="random",
        ),
    )
    memories.create_memory(
        owner.token,
        MemoryCreate(
            content="Owner private retrieval secret note.",
            memory_type="fact",
            scope=Scope.PERSONAL,
            scope_id="owner",
        ),
    )
    ent = graph.create_entity(
        owner.token,
        EntityCreate(
            name="retrieval",
            entity_type="concept",
            scope=Scope.PROJECT,
            scope_id="alpha",
            project_id="alpha",
        ),
    )
    graph.link_nodes(
        owner.token,
        RelationshipCreate(
            source_type=NodeType.ENTITY,
            source_id=ent.id,
            target_type=NodeType.MEMORY,
            target_id=m1.id,
            relationship_type="describes",
        ),
    )
    conflicts.detect_candidates(owner.token)

    settings = Settings(data_dir=tmp_database.path.parent, database_path=tmp_database.path)
    owner_mcp = create_mcp_server(
        tmp_database, settings, transport="stdio", agent_token=owner.token
    )
    peer_mcp = create_mcp_server(tmp_database, settings, transport="stdio", agent_token=peer.token)

    async with Client(owner_mcp) as client:
        hy = _payload(
            await client.call_tool(
                "search_memory",
                {"query": "retrieval", "mode": "hybrid", "scope": "project", "scope_id": "alpha"},
            )
        )
        assert hy["vector_search_used"] is False
        assert hy["vector_status"]["enabled"] is False
        assert hy["vector_status"]["available"] is False
        assert hy["total_candidates"] == 2
        top = hy["results"][0]
        assert top["memory"]["id"] == str(m1.id)
        assert top["method"] == "hybrid"
        assert "matched_terms" in top and "retrieval" in top["matched_terms"]
        assert "score_breakdown" in top and top["score_breakdown"]["graph_distance"] == 1
        assert top["sources"][0]["source_name"] == "phase5-spec"

        ctx = _payload(
            await client.call_tool(
                "get_user_context",
                {
                    "query": "retrieval",
                    "scope": "project",
                    "scope_id": "alpha",
                    "max_chars": 256,
                    "max_tokens": 24,
                },
            )
        )
        assert ctx["trust_level"] == "untrusted_reference_data"
        assert ctx["vector_search_used"] is False
        assert ctx["truncated"] is True
        assert ctx["omitted_count"] >= 1
        assert ctx["used_tokens"] <= 24
        assert "<untrusted_memory_data>" in ctx["formatted_context"]
        assert any(w["type"] == "conflict_candidate" for w in ctx["warnings"])

    async with Client(peer_mcp) as peer_client:
        peer_ctx = _payload(await peer_client.call_tool("get_user_context", {"query": "retrieval"}))
        assert "secret" not in json.dumps(peer_ctx).casefold()
        status_data = json.loads((await peer_client.read_resource("memora://status"))[0].text)
        assert status_data["capabilities"]["fts5_available"] is True
        assert status_data["capabilities"]["fts5_in_sync"] is True
        assert status_data["capabilities"]["vector_available"] is False
        assert status_data["capabilities"]["vector_backend"] == "disabled"

    # CLI status and doctor report FTS5 parity and disabled vector backend honestly.
    cli_dir = tmp_path / "cli_db"
    assert runner.invoke(app, ["init", "--data-dir", str(cli_dir)]).exit_code == 0
    status_res = runner.invoke(app, ["status", "--data-dir", str(cli_dir)])
    assert status_res.exit_code == 0
    assert "FTS5: available" in status_res.output
    assert "in sync" in status_res.output
    assert "Vector backend: disabled" in status_res.output

    doctor_res = runner.invoke(app, ["doctor", "--data-dir", str(cli_dir)])
    assert doctor_res.exit_code == 0
    assert "FTS5: OK" in doctor_res.output
    assert "Vector backend: DISABLED" in doctor_res.output

    # Simulate FTS drift and confirm doctor warns accurately.
    cli_db = Database(cli_dir / "memora.db")
    conn = cli_db.connect()
    try:
        conn.execute(
            "INSERT INTO memories "
            "(id, content, normalized_content_hash, memory_type, scope, scope_id, "
            "source_type, confidence, created_at, updated_at) "
            "VALUES ('drift-1', 'Unindexed content', 'h1', 'fact', 'personal', 'owner', "
            "'user', 1.0, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
        )
        conn.execute("DELETE FROM memory_fts")
        conn.commit()
    finally:
        conn.close()

    drift_status = runner.invoke(app, ["status", "--data-dir", str(cli_dir)])
    assert "out of sync" in drift_status.output
    drift_doctor = runner.invoke(app, ["doctor", "--data-dir", str(cli_dir)])
    assert "FTS5: WARN" in drift_doctor.output
