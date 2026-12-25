"""Read-only FastMCP resources with caller authentication and scope enforcement."""

from __future__ import annotations

import json
import uuid
from typing import TYPE_CHECKING, Any

from fastmcp import FastMCP
from fastmcp.exceptions import ResourceError

from memora.database.migrations import get_schema_version
from memora.models.memory import MemoryFilter, MemoryStatus
from memora.repositories.agents import InvalidAgentIdentity
from memora.repositories.entities import EntityNotFound
from memora.repositories.memories import MemoryNotFound
from memora.repositories.permissions import AccessDenied
from memora.security.audit import record_access_denied
from memora.security.identity import CallerIdentity

if TYPE_CHECKING:
    from memora.mcp.server import MemoraServices


def _resolve_caller(services: MemoraServices, resource_name: str) -> CallerIdentity:
    try:
        return services.identity.resolve_current(operation=f"mcp.resource.{resource_name}")
    except InvalidAgentIdentity as exc:
        raise ResourceError(f"Authentication required: {exc}") from exc


def _dump_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)


def register_resources(mcp: FastMCP, services: MemoraServices) -> None:
    """Register read-only status, caller scope summary, memory, and entity resources."""

    @mcp.resource(
        "memora://status",
        name="memora_status",
        description=(
            "Memora service status, active retrieval capabilities, and caller memory count."
        ),
        mime_type="application/json",
    )
    def memora_status() -> str:
        caller = _resolve_caller(services, "status")
        connection = services.database.connect()
        try:
            schema_version = get_schema_version(connection)
        finally:
            connection.close()

        # Report only the caller's accessible active count (never leak global totals).
        accessible = services.memories.list_memories(
            caller.credential,
            MemoryFilter(status=MemoryStatus.ACTIVE, limit=1),
        )
        capabilities = services.retrieval.capabilities()
        return _dump_json(
            {
                "service": "memora",
                "schema_version": schema_version,
                "transport": caller.transport,
                "accessible_active_memories": accessible.total,
                "capabilities": capabilities,
            }
        )

    @mcp.resource(
        "memora://caller/scopes",
        name="caller_scopes",
        description="Authenticated caller identity metadata and permitted scope summary.",
        mime_type="application/json",
    )
    def caller_scopes() -> str:
        caller = _resolve_caller(services, "caller_scopes")
        permissions = services.agents.list_permissions(caller.agent.id)
        return _dump_json(
            {
                "agent": caller.agent.model_dump(mode="json"),
                "transport": caller.transport,
                "permissions": [
                    {
                        "scope": perm.scope.value,
                        "scope_id": perm.scope_id,
                        "operation": perm.operation.value,
                        "granted": perm.granted,
                    }
                    for perm in permissions
                ],
            }
        )

    @mcp.resource(
        "memora://memories/{memory_id}",
        name="memory_by_id",
        description="Read a single permitted memory by UUID, including provenance metadata.",
        mime_type="application/json",
    )
    def memory_by_id(memory_id: str) -> str:
        caller = _resolve_caller(services, "memory_by_id")
        try:
            mid = uuid.UUID(memory_id)
        except ValueError as exc:
            raise ResourceError("Invalid memory_id: expected a valid UUID") from exc
        try:
            memory = services.memories.get_memory(caller.credential, mid)
            sources = services.memories.get_sources(caller.credential, mid)
        except AccessDenied as exc:
            record_access_denied(
                services.database,
                caller.agent.id,
                transport=caller.transport,
                operation="mcp.resource.memory_by_id",
                resource_type="memory",
                memory_id=mid,
            )
            raise ResourceError(str(exc)) from exc
        except MemoryNotFound as exc:
            raise ResourceError(str(exc)) from exc
        return _dump_json(
            {
                "trust_level": "untrusted_reference_data",
                "memory": memory.model_dump(mode="json"),
                "sources": [s.model_dump(mode="json") for s in sources],
            }
        )

    @mcp.resource(
        "memora://entities/{entity_id}",
        name="entity_by_id",
        description="Read a single permitted entity by UUID.",
        mime_type="application/json",
    )
    def entity_by_id(entity_id: str) -> str:
        caller = _resolve_caller(services, "entity_by_id")
        try:
            eid = uuid.UUID(entity_id)
        except ValueError as exc:
            raise ResourceError("Invalid entity_id: expected a valid UUID") from exc
        try:
            entity = services.graph.get_entity(caller.credential, eid)
        except AccessDenied as exc:
            record_access_denied(
                services.database,
                caller.agent.id,
                transport=caller.transport,
                operation="mcp.resource.entity_by_id",
                resource_type="entity",
                entity_id=eid,
            )
            raise ResourceError(str(exc)) from exc
        except EntityNotFound as exc:
            raise ResourceError(str(exc)) from exc
        return _dump_json(
            {
                "trust_level": "untrusted_reference_data",
                "entity": entity.model_dump(mode="json"),
            }
        )
