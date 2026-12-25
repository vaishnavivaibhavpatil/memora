from __future__ import annotations

import json
import sqlite3
import uuid
from collections import deque
from collections.abc import Mapping
from typing import Literal, NoReturn

from memora.database.connection import Database
from memora.models.entity import Entity
from memora.models.memory import Memory, MemoryStatus, PermissionOperation, Scope
from memora.models.relationship import (
    GraphEdge,
    GraphNode,
    GraphNodeRef,
    GraphTraversalOptions,
    GraphTraversalResult,
    NodeType,
    Relationship,
    RelationshipCreate,
)
from memora.repositories.entities import EntityNotFound, entity_from_row
from memora.repositories.memories import MemoryNotFound, _memory_from_row
from memora.repositories.permissions import (
    canonicalize_name,
    has_permission,
    insert_audit_event,
    json_dumps,
    require_permission,
    utc_now_str,
)


class RelationshipNotFound(LookupError):
    """Raised when a relationship does not exist or its endpoints are not accessible."""


class RelationshipRepository:
    """Persist directed/undirected relationships and perform scope-safe graph traversal."""

    def __init__(self, database: Database) -> None:
        self.database = database

    def create(self, data: RelationshipCreate, agent_id: uuid.UUID) -> tuple[Relationship, bool]:
        rel_type = canonicalize_name(data.relationship_type)
        source_type, source_id = data.source_type, data.source_id
        target_type, target_id = data.target_type, data.target_id
        if not data.directed:
            source_type, source_id, target_type, target_id = _canonical_edge_order(
                source_type, source_id, target_type, target_id
            )

        with self.database.transaction() as connection:
            return create_relationship_in_tx(
                connection,
                source_type=source_type,
                source_id=source_id,
                target_type=target_type,
                target_id=target_id,
                relationship_type=rel_type,
                directed=data.directed,
                metadata=data.metadata,
                agent_id=agent_id,
            )

    def get(self, relationship_id: uuid.UUID, agent_id: uuid.UUID) -> Relationship:
        connection = self.database.connect()
        try:
            row = connection.execute(
                "SELECT * FROM relationships WHERE id = ?", (str(relationship_id),)
            ).fetchone()
            if row is None:
                raise RelationshipNotFound("Relationship does not exist or is not accessible")
            rel = _relationship_from_row(row)
            if not _can_read_node(connection, rel.source_type, rel.source_id, agent_id):
                raise RelationshipNotFound("Relationship does not exist or is not accessible")
            if not _can_read_node(connection, rel.target_type, rel.target_id, agent_id):
                raise RelationshipNotFound("Relationship does not exist or is not accessible")
        finally:
            connection.close()
        return rel

    def delete(self, relationship_id: uuid.UUID, agent_id: uuid.UUID) -> None:
        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM relationships WHERE id = ?", (str(relationship_id),)
            ).fetchone()
            if row is None:
                raise RelationshipNotFound("Relationship does not exist or is not accessible")
            rel = _relationship_from_row(row)
            source_scope = _get_node_scope(connection, rel.source_type, rel.source_id)
            target_scope = _get_node_scope(connection, rel.target_type, rel.target_id)
            if source_scope is None or target_scope is None:
                raise RelationshipNotFound("Relationship does not exist or is not accessible")
            if not has_permission(
                connection, agent_id, PermissionOperation.READ, *source_scope
            ) or not has_permission(connection, agent_id, PermissionOperation.READ, *target_scope):
                raise RelationshipNotFound("Relationship does not exist or is not accessible")
            require_permission(connection, agent_id, PermissionOperation.DELETE, *source_scope)
            require_permission(connection, agent_id, PermissionOperation.DELETE, *target_scope)

            now = utc_now_str()
            insert_audit_event(
                connection,
                "relationship.deleted",
                agent_id,
                {
                    "source_type": rel.source_type.value,
                    "source_id": str(rel.source_id),
                    "target_type": rel.target_type.value,
                    "target_id": str(rel.target_id),
                    "relationship_type": rel.relationship_type,
                    "directed": rel.directed,
                },
                now,
                relationship_id=str(relationship_id),
            )
            connection.execute("DELETE FROM relationships WHERE id = ?", (str(relationship_id),))

    def list_for_node(
        self,
        node_type: NodeType,
        node_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        relationship_types: list[str] | None = None,
        entity_types: list[str] | None = None,
        scope: Scope | None = None,
        scope_id: str | None = None,
        project_id: str | None = None,
        direction: Literal["outgoing", "incoming", "both"] = "both",
    ) -> list[Relationship]:
        normalized_entity_types = (
            {canonicalize_name(et) for et in entity_types if et.strip()} if entity_types else None
        )
        connection = self.database.connect()
        try:
            _require_node_read(connection, node_type, node_id, agent_id)
            rows = _fetch_incident_rows(
                connection,
                node_type,
                node_id,
                relationship_types=relationship_types,
                direction=direction,
            )
            visible: list[Relationship] = []
            for row in rows:
                rel = _relationship_from_row(row)
                other_type, other_id = _other_endpoint(rel, node_type, node_id)
                entity, memory = _load_readable_node(connection, other_type, other_id, agent_id)
                if entity is None and memory is None:
                    continue
                if not _matches_node_filters(
                    entity,
                    memory,
                    scope=scope,
                    scope_id=scope_id,
                    project_id=project_id,
                    entity_types=normalized_entity_types,
                ):
                    continue
                visible.append(rel)
        finally:
            connection.close()
        return visible

    def traverse(
        self,
        root: GraphNodeRef,
        agent_id: uuid.UUID,
        options: GraphTraversalOptions,
    ) -> GraphTraversalResult:
        normalized_entity_types = (
            {canonicalize_name(et) for et in options.entity_types if et.strip()}
            if options.entity_types
            else None
        )
        connection = self.database.connect()
        try:
            root_entity, root_memory = _load_readable_node(
                connection, root.node_type, root.node_id, agent_id
            )
            if root_entity is None and root_memory is None:
                _raise_node_not_found(root.node_type)

            nodes: list[GraphNode] = [
                _make_graph_node(root.node_type, root.node_id, 0, root_entity, root_memory)
            ]
            visited: set[tuple[NodeType, uuid.UUID]] = {(root.node_type, root.node_id)}
            seen_edges: set[uuid.UUID] = set()
            edges: list[GraphEdge] = []
            truncated = False

            queue: deque[tuple[NodeType, uuid.UUID, int]] = deque(
                [(root.node_type, root.node_id, 0)]
            )

            while queue:
                current_type, current_id, depth = queue.popleft()
                if depth >= options.max_depth:
                    continue

                rows = _fetch_incident_rows(
                    connection,
                    current_type,
                    current_id,
                    relationship_types=options.relationship_types,
                    direction=options.direction,
                )
                for row in rows:
                    rel = _relationship_from_row(row)
                    other_type, other_id = _other_endpoint(rel, current_type, current_id)
                    other_key = (other_type, other_id)

                    if other_key in visited:
                        if rel.id not in seen_edges:
                            seen_edges.add(rel.id)
                            edges.append(GraphEdge(relationship=rel))
                        continue

                    entity, memory = _load_readable_node(connection, other_type, other_id, agent_id)
                    if entity is None and memory is None:
                        # Skip inaccessible or missing neighbor and edge entirely (no leakage).
                        continue
                    if (
                        memory is not None
                        and not options.include_inactive_memories
                        and memory.status != MemoryStatus.ACTIVE
                    ):
                        continue
                    if not _matches_node_filters(
                        entity,
                        memory,
                        scope=options.scope,
                        scope_id=options.scope_id,
                        project_id=options.project_id,
                        entity_types=normalized_entity_types,
                    ):
                        continue

                    if len(nodes) >= options.max_nodes:
                        truncated = True
                        break

                    visited.add(other_key)
                    nodes.append(_make_graph_node(other_type, other_id, depth + 1, entity, memory))
                    if rel.id not in seen_edges:
                        seen_edges.add(rel.id)
                        edges.append(GraphEdge(relationship=rel))
                    queue.append((other_type, other_id, depth + 1))

                if truncated:
                    break
        finally:
            connection.close()

        return GraphTraversalResult(
            root=root,
            max_depth=options.max_depth,
            nodes=nodes,
            edges=edges,
            truncated=truncated,
        )


def create_relationship_in_tx(
    connection: sqlite3.Connection,
    *,
    source_type: NodeType,
    source_id: uuid.UUID,
    target_type: NodeType,
    target_id: uuid.UUID,
    relationship_type: str,
    directed: bool,
    metadata: Mapping[str, object],
    agent_id: uuid.UUID,
    enforce_write_permissions: bool = True,
) -> tuple[Relationship, bool]:
    rel_type = canonicalize_name(relationship_type)
    if not directed:
        source_type, source_id, target_type, target_id = _canonical_edge_order(
            source_type, source_id, target_type, target_id
        )

    source_scope = _get_node_scope(connection, source_type, source_id)
    if source_scope is None:
        _raise_node_not_found(source_type)
    if not has_permission(connection, agent_id, PermissionOperation.READ, *source_scope):
        _raise_node_not_found(source_type)
    if enforce_write_permissions:
        require_permission(connection, agent_id, PermissionOperation.WRITE, *source_scope)

    target_scope = _get_node_scope(connection, target_type, target_id)
    if target_scope is None:
        _raise_node_not_found(target_type)
    if not has_permission(connection, agent_id, PermissionOperation.READ, *target_scope):
        _raise_node_not_found(target_type)
    if enforce_write_permissions:
        require_permission(connection, agent_id, PermissionOperation.WRITE, *target_scope)

    existing = connection.execute(
        "SELECT * FROM relationships WHERE source_type = ? AND source_id = ? "
        "AND target_type = ? AND target_id = ? AND relationship_type = ? AND directed = ?",
        (
            source_type.value,
            str(source_id),
            target_type.value,
            str(target_id),
            rel_type,
            int(directed),
        ),
    ).fetchone()
    if existing is not None:
        return _relationship_from_row(existing), False

    rel_id = str(uuid.uuid4())
    now = utc_now_str()
    connection.execute(
        "INSERT INTO relationships "
        "(id, source_type, source_id, target_type, target_id, relationship_type, "
        "directed, metadata, created_by_agent_id, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            rel_id,
            source_type.value,
            str(source_id),
            target_type.value,
            str(target_id),
            rel_type,
            int(directed),
            json_dumps(metadata),
            str(agent_id),
            now,
            now,
        ),
    )
    insert_audit_event(
        connection,
        "relationship.created",
        agent_id,
        {
            "source_type": source_type.value,
            "source_id": str(source_id),
            "target_type": target_type.value,
            "target_id": str(target_id),
            "relationship_type": rel_type,
            "directed": directed,
        },
        now,
        relationship_id=rel_id,
    )
    row = connection.execute("SELECT * FROM relationships WHERE id = ?", (rel_id,)).fetchone()
    return _relationship_from_row(row), True


def _canonical_edge_order(
    source_type: NodeType,
    source_id: uuid.UUID,
    target_type: NodeType,
    target_id: uuid.UUID,
) -> tuple[NodeType, uuid.UUID, NodeType, uuid.UUID]:
    left = (source_type.value, str(source_id))
    right = (target_type.value, str(target_id))
    if left <= right:
        return source_type, source_id, target_type, target_id
    return target_type, target_id, source_type, source_id


def _other_endpoint(
    rel: Relationship, node_type: NodeType, node_id: uuid.UUID
) -> tuple[NodeType, uuid.UUID]:
    if rel.source_type == node_type and rel.source_id == node_id:
        return rel.target_type, rel.target_id
    return rel.source_type, rel.source_id


def _fetch_incident_rows(
    connection: sqlite3.Connection,
    node_type: NodeType,
    node_id: uuid.UUID,
    *,
    relationship_types: list[str] | None,
    direction: Literal["outgoing", "incoming", "both"],
) -> list[sqlite3.Row]:
    nid = str(node_id)
    ntype = node_type.value
    params: list[object] = []

    if direction == "outgoing":
        edge_clause = (
            "((source_type = ? AND source_id = ?) OR "
            "(directed = 0 AND target_type = ? AND target_id = ?))"
        )
        params.extend([ntype, nid, ntype, nid])
    elif direction == "incoming":
        edge_clause = (
            "((target_type = ? AND target_id = ?) OR "
            "(directed = 0 AND source_type = ? AND source_id = ?))"
        )
        params.extend([ntype, nid, ntype, nid])
    else:
        edge_clause = "((source_type = ? AND source_id = ?) OR (target_type = ? AND target_id = ?))"
        params.extend([ntype, nid, ntype, nid])

    clauses = [edge_clause]
    if relationship_types:
        normalized = [canonicalize_name(rt) for rt in relationship_types if rt.strip()]
        if normalized:
            placeholders = ", ".join("?" for _ in normalized)
            clauses.append(f"relationship_type IN ({placeholders})")
            params.extend(normalized)

    return connection.execute(
        f"SELECT * FROM relationships WHERE {' AND '.join(clauses)} "
        "ORDER BY relationship_type ASC, created_at ASC, id ASC",
        params,
    ).fetchall()


def _get_node_scope(
    connection: sqlite3.Connection, node_type: NodeType, node_id: uuid.UUID
) -> tuple[Scope, str] | None:
    table = "entities" if node_type == NodeType.ENTITY else "memories"
    row = connection.execute(
        f"SELECT scope, scope_id FROM {table} WHERE id = ?",
        (str(node_id),),
    ).fetchone()
    if row is None:
        return None
    return Scope(row["scope"]), str(row["scope_id"])


def _can_read_node(
    connection: sqlite3.Connection,
    node_type: NodeType,
    node_id: uuid.UUID,
    agent_id: uuid.UUID,
) -> bool:
    scope_pair = _get_node_scope(connection, node_type, node_id)
    if scope_pair is None:
        return False
    return has_permission(connection, agent_id, PermissionOperation.READ, *scope_pair)


def _require_node_read(
    connection: sqlite3.Connection,
    node_type: NodeType,
    node_id: uuid.UUID,
    agent_id: uuid.UUID,
) -> None:
    if not _can_read_node(connection, node_type, node_id, agent_id):
        _raise_node_not_found(node_type)


def _load_readable_node(
    connection: sqlite3.Connection,
    node_type: NodeType,
    node_id: uuid.UUID,
    agent_id: uuid.UUID,
) -> tuple[Entity | None, Memory | None]:
    table = "entities" if node_type == NodeType.ENTITY else "memories"
    row = connection.execute(f"SELECT * FROM {table} WHERE id = ?", (str(node_id),)).fetchone()
    if row is None:
        return None, None
    scope_pair = (Scope(row["scope"]), str(row["scope_id"]))
    if not has_permission(connection, agent_id, PermissionOperation.READ, *scope_pair):
        return None, None
    if node_type == NodeType.ENTITY:
        return entity_from_row(row), None
    return None, _memory_from_row(row)


def _make_graph_node(
    node_type: NodeType,
    node_id: uuid.UUID,
    depth: int,
    entity: Entity | None,
    memory: Memory | None,
) -> GraphNode:
    if node_type == NodeType.ENTITY and entity is not None:
        return GraphNode(
            node_type=node_type,
            node_id=node_id,
            label=entity.name,
            depth=depth,
            entity=entity,
        )
    assert memory is not None
    label = memory.content[:80] + ("..." if len(memory.content) > 80 else "")
    return GraphNode(
        node_type=node_type,
        node_id=node_id,
        label=label,
        depth=depth,
        memory=memory,
    )


def _matches_node_filters(
    entity: Entity | None,
    memory: Memory | None,
    *,
    scope: Scope | None,
    scope_id: str | None,
    project_id: str | None,
    entity_types: set[str] | None,
) -> bool:
    node_scope = entity.scope if entity is not None else memory.scope if memory else None
    node_scope_id = entity.scope_id if entity is not None else memory.scope_id if memory else None
    node_project_id = (
        entity.project_id if entity is not None else memory.project_id if memory else None
    )
    if scope is not None and node_scope != scope:
        return False
    if scope_id is not None and node_scope_id != scope_id:
        return False
    if project_id is not None and node_project_id != project_id:
        return False
    if entity_types is not None:
        return entity is not None and entity.entity_type in entity_types
    return True


def _raise_node_not_found(node_type: NodeType) -> NoReturn:
    if node_type == NodeType.ENTITY:
        raise EntityNotFound("Entity does not exist or is not accessible")
    raise MemoryNotFound("Memory does not exist or is not accessible")


def _relationship_from_row(row: sqlite3.Row) -> Relationship:
    values = dict(row)
    values["directed"] = bool(values["directed"])
    values["metadata"] = json.loads(values["metadata"])
    if values.get("updated_at") is None:
        values["updated_at"] = values["created_at"]
    return Relationship.model_validate(values)
