import json
import uuid

import pytest
from pydantic import ValidationError

from memora.database.connection import Database
from memora.database.migrations import migrate_database
from memora.models.entity import EntityCreate, EntityFilter, EntityUpdate
from memora.models.memory import MemoryCreate, PermissionOperation, Scope
from memora.models.relationship import (
    GraphNodeRef,
    GraphTraversalOptions,
    NodeType,
    RelationshipCreate,
)
from memora.repositories.agents import AgentRepository, InvalidAgentIdentity
from memora.repositories.entities import EntityConflict, EntityNotFound
from memora.repositories.memories import AccessDenied
from memora.repositories.relationships import RelationshipNotFound
from memora.services.graph_service import GraphService
from memora.services.lifecycle_service import LifecycleService
from memora.services.memory_service import MemoryService


def _setup_agent(
    agents: AgentRepository,
    name: str,
    scope: Scope,
    scope_id: str | None,
    operations: tuple[PermissionOperation, ...],
):
    cred = agents.register(name)
    for op in operations:
        agents.set_permission(cred.agent.id, scope, op, scope_id=scope_id)
    return cred


def test_entity_crud_uniqueness_and_audit(authorized_memora) -> None:
    memory_service, _agents, cred = authorized_memora
    graph = GraphService(memory_service.memories.database)

    entity = graph.create_entity(
        cred.token,
        EntityCreate(
            name="SQLite Database",
            entity_type="Tool",
            scope=Scope.PROJECT,
            scope_id="project-alpha",
            project_id="project-alpha",
            metadata={"embedded": True},
        ),
    )
    assert entity.canonical_name == "sqlite database"
    assert entity.entity_type == "tool"
    assert graph.get_entity(cred.token, entity.id) == entity

    with pytest.raises(EntityConflict):
        graph.create_entity(
            cred.token,
            EntityCreate(
                name="  sqlite   database ",
                entity_type="TOOL",
                scope=Scope.PROJECT,
                scope_id="project-alpha",
            ),
        )

    existing, created = graph.get_or_create_entity(
        cred.token,
        EntityCreate(
            name="SQLite Database",
            entity_type="tool",
            scope=Scope.PROJECT,
            scope_id="project-alpha",
        ),
    )
    assert not created
    assert existing.id == entity.id

    updated = graph.update_entity(
        cred.token,
        entity.id,
        EntityUpdate(name="SQLite FTS5", metadata={"embedded": True, "fts": True}),
    )
    assert updated.canonical_name == "sqlite fts5"
    assert updated.metadata == {"embedded": True, "fts": True}

    page = graph.list_entities(
        cred.token,
        EntityFilter(scope=Scope.PROJECT, scope_id="project-alpha", query="FTS"),
    )
    assert page.total == 1
    assert page.items[0].id == entity.id

    graph.delete_entity(cred.token, entity.id)
    with pytest.raises(EntityNotFound):
        graph.get_entity(cred.token, entity.id)

    connection = memory_service.memories.database.connect()
    try:
        events = [
            row["event_type"]
            for row in connection.execute(
                "SELECT event_type FROM audit_events WHERE entity_id = ? ORDER BY created_at ASC",
                (str(entity.id),),
            ).fetchall()
        ]
        assert events == ["entity.created", "entity.updated", "entity.deleted"]
    finally:
        connection.close()


def test_same_entity_name_allowed_in_different_scopes_without_leak(
    tmp_database: Database,
) -> None:
    migrate_database(tmp_database)
    agents = AgentRepository(tmp_database)
    all_ops = tuple(PermissionOperation)
    agent_a = _setup_agent(agents, "agent-a", Scope.PROJECT, "proj-a", all_ops)
    agent_b = _setup_agent(agents, "agent-b", Scope.PROJECT, "proj-b", all_ops)
    graph = GraphService(tmp_database)

    ent_a = graph.create_entity(
        agent_a.token,
        EntityCreate(name="Alice", entity_type="person", scope=Scope.PROJECT, scope_id="proj-a"),
    )
    ent_b = graph.create_entity(
        agent_b.token,
        EntityCreate(name="Alice", entity_type="person", scope=Scope.PROJECT, scope_id="proj-b"),
    )
    assert ent_a.id != ent_b.id
    with pytest.raises(EntityNotFound):
        graph.get_entity(agent_a.token, ent_b.id)
    assert [item.id for item in graph.list_entities(agent_a.token).items] == [ent_a.id]
    assert [item.id for item in graph.list_entities(agent_b.token).items] == [ent_b.id]


def test_entity_like_wildcards_are_escaped(authorized_memora) -> None:
    memory_service, _agents, cred = authorized_memora
    graph = GraphService(memory_service.memories.database)
    exact = graph.create_entity(
        cred.token,
        EntityCreate(name="100%_exact", entity_type="tag", scope=Scope.PROJECT, scope_id="p1"),
    )
    graph.create_entity(
        cred.token,
        EntityCreate(name="1000Xexact", entity_type="tag", scope=Scope.PROJECT, scope_id="p1"),
    )
    page = graph.list_entities(cred.token, EntityFilter(query="100%_"))
    assert [item.id for item in page.items] == [exact.id]


def test_directed_and_undirected_relationships_and_validation(authorized_memora) -> None:
    memory_service, _agents, cred = authorized_memora
    graph = GraphService(memory_service.memories.database)

    ent_a = graph.create_entity(
        cred.token,
        EntityCreate(name="Memora", entity_type="project", scope=Scope.PROJECT, scope_id="alpha"),
    )
    ent_b = graph.create_entity(
        cred.token,
        EntityCreate(name="FastMCP", entity_type="library", scope=Scope.PROJECT, scope_id="alpha"),
    )
    with pytest.raises(ValidationError, match="self-referential"):
        RelationshipCreate(
            source_type=NodeType.ENTITY,
            source_id=ent_a.id,
            target_type=NodeType.ENTITY,
            target_id=ent_a.id,
            relationship_type="depends_on",
        )

    rel, created = graph.link_nodes(
        cred.token,
        RelationshipCreate(
            source_type=NodeType.ENTITY,
            source_id=ent_a.id,
            target_type=NodeType.ENTITY,
            target_id=ent_b.id,
            relationship_type="uses",
            directed=True,
        ),
    )
    assert created
    dup, created_dup = graph.link_nodes(
        cred.token,
        RelationshipCreate(
            source_type=NodeType.ENTITY,
            source_id=ent_a.id,
            target_type=NodeType.ENTITY,
            target_id=ent_b.id,
            relationship_type="uses",
            directed=True,
        ),
    )
    assert not created_dup
    assert dup.id == rel.id

    # Directed query respects edge direction.
    assert [
        r.id
        for r in graph.list_relationships(
            cred.token, NodeType.ENTITY, ent_a.id, direction="outgoing"
        )
    ] == [rel.id]
    assert (
        graph.list_relationships(cred.token, NodeType.ENTITY, ent_a.id, direction="incoming") == []
    )
    assert [
        r.id
        for r in graph.list_relationships(
            cred.token, NodeType.ENTITY, ent_b.id, direction="incoming"
        )
    ] == [rel.id]

    # Undirected links canonicalize endpoint ordering and appear in both directions.
    undir_1, c1 = graph.link_nodes(
        cred.token,
        RelationshipCreate(
            source_type=NodeType.ENTITY,
            source_id=ent_a.id,
            target_type=NodeType.ENTITY,
            target_id=ent_b.id,
            relationship_type="related_to",
            directed=False,
        ),
    )
    undir_2, c2 = graph.link_nodes(
        cred.token,
        RelationshipCreate(
            source_type=NodeType.ENTITY,
            source_id=ent_b.id,
            target_type=NodeType.ENTITY,
            target_id=ent_a.id,
            relationship_type="related_to",
            directed=False,
        ),
    )
    assert c1
    assert not c2
    assert undir_1.id == undir_2.id

    out_b = graph.list_relationships(
        cred.token,
        NodeType.ENTITY,
        ent_b.id,
        direction="outgoing",
        relationship_types=["related_to"],
    )
    assert [r.id for r in out_b] == [undir_1.id]

    graph.unlink_nodes(cred.token, rel.id)
    with pytest.raises(RelationshipNotFound):
        graph.get_relationship(cred.token, rel.id)

    connection = memory_service.memories.database.connect()
    try:
        audit_events = connection.execute(
            "SELECT event_type, details FROM audit_events WHERE relationship_id = ? "
            "ORDER BY created_at ASC",
            (str(rel.id),),
        ).fetchall()
        assert [row["event_type"] for row in audit_events] == [
            "relationship.created",
            "relationship.deleted",
        ]
        assert "Memora" not in json.dumps([dict(r) for r in audit_events])
    finally:
        connection.close()


def test_traversal_respects_depth_inactive_memories_and_truncation(authorized_memora) -> None:
    memory_service, _agents, cred = authorized_memora
    db = memory_service.memories.database
    graph = GraphService(db)
    lifecycle = LifecycleService(db)

    root_ent = graph.create_entity(
        cred.token,
        EntityCreate(name="Root", entity_type="concept", scope=Scope.PROJECT, scope_id="alpha"),
    )
    mem_1 = memory_service.create_memory(
        cred.token,
        MemoryCreate(
            content="Memory one linked directly to Root.",
            memory_type="fact",
            scope=Scope.PROJECT,
            scope_id="alpha",
        ),
    )
    mem_archived = memory_service.create_memory(
        cred.token,
        MemoryCreate(
            content="Archived memory linked to Root.",
            memory_type="fact",
            scope=Scope.PROJECT,
            scope_id="alpha",
        ),
    )
    ent_2 = graph.create_entity(
        cred.token,
        EntityCreate(name="Hop Two", entity_type="concept", scope=Scope.PROJECT, scope_id="alpha"),
    )
    graph.link_nodes(
        cred.token,
        RelationshipCreate(
            source_type=NodeType.ENTITY,
            source_id=root_ent.id,
            target_type=NodeType.MEMORY,
            target_id=mem_1.id,
            relationship_type="evidenced_by",
        ),
    )
    graph.link_nodes(
        cred.token,
        RelationshipCreate(
            source_type=NodeType.ENTITY,
            source_id=root_ent.id,
            target_type=NodeType.MEMORY,
            target_id=mem_archived.id,
            relationship_type="evidenced_by",
        ),
    )
    graph.link_nodes(
        cred.token,
        RelationshipCreate(
            source_type=NodeType.MEMORY,
            source_id=mem_1.id,
            target_type=NodeType.ENTITY,
            target_id=ent_2.id,
            relationship_type="mentions",
        ),
    )
    lifecycle.archive_memory(cred.token, mem_archived.id)

    depth_1 = graph.traverse(
        cred.token,
        GraphNodeRef(node_type=NodeType.ENTITY, node_id=root_ent.id),
        GraphTraversalOptions(max_depth=1, include_inactive_memories=False),
    )
    assert {n.node_id for n in depth_1.nodes} == {root_ent.id, mem_1.id}

    depth_2_with_archived = graph.traverse(
        cred.token,
        GraphNodeRef(node_type=NodeType.ENTITY, node_id=root_ent.id),
        GraphTraversalOptions(max_depth=2, include_inactive_memories=True),
    )
    assert {n.node_id for n in depth_2_with_archived.nodes} == {
        root_ent.id,
        mem_1.id,
        mem_archived.id,
        ent_2.id,
    }

    truncated = graph.traverse(
        cred.token,
        GraphNodeRef(node_type=NodeType.ENTITY, node_id=root_ent.id),
        GraphTraversalOptions(max_depth=2, max_nodes=2),
    )
    assert truncated.truncated is True
    assert len(truncated.nodes) == 2

    related = graph.get_related_memories(
        cred.token,
        GraphNodeRef(node_type=NodeType.ENTITY, node_id=root_ent.id),
        GraphTraversalOptions(max_depth=2),
    )
    assert [m.id for m in related] == [mem_1.id]


def test_traversal_never_leaks_inaccessible_scopes_or_bridges_through_them(
    tmp_database: Database,
) -> None:
    migrate_database(tmp_database)
    agents = AgentRepository(tmp_database)
    admin = agents.register("admin")
    for scope in Scope:
        for op in PermissionOperation:
            agents.set_permission(admin.agent.id, scope, op)

    reader_alpha = _setup_agent(
        agents,
        "reader-alpha",
        Scope.PROJECT,
        "alpha",
        (PermissionOperation.READ,),
    )
    writer_alpha_only = _setup_agent(
        agents,
        "writer-alpha",
        Scope.PROJECT,
        "alpha",
        (PermissionOperation.READ, PermissionOperation.WRITE),
    )

    graph = GraphService(tmp_database)
    memories = MemoryService(tmp_database)

    alpha_ent = graph.create_entity(
        admin.token,
        EntityCreate(name="Alpha", entity_type="project", scope=Scope.PROJECT, scope_id="alpha"),
    )
    secret_bridge = graph.create_entity(
        admin.token,
        EntityCreate(
            name="Private Bridge", entity_type="person", scope=Scope.PERSONAL, scope_id="owner"
        ),
    )
    alpha_leaf = memories.create_memory(
        admin.token,
        MemoryCreate(
            content="Alpha leaf beyond secret bridge.",
            memory_type="fact",
            scope=Scope.PROJECT,
            scope_id="alpha",
        ),
    )
    secret_mem = memories.create_memory(
        admin.token,
        MemoryCreate(
            content="Top secret personal note.",
            memory_type="fact",
            scope=Scope.PERSONAL,
            scope_id="owner",
        ),
    )

    graph.link_nodes(
        admin.token,
        RelationshipCreate(
            source_type=NodeType.ENTITY,
            source_id=alpha_ent.id,
            target_type=NodeType.ENTITY,
            target_id=secret_bridge.id,
            relationship_type="owned_by",
        ),
    )
    graph.link_nodes(
        admin.token,
        RelationshipCreate(
            source_type=NodeType.ENTITY,
            source_id=secret_bridge.id,
            target_type=NodeType.MEMORY,
            target_id=alpha_leaf.id,
            relationship_type="references",
        ),
    )
    graph.link_nodes(
        admin.token,
        RelationshipCreate(
            source_type=NodeType.ENTITY,
            source_id=alpha_ent.id,
            target_type=NodeType.MEMORY,
            target_id=secret_mem.id,
            relationship_type="leaks_to",
        ),
    )

    # reader_alpha sees only Alpha — neither secret_bridge, secret_mem, nor alpha_leaf via bridge!
    result = graph.traverse(
        reader_alpha.token,
        GraphNodeRef(node_type=NodeType.ENTITY, node_id=alpha_ent.id),
        GraphTraversalOptions(max_depth=3),
    )
    assert [n.node_id for n in result.nodes] == [alpha_ent.id]
    assert result.edges == []

    # Direct relationship list also hides cross-scope edges.
    assert graph.list_relationships(reader_alpha.token, NodeType.ENTITY, alpha_ent.id) == []

    # Cannot link to an inaccessible node.
    with pytest.raises(EntityNotFound):
        graph.link_nodes(
            writer_alpha_only.token,
            RelationshipCreate(
                source_type=NodeType.ENTITY,
                source_id=alpha_ent.id,
                target_type=NodeType.ENTITY,
                target_id=secret_bridge.id,
                relationship_type="guesses",
            ),
        )

    # Cannot delete an entity with only read permission.
    with pytest.raises(AccessDenied):
        graph.delete_entity(reader_alpha.token, alpha_ent.id)

    # Invalid credential rejected.
    with pytest.raises(InvalidAgentIdentity):
        graph.list_entities("invalid-token")

    # Unknown node returns EntityNotFound.
    with pytest.raises(EntityNotFound):
        graph.traverse(
            reader_alpha.token,
            GraphNodeRef(node_type=NodeType.ENTITY, node_id=uuid.uuid4()),
        )


def test_traversal_and_relationship_filters_by_scope_project_and_entity_type(
    authorized_memora,
) -> None:
    memories, _agents, cred = authorized_memora
    graph = GraphService(memories.memories.database)

    root = graph.create_entity(
        cred.token,
        EntityCreate(
            name="Hub",
            entity_type="project",
            scope=Scope.PROJECT,
            scope_id="alpha",
            project_id="alpha",
        ),
    )
    person_alpha = graph.create_entity(
        cred.token,
        EntityCreate(
            name="Ada",
            entity_type="person",
            scope=Scope.PROJECT,
            scope_id="alpha",
            project_id="alpha",
        ),
    )
    tool_alpha = graph.create_entity(
        cred.token,
        EntityCreate(
            name="SQLite",
            entity_type="tool",
            scope=Scope.PROJECT,
            scope_id="alpha",
            project_id="alpha",
        ),
    )
    person_beta = graph.create_entity(
        cred.token,
        EntityCreate(
            name="Grace",
            entity_type="person",
            scope=Scope.PROJECT,
            scope_id="beta",
            project_id="beta",
        ),
    )
    mem_alpha = memories.create_memory(
        cred.token,
        MemoryCreate(
            content="Alpha decision note.",
            memory_type="decision",
            scope=Scope.PROJECT,
            scope_id="alpha",
            project_id="alpha",
        ),
    )
    mem_personal = memories.create_memory(
        cred.token,
        MemoryCreate(
            content="Personal preference note.",
            memory_type="preference",
            scope=Scope.PERSONAL,
            scope_id="user-1",
            project_id=None,
        ),
    )
    for target_type, target_id, rel_type in (
        (NodeType.ENTITY, person_alpha.id, "has_member"),
        (NodeType.ENTITY, tool_alpha.id, "uses_tool"),
        (NodeType.ENTITY, person_beta.id, "shares_member"),
        (NodeType.MEMORY, mem_alpha.id, "has_note"),
        (NodeType.MEMORY, mem_personal.id, "linked_pref"),
    ):
        graph.link_nodes(
            cred.token,
            RelationshipCreate(
                source_type=NodeType.ENTITY,
                source_id=root.id,
                target_type=target_type,
                target_id=target_id,
                relationship_type=rel_type,
            ),
        )
    # Link behind tool_alpha to confirm filtered-out node isn't bridged through.
    behind_tool = graph.create_entity(
        cred.token,
        EntityCreate(
            name="Hidden Behind Tool",
            entity_type="person",
            scope=Scope.PROJECT,
            scope_id="alpha",
            project_id="alpha",
        ),
    )
    graph.link_nodes(
        cred.token,
        RelationshipCreate(
            source_type=NodeType.ENTITY,
            source_id=tool_alpha.id,
            target_type=NodeType.ENTITY,
            target_id=behind_tool.id,
            relationship_type="maintained_by",
        ),
    )

    by_project = graph.traverse(
        cred.token,
        GraphNodeRef(node_type=NodeType.ENTITY, node_id=root.id),
        GraphTraversalOptions(max_depth=2, project_id="alpha"),
    )
    assert {n.node_id for n in by_project.nodes} == {
        root.id,
        person_alpha.id,
        tool_alpha.id,
        mem_alpha.id,
        behind_tool.id,
    }

    by_scope = graph.traverse(
        cred.token,
        GraphNodeRef(node_type=NodeType.ENTITY, node_id=root.id),
        GraphTraversalOptions(max_depth=1, scope=Scope.PERSONAL, scope_id="user-1"),
    )
    assert {n.node_id for n in by_scope.nodes} == {root.id, mem_personal.id}

    by_entity_type = graph.traverse(
        cred.token,
        GraphNodeRef(node_type=NodeType.ENTITY, node_id=root.id),
        GraphTraversalOptions(max_depth=2, entity_types=["PERSON"]),
    )
    assert {n.node_id for n in by_entity_type.nodes} == {root.id, person_alpha.id, person_beta.id}
    assert behind_tool.id not in {n.node_id for n in by_entity_type.nodes}

    filtered_rels = graph.list_relationships(
        cred.token,
        NodeType.ENTITY,
        root.id,
        scope=Scope.PROJECT,
        project_id="alpha",
        entity_types=["tool"],
    )
    assert [r.target_id for r in filtered_rels] == [tool_alpha.id]


def test_entity_move_requires_destination_write_and_checks_conflicts(
    tmp_database: Database,
) -> None:
    migrate_database(tmp_database)
    agents = AgentRepository(tmp_database)
    admin = agents.register("admin")
    for scope in Scope:
        for op in PermissionOperation:
            agents.set_permission(admin.agent.id, scope, op)

    alpha_editor = _setup_agent(
        agents,
        "alpha-editor",
        Scope.PROJECT,
        "alpha",
        (PermissionOperation.READ, PermissionOperation.WRITE, PermissionOperation.UPDATE),
    )
    graph = GraphService(tmp_database)

    ent_a = graph.create_entity(
        alpha_editor.token,
        EntityCreate(name="Shared", entity_type="concept", scope=Scope.PROJECT, scope_id="alpha"),
    )
    graph.create_entity(
        admin.token,
        EntityCreate(name="Shared", entity_type="concept", scope=Scope.PROJECT, scope_id="beta"),
    )

    with pytest.raises(AccessDenied):
        graph.update_entity(alpha_editor.token, ent_a.id, EntityUpdate(scope_id="beta"))

    with pytest.raises(EntityConflict):
        graph.update_entity(admin.token, ent_a.id, EntityUpdate(scope_id="beta"))


def test_forget_memory_keeps_entities_unrelated_edges_and_audit_history(
    authorized_memora,
) -> None:
    memories, _agents, cred = authorized_memora
    graph = GraphService(memories.memories.database)

    ent_a = graph.create_entity(
        cred.token,
        EntityCreate(name="Core", entity_type="project", scope=Scope.PROJECT, scope_id="alpha"),
    )
    ent_b = graph.create_entity(
        cred.token,
        EntityCreate(name="Docs", entity_type="artifact", scope=Scope.PROJECT, scope_id="alpha"),
    )
    mem_1 = memories.create_memory(
        cred.token,
        MemoryCreate(
            content="Forgotten linked memory.",
            memory_type="fact",
            scope=Scope.PROJECT,
            scope_id="alpha",
        ),
    )
    graph.link_nodes(
        cred.token,
        RelationshipCreate(
            source_type=NodeType.ENTITY,
            source_id=ent_a.id,
            target_type=NodeType.MEMORY,
            target_id=mem_1.id,
            relationship_type="mentions",
        ),
    )
    unrelated_edge, _ = graph.link_nodes(
        cred.token,
        RelationshipCreate(
            source_type=NodeType.ENTITY,
            source_id=ent_a.id,
            target_type=NodeType.ENTITY,
            target_id=ent_b.id,
            relationship_type="documented_in",
        ),
    )

    connection = memories.memories.database.connect()
    try:
        audit_before = connection.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
    finally:
        connection.close()

    memories.forget_memory(cred.token, mem_1.id)

    assert graph.get_entity(cred.token, ent_a.id).id == ent_a.id
    assert graph.get_entity(cred.token, ent_b.id).id == ent_b.id
    assert [r.id for r in graph.list_relationships(cred.token, NodeType.ENTITY, ent_a.id)] == [
        unrelated_edge.id
    ]
    traversal = graph.traverse(
        cred.token, GraphNodeRef(node_type=NodeType.ENTITY, node_id=ent_a.id)
    )
    assert {n.node_id for n in traversal.nodes} == {ent_a.id, ent_b.id}

    connection = memories.memories.database.connect()
    try:
        audit_after = connection.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
        assert audit_after == audit_before + 1
    finally:
        connection.close()


def test_delete_entity_preserves_linked_memories_and_unrelated_edges(authorized_memora) -> None:
    memories, _agents, cred = authorized_memora
    graph = GraphService(memories.memories.database)

    ent = graph.create_entity(
        cred.token,
        EntityCreate(
            name="Sensitive Entity Name",
            entity_type="person",
            scope=Scope.PROJECT,
            scope_id="alpha",
            metadata={"note": "private detail"},
        ),
    )
    mem = memories.create_memory(
        cred.token,
        MemoryCreate(
            content="Memory must survive entity deletion.",
            memory_type="fact",
            scope=Scope.PROJECT,
            scope_id="alpha",
        ),
    )
    other = graph.create_entity(
        cred.token,
        EntityCreate(name="Survivor", entity_type="project", scope=Scope.PROJECT, scope_id="alpha"),
    )
    graph.link_nodes(
        cred.token,
        RelationshipCreate(
            source_type=NodeType.ENTITY,
            source_id=ent.id,
            target_type=NodeType.MEMORY,
            target_id=mem.id,
            relationship_type="mentions",
        ),
    )
    kept_edge, _ = graph.link_nodes(
        cred.token,
        RelationshipCreate(
            source_type=NodeType.ENTITY,
            source_id=other.id,
            target_type=NodeType.MEMORY,
            target_id=mem.id,
            relationship_type="references",
        ),
    )

    graph.delete_entity(cred.token, ent.id)
    assert memories.get_memory(cred.token, mem.id).id == mem.id
    assert [r.id for r in graph.list_relationships(cred.token, NodeType.MEMORY, mem.id)] == [
        kept_edge.id
    ]

    connection = memories.memories.database.connect()
    try:
        deleted_event = connection.execute(
            "SELECT details FROM audit_events "
            "WHERE entity_id = ? AND event_type = 'entity.deleted'",
            (str(ent.id),),
        ).fetchone()
        assert deleted_event is not None
        assert "Sensitive Entity Name" not in deleted_event["details"]
        assert "private detail" not in deleted_event["details"]
    finally:
        connection.close()


def test_traversal_handles_cycles_directions_and_blank_entity_filters(authorized_memora) -> None:
    memories, _agents, cred = authorized_memora
    graph = GraphService(memories.memories.database)

    ent_a = graph.create_entity(
        cred.token,
        EntityCreate(name="A", entity_type="concept", scope=Scope.PROJECT, scope_id="alpha"),
    )
    ent_b = graph.create_entity(
        cred.token,
        EntityCreate(name="B", entity_type="concept", scope=Scope.PROJECT, scope_id="alpha"),
    )
    ent_c = graph.create_entity(
        cred.token,
        EntityCreate(name="C", entity_type="concept", scope=Scope.PROJECT, scope_id="alpha"),
    )
    for src, dst in ((ent_a, ent_b), (ent_b, ent_c), (ent_c, ent_a)):
        graph.link_nodes(
            cred.token,
            RelationshipCreate(
                source_type=NodeType.ENTITY,
                source_id=src.id,
                target_type=NodeType.ENTITY,
                target_id=dst.id,
                relationship_type="leads_to",
                directed=True,
            ),
        )

    outgoing = graph.traverse(
        cred.token,
        GraphNodeRef(node_type=NodeType.ENTITY, node_id=ent_a.id),
        GraphTraversalOptions(max_depth=1, direction="outgoing"),
    )
    assert {n.node_id for n in outgoing.nodes} == {ent_a.id, ent_b.id}

    incoming = graph.traverse(
        cred.token,
        GraphNodeRef(node_type=NodeType.ENTITY, node_id=ent_a.id),
        GraphTraversalOptions(max_depth=1, direction="incoming"),
    )
    assert {n.node_id for n in incoming.nodes} == {ent_a.id, ent_c.id}

    full = graph.traverse(
        cred.token,
        GraphNodeRef(node_type=NodeType.ENTITY, node_id=ent_a.id),
        GraphTraversalOptions(max_depth=4, direction="outgoing"),
    )
    assert {n.node_id for n in full.nodes} == {ent_a.id, ent_b.id, ent_c.id}
    assert len(full.edges) == 3

    for field in ("scope_id", "project_id", "entity_type", "query"):
        with pytest.raises(ValidationError, match="blank"):
            EntityFilter.model_validate({field: "   "})
