"""Shared FastAPI dependencies, service container, auth resolution, and error translation."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import Header, HTTPException, Request, status
from pydantic import ValidationError

from memora.config import Settings
from memora.database.connection import Database
from memora.repositories.agents import AgentRepository, InvalidAgentIdentity
from memora.repositories.entities import EntityConflict, EntityNotFound
from memora.repositories.memories import IdempotencyConflict, MemoryNotFound
from memora.repositories.permissions import AccessDenied
from memora.repositories.relationships import RelationshipNotFound
from memora.search.base import VectorBackendUnavailable
from memora.security.audit import record_access_denied
from memora.security.identity import CallerIdentity, IdentityResolver
from memora.services.conflict_service import ConflictNotFound, ConflictService, InvalidConflictState
from memora.services.context_service import ContextService
from memora.services.graph_service import GraphService
from memora.services.import_export import ExportService, ImportCollisionError, ImportService
from memora.services.lifecycle_service import InvalidStateTransition, LifecycleService
from memora.services.memory_service import MemoryService
from memora.services.retrieval_service import RetrievalService


@dataclass(frozen=True)
class ApiServices:
    """Shared domain service instances wired into the FastAPI application."""

    database: Database
    settings: Settings
    identity: IdentityResolver
    agents: AgentRepository
    memories: MemoryService
    retrieval: RetrievalService
    context: ContextService
    graph: GraphService
    lifecycle: LifecycleService
    conflicts: ConflictService
    exporter: ExportService
    importer: ImportService


def get_services(request: Request) -> ApiServices:
    services: ApiServices = request.app.state.services
    return services


def extract_bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    parts = authorization.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


def require_caller(
    request: Request,
    authorization: str | None = Header(default=None),
) -> CallerIdentity:
    """Authenticate an HTTP management API caller via Bearer token."""
    services = get_services(request)
    token = extract_bearer_token(authorization)
    operation = f"api.{request.method}.{request.url.path}"
    try:
        return services.identity.resolve_http_token(token, operation=operation)
    except InvalidAgentIdentity as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


def parse_uuid(value: str, label: str = "id") -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {label}: expected a valid UUID",
        ) from exc


def parse_datetime_param(value: str | None, label: str) -> datetime | None:
    if value is None:
        return None
    normalized = value.strip()
    if not normalized:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"{label} must not be blank",
        )
    if normalized.endswith("Z"):
        normalized = f"{normalized[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {label}: expected an ISO-8601 UTC timestamp",
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {label}: timestamp must include a timezone (e.g. Z or +00:00)",
        )
    return parsed.astimezone(UTC)


def translate_error(
    services: ApiServices,
    caller: CallerIdentity | None,
    operation: str,
    exc: Exception,
    *,
    resource_type: str | None = None,
    memory_id: uuid.UUID | None = None,
    entity_id: uuid.UUID | None = None,
) -> HTTPException:
    """Convert domain exceptions into safe, consistent HTTP status errors."""
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, InvalidAgentIdentity):
        return HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        )
    if isinstance(exc, AccessDenied):
        record_access_denied(
            services.database,
            caller.agent.id if caller is not None else None,
            transport="http",
            operation=operation,
            resource_type=resource_type,
            memory_id=memory_id,
            entity_id=entity_id,
        )
        return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    if isinstance(exc, (MemoryNotFound, EntityNotFound, RelationshipNotFound, ConflictNotFound)):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, (IdempotencyConflict, EntityConflict, ImportCollisionError)):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(
        exc,
        (
            InvalidStateTransition,
            InvalidConflictState,
            VectorBackendUnavailable,
            ValidationError,
            ValueError,
        ),
    ):
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Operation failed due to an unexpected internal error",
    )
