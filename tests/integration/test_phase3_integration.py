from datetime import UTC, datetime, timedelta

from memora.database.connection import Database
from memora.database.migrations import migrate_database
from memora.models.conflict import (
    ConflictDetectionOptions,
    ConflictResolutionRequest,
    ConflictStatus,
    MatchKind,
    ResolutionAction,
)
from memora.models.entity import EntityCreate
from memora.models.memory import MemoryCreate, MemoryStatus, PermissionOperation, Scope
from memora.models.relationship import (
    GraphNodeRef,
    GraphTraversalOptions,
    NodeType,
    RelationshipCreate,
)
from memora.repositories.agents import AgentRepository
from memora.services.conflict_service import ConflictService
from memora.services.graph_service import GraphService
from memora.services.lifecycle_service import LifecycleService
from memora.services.memory_service import MemoryService


def test_phase3_end_to_end_graph_lifecycle_conflicts_and_audit(tmp_database: Database) -> None:
    migrate_database(tmp_database)
    agents = AgentRepository(tmp_database)
    owner = agents.register("owner-agent")
    peer = agents.register("peer-project-agent")

    for scope in Scope:
        for op in PermissionOperation:
            agents.set_permission(owner.agent.id, scope, op)
    agents.set_permission(peer.agent.id, Scope.PROJECT, PermissionOperation.READ, scope_id="memora")

    memories = MemoryService(tmp_database)
    graph = GraphService(tmp_database)
    lifecycle = LifecycleService(tmp_database)
    conflicts = ConflictService(tmp_database)

    # 1. Create scoped project and personal entities + memories.
    proj_entity = graph.create_entity(
        owner.token,
        EntityCreate(
            name="Memora Server",
            entity_type="project",
            scope=Scope.PROJECT,
            scope_id="memora",
            project_id="memora",
        ),
    )
    private_entity = graph.create_entity(
        owner.token,
        EntityCreate(
            name="Private Diary",
            entity_type="notebook",
            scope=Scope.PERSONAL,
            scope_id="user-1",
        ),
    )
    mem_old = memories.create_memory(
        owner.token,
        MemoryCreate(
            content="Memora stores data in JSON files.",
            memory_type="decision",
            scope=Scope.PROJECT,
            scope_id="memora",
            project_id="memora",
            subject="memora",
            predicate="storage",
            object="JSON",
        ),
    )
    mem_new = memories.create_memory(
        owner.token,
        MemoryCreate(
            content="Memora stores data in SQLite with FTS5.",
            memory_type="decision",
            scope=Scope.PROJECT,
            scope_id="memora",
            project_id="memora",
            subject="memora",
            predicate="storage",
            object="SQLite",
        ),
    )
    mem_private = memories.create_memory(
        owner.token,
        MemoryCreate(
            content="Personal weekend travel itinerary.",
            memory_type="event",
            scope=Scope.PERSONAL,
            scope_id="user-1",
        ),
    )
    mem_expiring = memories.create_memory(
        owner.token,
        MemoryCreate(
            content="Temporary CI token reminder.",
            memory_type="note",
            scope=Scope.PROJECT,
            scope_id="memora",
            project_id="memora",
            expires_at=datetime.now(UTC) - timedelta(seconds=10),
        ),
    )

    graph.link_nodes(
        owner.token,
        RelationshipCreate(
            source_type=NodeType.ENTITY,
            source_id=proj_entity.id,
            target_type=NodeType.MEMORY,
            target_id=mem_old.id,
            relationship_type="has_decision",
        ),
    )
    graph.link_nodes(
        owner.token,
        RelationshipCreate(
            source_type=NodeType.ENTITY,
            source_id=proj_entity.id,
            target_type=NodeType.MEMORY,
            target_id=mem_new.id,
            relationship_type="has_decision",
        ),
    )
    graph.link_nodes(
        owner.token,
        RelationshipCreate(
            source_type=NodeType.ENTITY,
            source_id=proj_entity.id,
            target_type=NodeType.ENTITY,
            target_id=private_entity.id,
            relationship_type="authored_with",
        ),
    )
    graph.link_nodes(
        owner.token,
        RelationshipCreate(
            source_type=NodeType.ENTITY,
            source_id=private_entity.id,
            target_type=NodeType.MEMORY,
            target_id=mem_private.id,
            relationship_type="contains",
        ),
    )

    # 2. Peer agent traverses project entity and sees ONLY permitted project memories.
    peer_view = graph.traverse(
        peer.token,
        GraphNodeRef(node_type=NodeType.ENTITY, node_id=proj_entity.id),
        GraphTraversalOptions(max_depth=3),
    )
    assert {n.node_id for n in peer_view.nodes} == {
        proj_entity.id,
        mem_old.id,
        mem_new.id,
    }
    assert private_entity.id not in {n.node_id for n in peer_view.nodes}
    assert mem_private.id not in {n.node_id for n in peer_view.nodes}

    # 3. Conflict detection finds storage conflict without auto-mutating.
    scan = conflicts.detect_candidates(
        owner.token, ConflictDetectionOptions(scope=Scope.PROJECT, scope_id="memora")
    )
    storage_conflict = next(
        c for c in scan.candidates if c.match_kind == MatchKind.SUBJECT_ATTRIBUTE_CONFLICT
    )
    assert memories.get_memory(owner.token, mem_old.id).status == MemoryStatus.ACTIVE
    assert memories.get_memory(owner.token, mem_new.id).status == MemoryStatus.ACTIVE

    # 4. Explicit resolution supersedes mem_old with mem_new and preserves history.
    action = (
        ResolutionAction.SUPERSEDE_A_WITH_B
        if storage_conflict.memory_a_id == mem_old.id
        else ResolutionAction.SUPERSEDE_B_WITH_A
    )
    resolved = conflicts.resolve_candidate(
        owner.token,
        storage_conflict.id,
        ConflictResolutionRequest(action=action, resolution="Confirmed SQLite decision"),
    )
    assert resolved.status == ConflictStatus.RESOLVED
    assert resolved.winning_memory_id == mem_new.id
    assert memories.get_memory(owner.token, mem_old.id).status == MemoryStatus.SUPERSEDED
    assert memories.search_memories(peer.token, "JSON") == []
    assert [r.memory.id for r in memories.search_memories(peer.token, "SQLite")] == [mem_new.id]
    assert len(memories.get_versions(owner.token, mem_old.id)) == 1

    # 5. Lifecycle cleanup archives expired memory without deleting it.
    cleanup = lifecycle.run_cleanup(now=datetime.now(UTC))
    assert cleanup.expired_memory_ids == [mem_expiring.id]
    assert memories.get_memory(owner.token, mem_expiring.id).status == MemoryStatus.ARCHIVED
    assert memories.search_memories(peer.token, "token reminder") == []

    # 6. Forgetting mem_new clears relationships and conflict candidate, keeping audit history.
    memories.forget_memory(owner.token, mem_new.id)
    connection = tmp_database.connect()
    try:
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM conflict_candidates WHERE id = ?", (str(storage_conflict.id),)
            ).fetchone()[0]
            == 0
        )
        audit_types = {
            row["event_type"]
            for row in connection.execute("SELECT event_type FROM audit_events").fetchall()
        }
        assert {
            "entity.created",
            "relationship.created",
            "memory.superseded",
            "memory.expired",
            "conflict.resolved",
            "memory.deleted",
        } <= audit_types
    finally:
        connection.close()
