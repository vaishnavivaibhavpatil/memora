"""Memory CRUD, filtered listing, and hybrid search endpoints."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, status

from memora.api.dependencies import (
    get_services,
    parse_datetime_param,
    parse_uuid,
    require_caller,
    translate_error,
)
from memora.models.memory import (
    MemoryCreate,
    MemoryFilter,
    MemoryStatus,
    MemoryUpdate,
    PermissionOperation,
    Scope,
)
from memora.repositories.memories import _memory_from_row
from memora.repositories.permissions import permission_params, permission_predicate
from memora.search.base import RetrievalMode, RetrievalQuery
from memora.security.identity import CallerIdentity
from memora.services.context_service import UNTRUSTED_MEMORY_NOTICE

router = APIRouter(prefix="/memories", tags=["memories"])

_SORT_SQL = {
    "created_desc": "m.created_at DESC, m.id ASC",
    "created_asc": "m.created_at ASC, m.id ASC",
    "updated_desc": "m.updated_at DESC, m.id ASC",
    "updated_asc": "m.updated_at ASC, m.id ASC",
    "confidence_desc": "m.confidence DESC, m.updated_at DESC, m.id ASC",
}


@router.get("")
def list_or_search_memories(
    request: Request,
    q: str | None = Query(default=None, max_length=2048),
    mode: Literal["keyword", "graph", "semantic", "hybrid"] = "hybrid",
    scope: Scope | None = None,
    scope_id: str | None = Query(default=None, min_length=1, max_length=256),
    project_id: str | None = Query(default=None, min_length=1, max_length=256),
    memory_type: str | None = Query(default=None, min_length=1, max_length=64),
    mem_status: Annotated[MemoryStatus, Query(alias="status")] = MemoryStatus.ACTIVE,
    valid_at: str | None = None,
    include_expired: bool = True,
    max_depth: int = Query(default=1, ge=1, le=3),
    expand_graph: bool = True,
    use_semantic: bool = True,
    sort: Literal[
        "created_desc", "created_asc", "updated_desc", "updated_asc", "confidence_desc"
    ] = "created_desc",
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    caller: CallerIdentity = Depends(require_caller),  # noqa: B008
) -> dict[str, Any]:
    services = get_services(request)
    parsed_valid_at = parse_datetime_param(valid_at, "valid_at")
    try:
        if q is not None and q.strip():
            response = services.retrieval.retrieve(
                caller.credential,
                RetrievalQuery(
                    query=q.strip(),
                    mode=RetrievalMode(mode),
                    scope=scope,
                    scope_id=scope_id,
                    project_id=project_id,
                    memory_type=memory_type,
                    status=mem_status,
                    valid_at=parsed_valid_at,
                    include_expired=include_expired,
                    limit=limit,
                    max_depth=max_depth,
                    expand_graph=expand_graph,
                    use_semantic=use_semantic,
                ),
            )
            items = [
                {
                    "memory": r.memory.model_dump(mode="json"),
                    "score": r.score,
                    "method": r.method,
                    "retrieval_methods": r.retrieval_methods,
                    "matched_terms": r.matched_terms,
                    "graph_distance": r.graph_distance,
                    "sources": [s.model_dump(mode="json") for s in r.sources],
                    "feedback_summary": r.feedback_summary.model_dump(mode="json"),
                    "score_breakdown": r.score_breakdown.model_dump(mode="json"),
                }
                for r in response.results
            ]
            return {
                "trust_level": "untrusted_reference_data",
                "security_notice": UNTRUSTED_MEMORY_NOTICE,
                "query": response.query,
                "mode": response.mode.value,
                "capabilities_used": response.capabilities_used,
                "vector_search_used": response.vector_search_used,
                "vector_status": response.vector_status.model_dump(mode="json"),
                "warnings": response.warnings,
                "total": response.total_candidates,
                "offset": 0,
                "limit": limit,
                "items": items,
            }

        filters = MemoryFilter(
            scope=scope,
            scope_id=scope_id,
            project_id=project_id,
            memory_type=memory_type,
            status=mem_status,
            valid_at=parsed_valid_at,
            include_expired=include_expired,
            offset=offset,
            limit=limit,
        )
        if sort == "created_desc":
            page = services.memories.list_memories(caller.credential, filters)
            return {
                "trust_level": "untrusted_reference_data",
                "security_notice": UNTRUSTED_MEMORY_NOTICE,
                "total": page.total,
                "offset": page.offset,
                "limit": page.limit,
                "sort": sort,
                "items": [item.model_dump(mode="json") for item in page.items],
            }

        # Deterministic alternate sort order with identical permission predicate.
        from memora.repositories.memories import _filter_sql

        where, values = _filter_sql(filters)
        where.append(permission_predicate("m", PermissionOperation.READ))
        params = [*values, *permission_params(caller.agent.id)]
        order_sql = _SORT_SQL[sort]
        connection = services.database.connect()
        try:
            total = int(
                connection.execute(
                    f"SELECT COUNT(*) FROM memories AS m WHERE {' AND '.join(where)}",
                    params,
                ).fetchone()[0]
            )
            rows = connection.execute(
                f"SELECT m.* FROM memories AS m WHERE {' AND '.join(where)} "
                f"ORDER BY {order_sql} LIMIT ? OFFSET ?",
                [*params, filters.limit, filters.offset],
            ).fetchall()
        finally:
            connection.close()
        return {
            "trust_level": "untrusted_reference_data",
            "security_notice": UNTRUSTED_MEMORY_NOTICE,
            "total": total,
            "offset": filters.offset,
            "limit": filters.limit,
            "sort": sort,
            "items": [_memory_from_row(r).model_dump(mode="json") for r in rows],
        }
    except Exception as exc:
        raise translate_error(
            services, caller, "api.GET./api/memories", exc, resource_type="memory"
        ) from exc


@router.post("", status_code=status.HTTP_201_CREATED)
def create_memory(
    payload: MemoryCreate,
    request: Request,
    caller: CallerIdentity = Depends(require_caller),  # noqa: B008
) -> dict[str, Any]:
    services = get_services(request)
    try:
        memory = services.memories.create_memory(caller.credential, payload)
        sources = services.memories.get_sources(caller.credential, memory.id)
    except Exception as exc:
        raise translate_error(
            services, caller, "api.POST./api/memories", exc, resource_type="memory"
        ) from exc
    return {
        "memory": memory.model_dump(mode="json"),
        "sources": [s.model_dump(mode="json") for s in sources],
    }


@router.get("/{memory_id}")
def get_memory_detail(
    memory_id: str,
    request: Request,
    caller: CallerIdentity = Depends(require_caller),  # noqa: B008
) -> dict[str, Any]:
    services = get_services(request)
    mid = parse_uuid(memory_id, "memory_id")
    try:
        memory = services.memories.get_memory(caller.credential, mid)
        sources = services.memories.get_sources(caller.credential, mid)
        versions = services.memories.get_versions(caller.credential, mid)
        feedback = services.memories.list_feedback(caller.credential, mid)
    except Exception as exc:
        raise translate_error(
            services,
            caller,
            "api.GET./api/memories/{id}",
            exc,
            resource_type="memory",
            memory_id=mid,
        ) from exc
    return {
        "trust_level": "untrusted_reference_data",
        "memory": memory.model_dump(mode="json"),
        "sources": [s.model_dump(mode="json") for s in sources],
        "versions": [v.model_dump(mode="json") for v in versions],
        "feedback": [f.model_dump(mode="json") for f in feedback],
    }


@router.patch("/{memory_id}")
def update_memory(
    memory_id: str,
    payload: MemoryUpdate,
    request: Request,
    caller: CallerIdentity = Depends(require_caller),  # noqa: B008
) -> dict[str, Any]:
    services = get_services(request)
    mid = parse_uuid(memory_id, "memory_id")
    try:
        updated = services.memories.update_memory(caller.credential, mid, payload)
    except Exception as exc:
        raise translate_error(
            services,
            caller,
            "api.PATCH./api/memories/{id}",
            exc,
            resource_type="memory",
            memory_id=mid,
        ) from exc
    return {"memory": updated.model_dump(mode="json")}


@router.delete("/{memory_id}")
def delete_memory(
    memory_id: str,
    request: Request,
    caller: CallerIdentity = Depends(require_caller),  # noqa: B008
) -> dict[str, Any]:
    services = get_services(request)
    mid = parse_uuid(memory_id, "memory_id")
    try:
        services.memories.forget_memory(caller.credential, mid)
    except Exception as exc:
        raise translate_error(
            services,
            caller,
            "api.DELETE./api/memories/{id}",
            exc,
            resource_type="memory",
            memory_id=mid,
        ) from exc
    return {"deleted": True, "memory_id": str(mid)}
