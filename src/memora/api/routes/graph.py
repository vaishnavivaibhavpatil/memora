"""Scope-safe knowledge graph nodes and edges endpoint."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request

from memora.api.dependencies import get_services, parse_uuid, require_caller, translate_error
from memora.models.entity import EntityFilter
from memora.models.memory import MemoryFilter, MemoryStatus, PermissionOperation, Scope
from memora.models.relationship import GraphNodeRef, GraphTraversalOptions, NodeType
from memora.repositories.permissions import has_permission
from memora.repositories.relationships import _relationship_from_row
from memora.security.identity import CallerIdentity

router = APIRouter(prefix="/graph", tags=["graph"])


@router.get("")
def get_graph(
    request: Request,
    scope: Scope | None = None,
    scope_id: str | None = Query(default=None, min_length=1, max_length=256),
    project_id: str | None = Query(default=None, min_length=1, max_length=256),
    entity_type: str | None = Query(default=None, min_length=1, max_length=64),
    relationship_type: str | None = Query(default=None, min_length=1, max_length=64),
    include_memories: bool = True,
    root_type: Literal["entity", "memory"] | None = None,
    root_id: str | None = None,
    max_depth: int = Query(default=2, ge=1, le=5),
    limit: int = Query(default=100, ge=1, le=500),
    caller: CallerIdentity = Depends(require_caller),  # noqa: B008
) -> dict[str, Any]:
    services = get_services(request)
    try:
        if root_type is not None and root_id is not None:
            rid = parse_uuid(root_id, "root_id")
            traversal = services.graph.traverse(
                caller.credential,
                GraphNodeRef(node_type=NodeType(root_type), node_id=rid),
                GraphTraversalOptions(
                    max_depth=max_depth,
                    relationship_types=[relationship_type] if relationship_type else None,
                    entity_types=[entity_type] if entity_type else None,
                    scope=scope,
                    scope_id=scope_id,
                    project_id=project_id,
                    max_nodes=limit,
                ),
            )
            nodes = [
                {
                    "id": f"{n.node_type.value}:{n.node_id}",
                    "node_type": n.node_type.value,
                    "node_id": str(n.node_id),
                    "label": n.label,
                    "depth": n.depth,
                    "scope": (
                        n.entity.scope.value
                        if n.entity is not None
                        else (n.memory.scope.value if n.memory is not None else None)
                    ),
                    "scope_id": (
                        n.entity.scope_id
                        if n.entity is not None
                        else (n.memory.scope_id if n.memory is not None else None)
                    ),
                    "project_id": (
                        n.entity.project_id
                        if n.entity is not None
                        else (n.memory.project_id if n.memory is not None else None)
                    ),
                }
                for n in traversal.nodes
            ]
            edges = [e.relationship.model_dump(mode="json") for e in traversal.edges]
            return {
                "nodes": nodes,
                "edges": edges,
                "truncated": traversal.truncated,
            }

        entity_page = services.graph.list_entities(
            caller.credential,
            EntityFilter(
                scope=scope,
                scope_id=scope_id,
                project_id=project_id,
                entity_type=entity_type,
                limit=limit,
            ),
        )
        nodes_by_key: dict[str, dict[str, Any]] = {}
        allowed_entities = {str(e.id) for e in entity_page.items}
        for ent in entity_page.items:
            key = f"entity:{ent.id}"
            nodes_by_key[key] = {
                "id": key,
                "node_type": "entity",
                "node_id": str(ent.id),
                "label": ent.name,
                "entity_type": ent.entity_type,
                "scope": ent.scope.value,
                "scope_id": ent.scope_id,
                "project_id": ent.project_id,
            }

        allowed_memories: set[str] = set()
        if include_memories:
            mem_page = services.memories.list_memories(
                caller.credential,
                MemoryFilter(
                    scope=scope,
                    scope_id=scope_id,
                    project_id=project_id,
                    status=MemoryStatus.ACTIVE,
                    limit=limit,
                ),
            )
            for mem in mem_page.items:
                mid = str(mem.id)
                allowed_memories.add(mid)
                key = f"memory:{mid}"
                label = mem.content if len(mem.content) <= 80 else f"{mem.content[:77]}..."
                nodes_by_key[key] = {
                    "id": key,
                    "node_type": "memory",
                    "node_id": mid,
                    "label": label,
                    "memory_type": mem.memory_type,
                    "scope": mem.scope.value,
                    "scope_id": mem.scope_id,
                    "project_id": mem.project_id,
                }

        edges_out: list[dict[str, Any]] = []
        connection = services.database.connect()
        try:
            where = ""
            params: list[Any] = []
            if relationship_type:
                where = "WHERE relationship_type = ?"
                params.append(relationship_type)
            rel_rows = connection.execute(
                f"SELECT * FROM relationships {where} ORDER BY created_at DESC, id ASC",
                params,
            ).fetchall()
            for row in rel_rows:
                rel = _relationship_from_row(row)
                src_ok = (
                    str(rel.source_id) in allowed_entities
                    if rel.source_type == NodeType.ENTITY
                    else str(rel.source_id) in allowed_memories
                )
                dst_ok = (
                    str(rel.target_id) in allowed_entities
                    if rel.target_type == NodeType.ENTITY
                    else str(rel.target_id) in allowed_memories
                )
                if not (src_ok and dst_ok):
                    continue
                # Defensively re-check READ permission on both endpoints.
                src_table = "entities" if rel.source_type == NodeType.ENTITY else "memories"
                dst_table = "entities" if rel.target_type == NodeType.ENTITY else "memories"
                src_row = connection.execute(
                    f"SELECT scope, scope_id FROM {src_table} WHERE id = ?",
                    (str(rel.source_id),),
                ).fetchone()
                dst_row = connection.execute(
                    f"SELECT scope, scope_id FROM {dst_table} WHERE id = ?",
                    (str(rel.target_id),),
                ).fetchone()
                if (
                    src_row is None
                    or dst_row is None
                    or not has_permission(
                        connection,
                        caller.agent.id,
                        PermissionOperation.READ,
                        Scope(src_row["scope"]),
                        str(src_row["scope_id"]),
                    )
                    or not has_permission(
                        connection,
                        caller.agent.id,
                        PermissionOperation.READ,
                        Scope(dst_row["scope"]),
                        str(dst_row["scope_id"]),
                    )
                ):
                    continue
                edges_out.append(rel.model_dump(mode="json"))
        finally:
            connection.close()

        return {
            "nodes": list(nodes_by_key.values()),
            "edges": edges_out,
            "truncated": entity_page.total > len(entity_page.items),
        }
    except Exception as exc:
        raise translate_error(
            services, caller, "api.GET./api/graph", exc, resource_type="graph"
        ) from exc
