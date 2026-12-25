"""Registered agents and permission summary endpoints (never exposing credentials)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from memora.api.dependencies import get_services, parse_uuid, require_caller, translate_error
from memora.models.memory import PermissionOperation, Scope
from memora.security.audit import record_access_denied
from memora.security.identity import CallerIdentity

router = APIRouter(prefix="/agents", tags=["agents"])


class PermissionUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: Scope
    scope_id: str | None = Field(default=None, min_length=1, max_length=256)
    operation: PermissionOperation
    granted: bool = True


@router.get("")
def list_agents(
    request: Request,
    caller: CallerIdentity = Depends(require_caller),  # noqa: B008
) -> dict[str, Any]:
    """List registered agents and permissions without ever returning secrets or hashes."""
    services = get_services(request)
    is_admin = services.agents.is_admin_agent(caller.agent.id)
    agents = services.agents.list_agents() if is_admin else [caller.agent]
    items: list[dict[str, Any]] = []
    for agent in agents:
        perms = services.agents.list_permissions(agent.id)
        items.append(
            {
                "agent": agent.model_dump(mode="json"),
                "permissions": [
                    {
                        "id": str(p.id),
                        "scope": p.scope.value,
                        "scope_id": p.scope_id,
                        "operation": p.operation.value,
                        "granted": p.granted,
                        "created_at": p.created_at.isoformat(),
                    }
                    for p in perms
                ],
            }
        )
    return {"total": len(items), "items": items}


@router.put("/{agent_id}/permissions")
def update_agent_permission(
    agent_id: str,
    payload: PermissionUpdateRequest,
    request: Request,
    caller: CallerIdentity = Depends(require_caller),  # noqa: B008
) -> dict[str, Any]:
    """Explicitly grant or revoke an agent permission (admin callers only)."""
    services = get_services(request)
    if not services.agents.is_admin_agent(caller.agent.id):
        record_access_denied(
            services.database,
            caller.agent.id,
            transport="http",
            operation="api.PUT./api/agents/{id}/permissions",
            resource_type="agent_permission",
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only unrestricted admin agents may modify agent permissions.",
        )

    target_id = parse_uuid(agent_id, "agent_id")
    if services.agents.get_agent(target_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found")

    try:
        perm = services.agents.set_permission_by_actor(
            caller.agent.id,
            target_id,
            payload.scope,
            payload.operation,
            scope_id=payload.scope_id,
            granted=payload.granted,
        )
    except Exception as exc:
        raise translate_error(
            services,
            caller,
            "api.PUT./api/agents/{id}/permissions",
            exc,
            resource_type="agent_permission",
        ) from exc
    return {"permission": perm.model_dump(mode="json")}
