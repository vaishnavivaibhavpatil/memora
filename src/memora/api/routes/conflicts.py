"""Conflict and duplicate candidate listing and explicit resolution endpoints."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request

from memora.api.dependencies import get_services, parse_uuid, require_caller, translate_error
from memora.models.conflict import (
    CandidateType,
    ConflictResolutionRequest,
    ConflictStatus,
)
from memora.security.identity import CallerIdentity

router = APIRouter(prefix="/conflicts", tags=["conflicts"])


@router.get("")
def list_conflicts(
    request: Request,
    conflict_status: Annotated[ConflictStatus | None, Query(alias="status")] = None,
    candidate_type: CandidateType | None = None,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    caller: CallerIdentity = Depends(require_caller),  # noqa: B008
) -> dict[str, Any]:
    services = get_services(request)
    try:
        candidates = services.conflicts.list_candidates(
            caller.credential,
            status=conflict_status,
            candidate_type=candidate_type,
            offset=offset,
            limit=limit,
        )
    except Exception as exc:
        raise translate_error(
            services, caller, "api.GET./api/conflicts", exc, resource_type="conflict_candidate"
        ) from exc
    return {
        "offset": offset,
        "limit": limit,
        "count": len(candidates),
        "items": [c.model_dump(mode="json") for c in candidates],
    }


@router.post("/{candidate_id}/resolve")
def resolve_conflict(
    candidate_id: str,
    payload: ConflictResolutionRequest,
    request: Request,
    caller: CallerIdentity = Depends(require_caller),  # noqa: B008
) -> dict[str, Any]:
    services = get_services(request)
    cid = parse_uuid(candidate_id, "candidate_id")
    try:
        resolved = services.conflicts.resolve_candidate(caller.credential, cid, payload)
    except Exception as exc:
        raise translate_error(
            services,
            caller,
            "api.POST./api/conflicts/{id}/resolve",
            exc,
            resource_type="conflict_candidate",
        ) from exc
    return {"candidate": resolved.model_dump(mode="json")}
