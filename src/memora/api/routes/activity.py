"""Filtered, paginated audit/activity log endpoint with secret-key redaction."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from memora.api.dependencies import get_services, parse_datetime_param, parse_uuid, require_caller
from memora.security.identity import CallerIdentity

router = APIRouter(prefix="/activity", tags=["activity"])

_REDACTED_KEYS = frozenset(
    {"token", "secret", "password", "credential", "credential_hash", "authorization", "api_key"}
)


def _redact_details(raw: Any) -> Any:
    if isinstance(raw, dict):
        return {
            str(k): ("[REDACTED]" if str(k).casefold() in _REDACTED_KEYS else _redact_details(v))
            for k, v in raw.items()
        }
    if isinstance(raw, list):
        return [_redact_details(item) for item in raw]
    return raw


@router.get("")
def list_activity(
    request: Request,
    event_type: str | None = Query(default=None, min_length=1, max_length=128),
    actor_agent_id: str | None = None,
    memory_id: str | None = None,
    entity_id: str | None = None,
    since: str | None = None,
    until: str | None = None,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    caller: CallerIdentity = Depends(require_caller),  # noqa: B008
) -> dict[str, Any]:
    services = get_services(request)
    is_admin = services.agents.is_admin_agent(caller.agent.id)

    where: list[str] = []
    params: list[Any] = []
    if not is_admin:
        # Scoped agents see only their own activity events.
        where.append("actor_agent_id = ?")
        params.append(str(caller.agent.id))
    elif actor_agent_id is not None:
        where.append("actor_agent_id = ?")
        params.append(str(parse_uuid(actor_agent_id, "actor_agent_id")))

    if event_type is not None:
        where.append("event_type = ?")
        params.append(event_type)
    if memory_id is not None:
        where.append("memory_id = ?")
        params.append(str(parse_uuid(memory_id, "memory_id")))
    if entity_id is not None:
        where.append("entity_id = ?")
        params.append(str(parse_uuid(entity_id, "entity_id")))
    if since is not None:
        since_dt = parse_datetime_param(since, "since")
        if since_dt is not None:
            where.append("created_at >= ?")
            params.append(since_dt.isoformat(timespec="microseconds").replace("+00:00", "Z"))
    if until is not None:
        until_dt = parse_datetime_param(until, "until")
        if until_dt is not None:
            where.append("created_at <= ?")
            params.append(until_dt.isoformat(timespec="microseconds").replace("+00:00", "Z"))

    where_sql = f"WHERE {' AND '.join(where)}" if where else ""
    connection = services.database.connect()
    try:
        total = int(
            connection.execute(
                f"SELECT COUNT(*) FROM audit_events {where_sql}",
                params,
            ).fetchone()[0]
        )
        rows = connection.execute(
            f"SELECT id, event_type, actor_agent_id, memory_id, entity_id, relationship_id, "
            f"details, created_at FROM audit_events {where_sql} "
            "ORDER BY created_at DESC, id ASC LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
    finally:
        connection.close()

    items = [
        {
            "id": str(row["id"]),
            "event_type": str(row["event_type"]),
            "actor_agent_id": row["actor_agent_id"],
            "memory_id": row["memory_id"],
            "entity_id": row["entity_id"],
            "relationship_id": row["relationship_id"],
            "details": _redact_details(json.loads(str(row["details"]))),
            "created_at": str(row["created_at"]),
        }
        for row in rows
    ]
    return {"total": total, "offset": offset, "limit": limit, "items": items}
