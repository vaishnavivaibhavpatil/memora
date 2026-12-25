from __future__ import annotations

import hashlib
import json
import sqlite3
import unicodedata
import uuid
from datetime import UTC, datetime
from typing import Any

from memora.models.memory import PermissionOperation, Scope
from memora.repositories.agents import InvalidAgentIdentity


class AccessDenied(PermissionError):
    """Raised when an agent does not have the requested scope permission."""


def require_permission(
    connection: sqlite3.Connection,
    agent_id: uuid.UUID,
    operation: PermissionOperation,
    scope: Scope,
    scope_id: str,
) -> None:
    """Verify an agent is active and explicitly permitted for an operation in a scope."""
    agent_exists = connection.execute(
        "SELECT 1 FROM agents WHERE id = ? AND is_active = 1", (str(agent_id),)
    ).fetchone()
    if agent_exists is None:
        raise InvalidAgentIdentity("Agent identity is no longer active")
    rows = connection.execute(
        "SELECT granted FROM agent_permissions WHERE agent_id = ? AND scope = ? "
        "AND operation = ? AND (scope_id IS NULL OR scope_id = ?)",
        (str(agent_id), scope.value, operation.value, scope_id),
    ).fetchall()
    if not rows or any(not row["granted"] for row in rows):
        raise AccessDenied(
            f"Agent is not permitted to {operation.value} {scope.value} memory in this scope"
        )


def has_permission(
    connection: sqlite3.Connection,
    agent_id: uuid.UUID,
    operation: PermissionOperation,
    scope: Scope,
    scope_id: str,
) -> bool:
    """Non-raising scope permission check for filtering graph edges and candidates."""
    agent_exists = connection.execute(
        "SELECT 1 FROM agents WHERE id = ? AND is_active = 1", (str(agent_id),)
    ).fetchone()
    if agent_exists is None:
        return False
    rows = connection.execute(
        "SELECT granted FROM agent_permissions WHERE agent_id = ? AND scope = ? "
        "AND operation = ? AND (scope_id IS NULL OR scope_id = ?)",
        (str(agent_id), scope.value, operation.value, scope_id),
    ).fetchall()
    return bool(rows) and all(bool(row["granted"]) for row in rows)


def permission_predicate(table_alias: str, operation: PermissionOperation | str) -> str:
    """Return a SQLite WHERE fragment enforcing explicit grants and exact-scope denies."""
    op = PermissionOperation(operation).value
    return (
        "EXISTS (SELECT 1 FROM agents AS a WHERE a.id = ? AND a.is_active = 1) "
        f"AND EXISTS (SELECT 1 FROM agent_permissions AS p WHERE p.agent_id = ? "
        f"AND p.scope = {table_alias}.scope AND p.operation = '{op}' "
        f"AND (p.scope_id IS NULL OR p.scope_id = {table_alias}.scope_id) "
        "AND p.granted = 1) "
        f"AND NOT EXISTS (SELECT 1 FROM agent_permissions AS d WHERE d.agent_id = ? "
        f"AND d.scope = {table_alias}.scope AND d.operation = '{op}' "
        f"AND (d.scope_id IS NULL OR d.scope_id = {table_alias}.scope_id) "
        "AND d.granted = 0)"
    )


def permission_params(agent_id: uuid.UUID) -> tuple[str, str, str]:
    aid = str(agent_id)
    return (aid, aid, aid)


def utc_now_str() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def format_timestamp(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def normalize_text(content: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", content).casefold().split())


def content_hash(content: str) -> str:
    return hashlib.sha256(normalize_text(content).encode("utf-8")).hexdigest()


def canonicalize_name(name: str) -> str:
    return normalize_text(name)


def insert_audit_event(
    connection: sqlite3.Connection,
    event_type: str,
    actor_agent_id: uuid.UUID | None,
    details: dict[str, Any],
    created_at: str,
    *,
    memory_id: str | None = None,
    entity_id: str | None = None,
    relationship_id: str | None = None,
) -> None:
    connection.execute(
        "INSERT INTO audit_events "
        "(id, event_type, actor_agent_id, memory_id, entity_id, relationship_id, "
        "details, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            str(uuid.uuid4()),
            event_type,
            str(actor_agent_id) if actor_agent_id is not None else None,
            memory_id,
            entity_id,
            relationship_id,
            json_dumps(details),
            created_at,
        ),
    )
