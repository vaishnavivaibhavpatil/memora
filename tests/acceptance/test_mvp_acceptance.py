"""End-to-end automated MVP acceptance scenario from BUILD.md Section 15."""

import json
from pathlib import Path

from memora.config import Settings
from memora.database.connection import Database
from memora.database.migrations import migrate_database
from memora.models.conflict import ConflictResolutionRequest, ResolutionAction
from memora.models.entity import EntityCreate
from memora.models.memory import MemoryCreate, MemoryUpdate, PermissionOperation, Scope
from memora.models.relationship import (
    GraphNodeRef,
    GraphTraversalOptions,
    NodeType,
    RelationshipCreate,
)
from memora.repositories.agents import AgentRepository
from memora.search.base import RetrievalMode, RetrievalQuery
from memora.search.vector import SQLiteVectorBackend
from memora.services.conflict_service import ConflictService
from memora.services.graph_service import GraphService
from memora.services.import_export import ExportOptions, ExportService, ImportService
from memora.services.memory_service import MemoryService
from memora.services.retrieval_service import RetrievalService


class LocalTestEmbedder:
    """Deterministic local test embedding provider (no network or API keys)."""

    provider_name = "acceptance-local"
    model_name = "acceptance-v1"
    dimensions = 3

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            low = text.casefold()
            vectors.append(
                [
                    1.0 if "sqlite" in low else 0.0,
                    1.0 if "postgres" in low else 0.0,
                    1.0 if "personal" in low or "diary" in low else 0.0,
                ]
            )
        return vectors


def test_full_mvp_end_to_end_acceptance_scenario(tmp_path: Path) -> None:
    # 1. Initialize a fresh Memora database.
    db_a = Database(tmp_path / "primary.db")
    db_b = Database(tmp_path / "secondary.db")
    mig = migrate_database(db_a)
    assert mig.applied
    migrate_database(db_b)

    agents = AgentRepository(db_a)
    memories = MemoryService(db_a)
    graph = GraphService(db_a)
    conflicts = ConflictService(db_a)
    exporter = ExportService(db_a)

    embedder = LocalTestEmbedder()
    vector_backend = SQLiteVectorBackend(db_a, embedder, index_version="1")
    retrieval = RetrievalService(
        db_a,
        Settings(vector_backend="sqlite", embedding_model=embedder.model_name),
        vector_backend=vector_backend,
    )

    # 2. Register two agents with different permissions.
    agent_a = agents.register("agent-a", "Primary owner agent")
    agent_b = agents.register("agent-b", "Project alpha reader")
    for scope in Scope:
        for op in PermissionOperation:
            agents.set_permission(agent_a.agent.id, scope, op)
    agents.set_permission(
        agent_b.agent.id, Scope.PROJECT, PermissionOperation.READ, scope_id="alpha"
    )

    # 3. Agent A saves a personal memory and a project memory.
    personal_mem = memories.create_memory(
        agent_a.token,
        MemoryCreate(
            content="Personal diary note: keep SQLite backups encrypted.",
            memory_type="fact",
            scope=Scope.PERSONAL,
            scope_id="owner",
            source_name="user-note",
        ),
    )
    project_mem = memories.create_memory(
        agent_a.token,
        MemoryCreate(
            content="Project alpha uses SQLite as the authoritative source of truth.",
            memory_type="decision",
            scope=Scope.PROJECT,
            scope_id="alpha",
            project_id="alpha",
            subject="alpha",
            predicate="primary_db",
            object="SQLite",
            source_name="arch-rfc",
        ),
    )
    # Build optional vector index over active memories.
    assert vector_backend.rebuild_from_sqlite() == 2

    # 4. Agent B searches and receives ONLY the memory it is authorized to access.
    for mode in (
        RetrievalMode.KEYWORD,
        RetrievalMode.SEMANTIC,
        RetrievalMode.HYBRID,
    ):
        res_b = retrieval.retrieve(
            agent_b.token,
            RetrievalQuery(query="SQLite", mode=mode, limit=10),
        )
        assert [r.memory.id for r in res_b.results] == [project_mem.id]
        assert personal_mem.id not in {r.memory.id for r in res_b.results}

    # 5. Agent A updates a memory and the prior version is retained.
    updated_project = memories.update_memory(
        agent_a.token,
        project_mem.id,
        MemoryUpdate(
            content="Project alpha uses SQLite with FTS5 as the authoritative source of truth.",
            change_reason="Document FTS5 keyword index",
        ),
    )
    assert "FTS5" in updated_project.content
    versions = memories.get_versions(agent_a.token, project_mem.id)
    assert len(versions) == 1
    assert "FTS5" not in versions[0].snapshot.content

    # 6. Create a related entity and graph relationship and retrieve via traversal.
    sqlite_ent = graph.create_entity(
        agent_a.token,
        EntityCreate(
            name="SQLite",
            entity_type="tool",
            scope=Scope.PROJECT,
            scope_id="alpha",
            project_id="alpha",
        ),
    )
    graph.link_nodes(
        agent_a.token,
        RelationshipCreate(
            source_type=NodeType.ENTITY,
            source_id=sqlite_ent.id,
            target_type=NodeType.MEMORY,
            target_id=project_mem.id,
            relationship_type="evidenced_by",
        ),
    )
    traversal = graph.traverse(
        agent_b.token,
        GraphNodeRef(node_type=NodeType.ENTITY, node_id=sqlite_ent.id),
        GraphTraversalOptions(max_depth=2),
    )
    assert {n.node_id for n in traversal.nodes} == {sqlite_ent.id, project_mem.id}

    # 7. Detect a duplicate/conflict candidate without automatic destructive merging, then resolve.
    conflicting_mem = memories.create_memory(
        agent_a.token,
        MemoryCreate(
            content="Project alpha uses Postgres as the primary database.",
            memory_type="decision",
            scope=Scope.PROJECT,
            scope_id="alpha",
            project_id="alpha",
            subject="alpha",
            predicate="primary_db",
            object="Postgres",
        ),
    )
    scan = conflicts.detect_candidates(agent_a.token)
    assert len(scan.candidates) == 1
    cand = scan.candidates[0]
    assert cand.status.value == "open"
    # Both memories are still active (no silent auto-merge or deletion!).
    assert memories.get_memory(agent_a.token, project_mem.id).status.value == "active"
    assert memories.get_memory(agent_a.token, conflicting_mem.id).status.value == "active"

    resolve_action = (
        ResolutionAction.SUPERSEDE_B_WITH_A
        if cand.memory_a_id == project_mem.id
        else ResolutionAction.SUPERSEDE_A_WITH_B
    )
    resolved = conflicts.resolve_candidate(
        agent_a.token,
        cand.id,
        ConflictResolutionRequest(
            action=resolve_action,
            resolution="Confirmed SQLite is the single source of truth.",
        ),
    )
    assert resolved.status.value == "resolved"
    assert resolved.winning_memory_id == project_mem.id

    # 8. Export memory bundle and import into a second temporary database.
    bundle = exporter.export_authorized(
        agent_a.token,
        ExportOptions(scope=Scope.PROJECT, scope_id="alpha", include_history=True),
    )
    assert bundle.schema_version == "1.0"
    assert len(bundle.memories) == 1

    agents_b = AgentRepository(db_b)
    importer_owner = agents_b.register("db-b-owner")
    for scope in Scope:
        for op in PermissionOperation:
            agents_b.set_permission(importer_owner.agent.id, scope, op)

    report = ImportService(db_b).import_bundle(importer_owner.token, bundle)
    assert report.memories_created == 1
    assert report.entities_created == 1
    assert report.relationships_created == 1
    assert MemoryService(db_b).get_memory(importer_owner.token, project_mem.id).id == project_mem.id

    # 9. Forget memory and verify it cannot be retrieved via keyword, graph, OR vector search.
    assert vector_backend.rebuild_from_sqlite() == 2  # personal_mem + project_mem active
    memories.forget_memory(agent_a.token, project_mem.id)

    for mode in (
        RetrievalMode.KEYWORD,
        RetrievalMode.GRAPH,
        RetrievalMode.SEMANTIC,
        RetrievalMode.HYBRID,
    ):
        after = retrieval.retrieve(
            agent_a.token,
            RetrievalQuery(query="SQLite", mode=mode, max_depth=2, limit=20),
        )
        assert project_mem.id not in {r.memory.id for r in after.results}

    # 10. Audit history contains relevant operations without secrets or raw content.
    conn = db_a.connect()
    try:
        rows = conn.execute("SELECT event_type, details FROM audit_events").fetchall()
        event_types = {str(r["event_type"]) for r in rows}
        assert {
            "agent.registered",
            "agent.permission_granted",
            "memory.created",
            "memory.updated",
            "memory.deleted",
            "memory.exported",
            "entity.created",
            "conflict.resolved",
        } <= event_types
        serialized = json.dumps([dict(r) for r in rows])
        assert agent_a.token not in serialized
        assert agent_b.token not in serialized
        assert "diary note" not in serialized
        assert "authoritative source of truth" not in serialized
    finally:
        conn.close()
