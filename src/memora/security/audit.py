"""Append-only security audit event helpers that never record secrets or memory content."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from memora.database.connection import Database
from memora.repositories.permissions import insert_audit_event, utc_now_str

logger = logging.getLogger("memora.security.audit")


def record_audit_event(
    database: Database,
    event_type: str,
    actor_agent_id: uuid.UUID | None,
    details: dict[str, Any] | None = None,
    *,
    memory_id: uuid.UUID | str | None = None,
    entity_id: uuid.UUID | str | None = None,
    relationship_id: uuid.UUID | str | None = None,
) -> None:
    """Persist an append-only audit event without logging secrets or raw memory content."""
    now = utc_now_str()
    safe_details = dict(details) if details is not None else {}
    with database.transaction() as connection:
        insert_audit_event(
            connection,
            event_type,
            actor_agent_id,
            safe_details,
            now,
            memory_id=str(memory_id) if memory_id is not None else None,
            entity_id=str(entity_id) if entity_id is not None else None,
            relationship_id=str(relationship_id) if relationship_id is not None else None,
        )


def record_auth_failure(
    database: Database,
    *,
    transport: str,
    reason: str,
    operation: str | None = None,
) -> None:
    """Record an authentication failure without ever logging credentials or tokens."""
    details: dict[str, Any] = {
        "transport": transport,
        "reason": reason,
    }
    if operation is not None:
        details["operation"] = operation
    logger.warning(
        "Authentication failure (transport=%s, reason=%s, operation=%s)",
        transport,
        reason,
        operation or "unknown",
    )
    record_audit_event(database, "auth.failed", None, details)


def record_access_denied(
    database: Database,
    actor_agent_id: uuid.UUID | None,
    *,
    transport: str,
    operation: str,
    resource_type: str | None = None,
    memory_id: uuid.UUID | str | None = None,
    entity_id: uuid.UUID | str | None = None,
) -> None:
    """Record an authorization denial without leaking target scope or content."""
    details: dict[str, Any] = {
        "transport": transport,
        "operation": operation,
    }
    if resource_type is not None:
        details["resource_type"] = resource_type
    logger.warning(
        "Authorization denied (actor=%s, transport=%s, operation=%s)",
        actor_agent_id,
        transport,
        operation,
    )
    record_audit_event(
        database,
        "auth.access_denied",
        actor_agent_id,
        details,
        memory_id=memory_id,
        entity_id=entity_id,
    )
