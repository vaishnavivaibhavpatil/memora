"""Versioned JSON import (with dry-run preview) and authorized export endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict

from memora.api.dependencies import get_services, require_caller, translate_error
from memora.models.memory import Scope
from memora.security.identity import CallerIdentity
from memora.services.import_export import CollisionStrategy, ExportOptions, ImportOptions

router = APIRouter(tags=["import-export"])


class ImportApiRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bundle: dict[str, Any]
    dry_run: bool = False
    collision_strategy: CollisionStrategy = CollisionStrategy.SKIP


@router.post("/import")
def import_memories(
    payload: ImportApiRequest,
    request: Request,
    caller: CallerIdentity = Depends(require_caller),  # noqa: B008
) -> dict[str, Any]:
    services = get_services(request)
    try:
        report = services.importer.import_bundle(
            caller.credential,
            payload.bundle,
            ImportOptions(
                dry_run=payload.dry_run,
                collision_strategy=payload.collision_strategy,
            ),
        )
    except Exception as exc:
        raise translate_error(
            services, caller, "api.POST./api/import", exc, resource_type="import"
        ) from exc
    return report.model_dump(mode="json")


@router.get("/export")
def export_memories(
    request: Request,
    scope: Scope | None = None,
    scope_id: str | None = Query(default=None, min_length=1, max_length=256),
    project_id: str | None = Query(default=None, min_length=1, max_length=256),
    include_archived: bool = False,
    include_superseded: bool = False,
    include_entities: bool = True,
    include_relationships: bool = True,
    include_history: bool = False,
    caller: CallerIdentity = Depends(require_caller),  # noqa: B008
) -> dict[str, Any]:
    services = get_services(request)
    try:
        bundle = services.exporter.export_authorized(
            caller.credential,
            ExportOptions(
                scope=scope,
                scope_id=scope_id,
                project_id=project_id,
                include_archived=include_archived,
                include_superseded=include_superseded,
                include_entities=include_entities,
                include_relationships=include_relationships,
                include_history=include_history,
            ),
        )
    except Exception as exc:
        raise translate_error(
            services, caller, "api.GET./api/export", exc, resource_type="export"
        ) from exc
    return bundle.model_dump(mode="json")
