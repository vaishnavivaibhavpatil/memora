"""Thin, validated FastMCP tool definitions delegating to Memora domain services."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from memora.models.conflict import (
    ConflictResolutionRequest,
    ResolutionAction,
)
from memora.models.memory import (
    FeedbackCreate,
    Memory,
    MemoryCreate,
    MemoryFilter,
    MemoryStatus,
    MemoryUpdate,
    Scope,
    SourceType,
)
from memora.models.relationship import (
    GraphNodeRef,
    GraphTraversalOptions,
    NodeType,
    RelationshipCreate,
)
from memora.repositories.agents import InvalidAgentIdentity
from memora.repositories.entities import EntityConflict, EntityNotFound
from memora.repositories.memories import IdempotencyConflict, MemoryNotFound
from memora.repositories.permissions import AccessDenied
from memora.repositories.relationships import RelationshipNotFound
from memora.search.base import RetrievalMode, RetrievalQuery
from memora.security.audit import record_access_denied
from memora.security.identity import CallerIdentity
from memora.services.conflict_service import ConflictNotFound, InvalidConflictState
from memora.services.context_service import UNTRUSTED_MEMORY_NOTICE, ContextRequest
from memora.services.import_export import ExportOptions
from memora.services.lifecycle_service import InvalidStateTransition

if TYPE_CHECKING:
    from memora.mcp.server import MemoraServices


class _StrictArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SaveMemoryArgs(_StrictArgs):
    content: str = Field(min_length=1, max_length=100_000)
    memory_type: str = Field(min_length=1, max_length=64)
    scope: Scope
    scope_id: str = Field(min_length=1, max_length=256)
    project_id: str | None = Field(default=None, max_length=256)
    source_type: SourceType = SourceType.AGENT
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    sensitivity: str = Field(default="normal", min_length=1, max_length=64)
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    expires_at: datetime | None = None
    metadata: dict[str, JsonValue] = Field(default_factory=dict)
    subject: str | None = Field(default=None, max_length=512)
    predicate: str | None = Field(default=None, max_length=256)
    object: str | None = Field(default=None, max_length=2048)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=256)
    source_name: str | None = Field(default=None, max_length=512)
    source_reference: str | None = Field(default=None, max_length=2048)
    source_metadata: dict[str, JsonValue] = Field(default_factory=dict)


class SearchMemoryArgs(_StrictArgs):
    query: str = Field(min_length=1, max_length=2048)
    mode: Literal["keyword", "graph", "semantic", "hybrid"] = "keyword"
    scope: Scope | None = None
    scope_id: str | None = Field(default=None, min_length=1, max_length=256)
    project_id: str | None = Field(default=None, min_length=1, max_length=256)
    memory_type: str | None = Field(default=None, min_length=1, max_length=64)
    status: MemoryStatus = MemoryStatus.ACTIVE
    valid_at: datetime | None = None
    include_expired: bool = False
    created_after: datetime | None = None
    created_before: datetime | None = None
    updated_after: datetime | None = None
    updated_before: datetime | None = None
    limit: int = Field(default=20, ge=1, le=200)
    max_depth: int = Field(default=1, ge=1, le=3)
    expand_graph: bool = True
    use_semantic: bool = True


class UserContextArgs(_StrictArgs):
    query: str | None = Field(default=None, min_length=1, max_length=2048)
    mode: Literal["keyword", "graph", "semantic", "hybrid"] = "hybrid"
    scope: Scope | None = None
    scope_id: str | None = Field(default=None, min_length=1, max_length=256)
    project_id: str | None = Field(default=None, min_length=1, max_length=256)
    memory_type: str | None = Field(default=None, min_length=1, max_length=64)
    valid_at: datetime | None = None
    include_expired: bool = False
    include_archived: bool = False
    limit: int = Field(default=15, ge=1, le=100)
    max_depth: int = Field(default=1, ge=1, le=3)
    max_chars: int = Field(default=8000, ge=256, le=64000)
    max_tokens: int | None = Field(default=None, ge=16, le=32000)
    include_graph: bool = True
    include_conflicts: bool = True


def _resolve_caller(services: MemoraServices, tool_name: str) -> CallerIdentity:
    try:
        return services.identity.resolve_current(operation=f"mcp.tool.{tool_name}")
    except InvalidAgentIdentity as exc:
        raise ToolError(f"Authentication required: {exc}") from exc


def _translate_error(
    services: MemoraServices,
    caller: CallerIdentity,
    tool_name: str,
    exc: Exception,
    *,
    resource_type: str | None = None,
    memory_id: uuid.UUID | None = None,
    entity_id: uuid.UUID | None = None,
) -> ToolError:
    if isinstance(exc, AccessDenied):
        record_access_denied(
            services.database,
            caller.agent.id,
            transport=caller.transport,
            operation=f"mcp.tool.{tool_name}",
            resource_type=resource_type,
            memory_id=memory_id,
            entity_id=entity_id,
        )
        return ToolError(str(exc))
    if isinstance(exc, InvalidAgentIdentity):
        return ToolError(f"Authentication required: {exc}")
    if isinstance(exc, (MemoryNotFound, EntityNotFound, RelationshipNotFound, ConflictNotFound)):
        return ToolError(str(exc))
    if isinstance(
        exc,
        (
            InvalidStateTransition,
            InvalidConflictState,
            IdempotencyConflict,
            EntityConflict,
            ValidationError,
            ValueError,
        ),
    ):
        return ToolError(str(exc))
    return ToolError("Operation failed due to an unexpected internal error")


def _parse_uuid(value: str, label: str = "id") -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError as exc:
        raise ToolError(f"Invalid {label}: expected a valid UUID") from exc


def _parse_datetime(value: str | None, label: str) -> datetime | None:
    if value is None:
        return None
    normalized = value.strip()
    if not normalized:
        raise ToolError(f"{label} must not be blank")
    if normalized.endswith("Z"):
        normalized = f"{normalized[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ToolError(f"Invalid {label}: expected an ISO-8601 UTC timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ToolError(f"Invalid {label}: timestamp must include a timezone (e.g. Z or +00:00)")
    return parsed.astimezone(UTC)


def _dump_memory(memory: Memory) -> dict[str, Any]:
    return memory.model_dump(mode="json")


def register_tools(mcp: FastMCP, services: MemoraServices) -> None:
    """Register all 12 required Memora MCP tools on the FastMCP server."""

    @mcp.tool(
        name="save_memory",
        description=(
            "Create a new persistent memory with scope, type, provenance, confidence, "
            "optional temporal validity/expiration, and metadata. Requires write permission "
            "in the target scope."
        ),
    )
    def save_memory(
        content: str,
        memory_type: str,
        scope: Literal["personal", "project", "session"],
        scope_id: str,
        project_id: str | None = None,
        source_type: Literal["user", "agent", "import", "system"] = "agent",
        confidence: float = 1.0,
        sensitivity: str = "normal",
        valid_from: str | None = None,
        valid_until: str | None = None,
        expires_at: str | None = None,
        metadata: dict[str, Any] | None = None,
        subject: str | None = None,
        predicate: str | None = None,
        object: str | None = None,
        idempotency_key: str | None = None,
        source_name: str | None = None,
        source_reference: str | None = None,
        source_metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        caller = _resolve_caller(services, "save_memory")
        try:
            args = SaveMemoryArgs(
                content=content,
                memory_type=memory_type,
                scope=Scope(scope),
                scope_id=scope_id,
                project_id=project_id,
                source_type=SourceType(source_type),
                confidence=confidence,
                sensitivity=sensitivity,
                valid_from=_parse_datetime(valid_from, "valid_from"),
                valid_until=_parse_datetime(valid_until, "valid_until"),
                expires_at=_parse_datetime(expires_at, "expires_at"),
                metadata=metadata or {},
                subject=subject,
                predicate=predicate,
                object=object,
                idempotency_key=idempotency_key,
                source_name=source_name,
                source_reference=source_reference,
                source_metadata=source_metadata or {},
            )
            payload = MemoryCreate.model_validate(args.model_dump(mode="python"))
            memory = services.memories.create_memory(caller.credential, payload)
        except ToolError:
            raise
        except Exception as exc:
            raise _translate_error(
                services, caller, "save_memory", exc, resource_type="memory"
            ) from exc
        return {
            "id": str(memory.id),
            "memory": _dump_memory(memory),
        }

    @mcp.tool(
        name="search_memory",
        description=(
            "Search permitted memories using deterministic ranking across available retrieval "
            "modes ('keyword', 'graph', 'semantic', or 'hybrid'). Returns score explanations, "
            "matched terms, provenance, and honestly reports unavailable vector capabilities."
        ),
    )
    def search_memory(
        query: str,
        mode: Literal["keyword", "graph", "semantic", "hybrid"] = "keyword",
        scope: Literal["personal", "project", "session"] | None = None,
        scope_id: str | None = None,
        project_id: str | None = None,
        memory_type: str | None = None,
        status: Literal["active", "archived", "superseded", "deleted"] = "active",
        valid_at: str | None = None,
        include_expired: bool = False,
        created_after: str | None = None,
        created_before: str | None = None,
        updated_after: str | None = None,
        updated_before: str | None = None,
        limit: int = 20,
        max_depth: int = 1,
        expand_graph: bool = True,
        use_semantic: bool = True,
    ) -> dict[str, Any]:
        caller = _resolve_caller(services, "search_memory")
        try:
            args = SearchMemoryArgs(
                query=query,
                mode=mode,
                scope=Scope(scope) if scope is not None else None,
                scope_id=scope_id,
                project_id=project_id,
                memory_type=memory_type,
                status=MemoryStatus(status),
                valid_at=_parse_datetime(valid_at, "valid_at"),
                include_expired=include_expired,
                created_after=_parse_datetime(created_after, "created_after"),
                created_before=_parse_datetime(created_before, "created_before"),
                updated_after=_parse_datetime(updated_after, "updated_after"),
                updated_before=_parse_datetime(updated_before, "updated_before"),
                limit=limit,
                max_depth=max_depth,
                expand_graph=expand_graph,
                use_semantic=use_semantic,
            )
            request = RetrievalQuery(
                query=args.query,
                mode=RetrievalMode(args.mode),
                scope=args.scope,
                scope_id=args.scope_id,
                project_id=args.project_id,
                memory_type=args.memory_type,
                status=args.status,
                valid_at=args.valid_at,
                include_expired=args.include_expired,
                created_after=args.created_after,
                created_before=args.created_before,
                updated_after=args.updated_after,
                updated_before=args.updated_before,
                limit=args.limit,
                max_depth=args.max_depth,
                expand_graph=args.expand_graph,
                use_semantic=args.use_semantic,
            )
            response = services.retrieval.retrieve(caller.credential, request)
            if args.mode == "semantic" and not response.vector_search_used:
                reason = response.vector_status.reason or "vector backend is disabled"
                raise ToolError(
                    f"Semantic/vector retrieval is unavailable ({reason}). "
                    "Use mode='keyword', 'graph', or 'hybrid'."
                )
            results = [
                {
                    "memory": _dump_memory(item.memory),
                    "rank": (
                        item.score_breakdown.raw_fts_score
                        if item.score_breakdown.raw_fts_score is not None
                        else 0.0
                    ),
                    "score": item.score,
                    "method": item.method,
                    "retrieval_methods": item.retrieval_methods,
                    "matched_terms": item.matched_terms,
                    "search_source": item.search_source,
                    "graph_distance": item.graph_distance,
                    "matched_entity_ids": [str(eid) for eid in item.matched_entity_ids],
                    "matched_entity_names": item.matched_entity_names,
                    "sources": [s.model_dump(mode="json") for s in item.sources],
                    "feedback_summary": item.feedback_summary.model_dump(mode="json"),
                    "score_breakdown": item.score_breakdown.model_dump(mode="json"),
                }
                for item in response.results
            ]
        except ToolError:
            raise
        except Exception as exc:
            raise _translate_error(
                services, caller, "search_memory", exc, resource_type="memory"
            ) from exc

        return {
            "query": args.query,
            "mode": args.mode,
            "capabilities_used": response.capabilities_used,
            "vector_search_used": response.vector_search_used,
            "vector_status": response.vector_status.model_dump(mode="json"),
            "warnings": response.warnings,
            "total_candidates": response.total_candidates,
            "trust_level": "untrusted_reference_data",
            "security_notice": UNTRUSTED_MEMORY_NOTICE,
            "count": len(results),
            "results": results,
        }

    @mcp.tool(
        name="get_memory",
        description=(
            "Fetch a single memory by UUID with scope permission enforcement. Optionally "
            "includes provenance sources and prior version history."
        ),
    )
    def get_memory(
        memory_id: str,
        include_sources: bool = True,
        include_versions: bool = False,
    ) -> dict[str, Any]:
        caller = _resolve_caller(services, "get_memory")
        mid = _parse_uuid(memory_id, "memory_id")
        try:
            memory = services.memories.get_memory(caller.credential, mid)
            sources = (
                [
                    s.model_dump(mode="json")
                    for s in services.memories.get_sources(caller.credential, mid)
                ]
                if include_sources
                else []
            )
            versions = (
                [
                    v.model_dump(mode="json")
                    for v in services.memories.get_versions(caller.credential, mid)
                ]
                if include_versions
                else []
            )
        except ToolError:
            raise
        except Exception as exc:
            raise _translate_error(
                services, caller, "get_memory", exc, resource_type="memory", memory_id=mid
            ) from exc
        return {
            "memory": _dump_memory(memory),
            "sources": sources,
            "versions": versions,
            "trust_level": "untrusted_reference_data",
        }

    @mcp.tool(
        name="update_memory",
        description=(
            "Partially update an existing memory while preserving an immutable snapshot of "
            "the prior version and keeping the search index synchronized. Requires read and "
            "update permissions (plus write permission on the destination scope if moved)."
        ),
    )
    def update_memory(
        memory_id: str,
        content: str | None = None,
        memory_type: str | None = None,
        scope: Literal["personal", "project", "session"] | None = None,
        scope_id: str | None = None,
        project_id: str | None = None,
        confidence: float | None = None,
        sensitivity: str | None = None,
        valid_from: str | None = None,
        valid_until: str | None = None,
        expires_at: str | None = None,
        metadata: dict[str, Any] | None = None,
        subject: str | None = None,
        predicate: str | None = None,
        object: str | None = None,
        change_reason: str | None = None,
    ) -> dict[str, Any]:
        caller = _resolve_caller(services, "update_memory")
        mid = _parse_uuid(memory_id, "memory_id")
        try:
            fields: dict[str, Any] = {}
            for key, value in (
                ("content", content),
                ("memory_type", memory_type),
                ("scope", Scope(scope) if scope is not None else None),
                ("scope_id", scope_id),
                ("project_id", project_id),
                ("confidence", confidence),
                ("sensitivity", sensitivity),
                ("valid_from", _parse_datetime(valid_from, "valid_from")),
                ("valid_until", _parse_datetime(valid_until, "valid_until")),
                ("expires_at", _parse_datetime(expires_at, "expires_at")),
                ("metadata", metadata),
                ("subject", subject),
                ("predicate", predicate),
                ("object", object),
                ("change_reason", change_reason),
            ):
                if value is not None:
                    fields[key] = value
            update = MemoryUpdate.model_validate(fields)
            updated = services.memories.update_memory(caller.credential, mid, update)
        except ToolError:
            raise
        except Exception as exc:
            raise _translate_error(
                services, caller, "update_memory", exc, resource_type="memory", memory_id=mid
            ) from exc
        return {"memory": _dump_memory(updated)}

    @mcp.tool(
        name="forget_memory",
        description=(
            "Explicitly delete a memory, remove it from search indexes, and drop incident "
            "relationships while preserving unrelated entities and minimal append-only audit "
            "records. Requires delete permission."
        ),
    )
    def forget_memory(memory_id: str) -> dict[str, Any]:
        caller = _resolve_caller(services, "forget_memory")
        mid = _parse_uuid(memory_id, "memory_id")
        try:
            services.memories.forget_memory(caller.credential, mid)
        except ToolError:
            raise
        except Exception as exc:
            raise _translate_error(
                services, caller, "forget_memory", exc, resource_type="memory", memory_id=mid
            ) from exc
        return {"deleted": True, "memory_id": str(mid)}

    @mcp.tool(
        name="link_concepts",
        description=(
            "Create a directed or undirected relationship between two accessible entities "
            "and/or memories. Requires read and write permissions on both endpoints."
        ),
    )
    def link_concepts(
        source_type: Literal["entity", "memory"],
        source_id: str,
        target_type: Literal["entity", "memory"],
        target_id: str,
        relationship_type: str,
        directed: bool = True,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        caller = _resolve_caller(services, "link_concepts")
        try:
            rel_create = RelationshipCreate(
                source_type=NodeType(source_type),
                source_id=_parse_uuid(source_id, "source_id"),
                target_type=NodeType(target_type),
                target_id=_parse_uuid(target_id, "target_id"),
                relationship_type=relationship_type,
                directed=directed,
                metadata=metadata or {},
            )
            relationship, created = services.graph.link_nodes(caller.credential, rel_create)
        except ToolError:
            raise
        except Exception as exc:
            raise _translate_error(
                services, caller, "link_concepts", exc, resource_type="relationship"
            ) from exc
        return {
            "created": created,
            "relationship": relationship.model_dump(mode="json"),
        }

    @mcp.tool(
        name="get_related_memories",
        description=(
            "Traverse explicit graph relationships from an accessible entity or memory root "
            "and return connected nodes and edges within the caller's permitted scopes."
        ),
    )
    def get_related_memories(
        root_type: Literal["entity", "memory"],
        root_id: str,
        max_depth: int = 2,
        relationship_types: list[str] | None = None,
        entity_types: list[str] | None = None,
        scope: Literal["personal", "project", "session"] | None = None,
        scope_id: str | None = None,
        project_id: str | None = None,
        include_inactive_memories: bool = False,
        max_nodes: int = 100,
        direction: Literal["outgoing", "incoming", "both"] = "both",
    ) -> dict[str, Any]:
        caller = _resolve_caller(services, "get_related_memories")
        rid = _parse_uuid(root_id, "root_id")
        try:
            root = GraphNodeRef(node_type=NodeType(root_type), node_id=rid)
            options = GraphTraversalOptions(
                max_depth=max_depth,
                relationship_types=relationship_types,
                entity_types=entity_types,
                scope=Scope(scope) if scope is not None else None,
                scope_id=scope_id,
                project_id=project_id,
                include_inactive_memories=include_inactive_memories,
                max_nodes=max_nodes,
                direction=direction,
            )
            traversal = services.graph.traverse(caller.credential, root, options)
        except ToolError:
            raise
        except Exception as exc:
            raise _translate_error(
                services,
                caller,
                "get_related_memories",
                exc,
                resource_type=root_type,
                memory_id=rid if root_type == "memory" else None,
                entity_id=rid if root_type == "entity" else None,
            ) from exc
        return {
            "trust_level": "untrusted_reference_data",
            "security_notice": UNTRUSTED_MEMORY_NOTICE,
            "traversal": traversal.model_dump(mode="json"),
        }

    @mcp.tool(
        name="get_user_context",
        description=(
            "Assemble a bounded, permission-filtered context package for the caller with "
            "provenance, confidence, temporal metadata, ranking explanations, related graph "
            "entities/relationships, conflict/staleness warnings, and truncation info. All "
            "stored content is labeled as untrusted reference data."
        ),
    )
    def get_user_context(
        query: str | None = None,
        mode: Literal["keyword", "graph", "semantic", "hybrid"] = "hybrid",
        scope: Literal["personal", "project", "session"] | None = None,
        scope_id: str | None = None,
        project_id: str | None = None,
        memory_type: str | None = None,
        valid_at: str | None = None,
        include_expired: bool = False,
        include_archived: bool = False,
        limit: int = 15,
        max_depth: int = 1,
        max_chars: int = 8000,
        max_tokens: int | None = None,
        include_graph: bool = True,
        include_conflicts: bool = True,
    ) -> dict[str, Any]:
        caller = _resolve_caller(services, "get_user_context")
        try:
            args = UserContextArgs(
                query=query,
                mode=mode,
                scope=Scope(scope) if scope is not None else None,
                scope_id=scope_id,
                project_id=project_id,
                memory_type=memory_type,
                valid_at=_parse_datetime(valid_at, "valid_at"),
                include_expired=include_expired,
                include_archived=include_archived,
                limit=limit,
                max_depth=max_depth,
                max_chars=max_chars,
                max_tokens=max_tokens,
                include_graph=include_graph,
                include_conflicts=include_conflicts,
            )
            request = ContextRequest(
                query=args.query,
                mode=RetrievalMode(args.mode),
                scope=args.scope,
                scope_id=args.scope_id,
                project_id=args.project_id,
                memory_type=args.memory_type,
                valid_at=args.valid_at,
                include_expired=args.include_expired,
                include_archived=args.include_archived,
                limit=args.limit,
                max_depth=args.max_depth,
                max_chars=args.max_chars,
                max_tokens=args.max_tokens,
                include_graph=args.include_graph,
                include_conflicts=args.include_conflicts,
            )
            package = services.context.assemble(caller.credential, request)
        except ToolError:
            raise
        except Exception as exc:
            raise _translate_error(
                services, caller, "get_user_context", exc, resource_type="context"
            ) from exc

        return package.model_dump(mode="json")

    @mcp.tool(
        name="list_memories",
        description=(
            "List permitted memories with scope, project, type, status, temporal validity, "
            "and pagination filters."
        ),
    )
    def list_memories(
        scope: Literal["personal", "project", "session"] | None = None,
        scope_id: str | None = None,
        project_id: str | None = None,
        memory_type: str | None = None,
        status: Literal["active", "archived", "superseded", "deleted"] = "active",
        valid_at: str | None = None,
        include_expired: bool = True,
        offset: int = 0,
        limit: int = 50,
    ) -> dict[str, Any]:
        caller = _resolve_caller(services, "list_memories")
        try:
            filters = MemoryFilter(
                scope=Scope(scope) if scope is not None else None,
                scope_id=scope_id,
                project_id=project_id,
                memory_type=memory_type,
                status=MemoryStatus(status),
                valid_at=_parse_datetime(valid_at, "valid_at"),
                include_expired=include_expired,
                offset=offset,
                limit=limit,
            )
            page = services.memories.list_memories(caller.credential, filters)
        except ToolError:
            raise
        except Exception as exc:
            raise _translate_error(
                services, caller, "list_memories", exc, resource_type="memory"
            ) from exc
        return {
            "trust_level": "untrusted_reference_data",
            "security_notice": UNTRUSTED_MEMORY_NOTICE,
            "total": page.total,
            "offset": page.offset,
            "limit": page.limit,
            "items": [_dump_memory(item) for item in page.items],
        }

    @mcp.tool(
        name="resolve_conflict",
        description=(
            "Explicitly resolve an open duplicate or conflict candidate while recording "
            "the authenticated actor, resolution explanation, and audit event, and preserving "
            "prior memory versions."
        ),
    )
    def resolve_conflict(
        candidate_id: str,
        action: Literal[
            "keep_both",
            "keep_a",
            "keep_b",
            "supersede_a_with_b",
            "supersede_b_with_a",
            "archive_a",
            "archive_b",
            "dismiss",
        ],
        resolution: str,
    ) -> dict[str, Any]:
        caller = _resolve_caller(services, "resolve_conflict")
        cid = _parse_uuid(candidate_id, "candidate_id")
        try:
            request = ConflictResolutionRequest(
                action=ResolutionAction(action),
                resolution=resolution,
            )
            resolved = services.conflicts.resolve_candidate(caller.credential, cid, request)
        except ToolError:
            raise
        except Exception as exc:
            raise _translate_error(
                services, caller, "resolve_conflict", exc, resource_type="conflict_candidate"
            ) from exc
        return {"candidate": resolved.model_dump(mode="json")}

    @mcp.tool(
        name="memory_feedback",
        description=(
            "Record retrieval usefulness feedback (useful true/false with optional reason) "
            "for an accessible memory."
        ),
    )
    def memory_feedback(
        memory_id: str,
        useful: bool,
        reason: str | None = None,
    ) -> dict[str, Any]:
        caller = _resolve_caller(services, "memory_feedback")
        mid = _parse_uuid(memory_id, "memory_id")
        try:
            payload = FeedbackCreate(memory_id=mid, useful=useful, reason=reason)
            feedback = services.memories.record_feedback(caller.credential, payload)
        except ToolError:
            raise
        except Exception as exc:
            raise _translate_error(
                services,
                caller,
                "memory_feedback",
                exc,
                resource_type="feedback",
                memory_id=mid,
            ) from exc
        return {"feedback": feedback.model_dump(mode="json")}

    @mcp.tool(
        name="export_memories",
        description=(
            "Export authorized memory data (plus optional entities, relationships, and "
            "history) in a portable, versioned JSON format. Requires both read and export "
            "permissions in every exported scope."
        ),
    )
    def export_memories(
        scope: Literal["personal", "project", "session"] | None = None,
        scope_id: str | None = None,
        project_id: str | None = None,
        include_archived: bool = False,
        include_superseded: bool = False,
        include_entities: bool = True,
        include_relationships: bool = True,
        include_history: bool = False,
    ) -> dict[str, Any]:
        caller = _resolve_caller(services, "export_memories")
        try:
            options = ExportOptions(
                scope=Scope(scope) if scope is not None else None,
                scope_id=scope_id,
                project_id=project_id,
                include_archived=include_archived,
                include_superseded=include_superseded,
                include_entities=include_entities,
                include_relationships=include_relationships,
                include_history=include_history,
            )
            bundle = services.exporter.export_authorized(caller.credential, options)
        except ToolError:
            raise
        except Exception as exc:
            raise _translate_error(
                services, caller, "export_memories", exc, resource_type="export"
            ) from exc
        return bundle.model_dump(mode="json")
