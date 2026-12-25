"""Filtered, paginated entity listing endpoint."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from memora.api.dependencies import get_services, require_caller, translate_error
from memora.models.entity import EntityFilter
from memora.models.memory import Scope
from memora.security.identity import CallerIdentity

router = APIRouter(prefix="/entities", tags=["entities"])


@router.get("")
def list_entities(
    request: Request,
    scope: Scope | None = None,
    scope_id: str | None = Query(default=None, min_length=1, max_length=256),
    project_id: str | None = Query(default=None, min_length=1, max_length=256),
    entity_type: str | None = Query(default=None, min_length=1, max_length=64),
    query: str | None = Query(default=None, min_length=1, max_length=256),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    caller: CallerIdentity = Depends(require_caller),  # noqa: B008
) -> dict[str, Any]:
    services = get_services(request)
    try:
        page = services.graph.list_entities(
            caller.credential,
            EntityFilter(
                scope=scope,
                scope_id=scope_id,
                project_id=project_id,
                entity_type=entity_type,
                query=query,
                offset=offset,
                limit=limit,
            ),
        )
    except Exception as exc:
        raise translate_error(
            services, caller, "api.GET./api/entities", exc, resource_type="entity"
        ) from exc
    return page.model_dump(mode="json")
