import hashlib
import secrets
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from memora.database.connection import Database
from memora.models.memory import Agent, AgentPermission, PermissionOperation, Scope


class InvalidAgentIdentity(PermissionError):
    """Raised when an agent credential is unknown or inactive."""


def _timestamp(value: datetime | None = None) -> str:
    current = value or datetime.now(UTC)
    return current.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _agent_from_row(row: sqlite3.Row) -> Agent:
    return Agent.model_validate(
        {
            "id": row["id"],
            "name": row["name"],
            "description": row["description"],
            "identity_type": row["identity_type"],
            "is_active": bool(row["is_active"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
    )


@dataclass(frozen=True)
class AgentCredential:
    agent: Agent
    token: str


class AgentRepository:
    """Manage local agent identities and scope grants."""

    def __init__(self, database: Database) -> None:
        self.database = database

    def register(self, name: str, description: str | None = None) -> AgentCredential:
        normalized_name = name.strip()
        if not normalized_name:
            raise ValueError("agent name must not be blank")
        if len(normalized_name) > 256:
            raise ValueError("agent name must be at most 256 characters")
        if description is not None and len(description) > 2048:
            raise ValueError("agent description must be at most 2048 characters")
        agent_id = str(uuid.uuid4())
        token = secrets.token_urlsafe(32)
        credential_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        now = _timestamp()
        with self.database.transaction() as connection:
            connection.execute(
                "INSERT INTO agents "
                "(id, name, description, identity_type, is_active, credential_hash, "
                "created_at, updated_at) VALUES (?, ?, ?, 'local-token', 1, ?, ?, ?)",
                (agent_id, normalized_name, description, credential_hash, now, now),
            )
            connection.execute(
                "INSERT INTO audit_events (id, event_type, actor_agent_id, details, created_at) "
                "VALUES (?, 'agent.registered', NULL, ?, ?)",
                (
                    str(uuid.uuid4()),
                    _json({"agent_id": agent_id}),
                    now,
                ),
            )
            row = connection.execute("SELECT * FROM agents WHERE id = ?", (agent_id,)).fetchone()
        return AgentCredential(agent=_agent_from_row(row), token=token)

    def resolve_identity(self, credential: str) -> Agent:
        if not credential or len(credential) > 512:
            raise InvalidAgentIdentity("A valid registered agent credential is required")
        credential_hash = hashlib.sha256(credential.encode("utf-8")).hexdigest()
        connection = self.database.connect()
        try:
            row = connection.execute(
                "SELECT * FROM agents WHERE credential_hash = ? AND is_active = 1",
                (credential_hash,),
            ).fetchone()
        finally:
            connection.close()
        if row is None:
            raise InvalidAgentIdentity("A valid registered agent credential is required")
        return _agent_from_row(row)

    def set_permission(
        self,
        agent_id: uuid.UUID,
        scope: Scope,
        operation: PermissionOperation,
        *,
        scope_id: str | None = None,
        granted: bool = True,
    ) -> AgentPermission:
        """Provision or revoke a grant for trusted local administration only."""
        if scope_id is not None and not scope_id.strip():
            raise ValueError("scope_id must not be blank when provided")
        now = _timestamp()
        with self.database.transaction() as connection:
            if (
                connection.execute(
                    "SELECT 1 FROM agents WHERE id = ? AND is_active = 1", (str(agent_id),)
                ).fetchone()
                is None
            ):
                raise ValueError("agent does not exist or is inactive")
            row = connection.execute(
                "SELECT id FROM agent_permissions WHERE agent_id = ? AND scope = ? "
                "AND scope_id IS ? AND operation = ?",
                (str(agent_id), scope.value, scope_id, operation.value),
            ).fetchone()
            if row:
                permission_id = row["id"]
                connection.execute(
                    "UPDATE agent_permissions SET granted = ?, created_at = ? WHERE id = ?",
                    (int(granted), now, permission_id),
                )
            else:
                permission_id = str(uuid.uuid4())
                connection.execute(
                    "INSERT INTO agent_permissions "
                    "(id, agent_id, scope, scope_id, operation, granted, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        permission_id,
                        str(agent_id),
                        scope.value,
                        scope_id,
                        operation.value,
                        int(granted),
                        now,
                    ),
                )
            connection.execute(
                "INSERT INTO audit_events (id, event_type, actor_agent_id, details, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    str(uuid.uuid4()),
                    "agent.permission_granted" if granted else "agent.permission_revoked",
                    None,
                    _json(
                        {
                            "agent_id": str(agent_id),
                            "scope": scope.value,
                            "scope_id": scope_id,
                            "operation": operation.value,
                        }
                    ),
                    now,
                ),
            )
            result = connection.execute(
                "SELECT * FROM agent_permissions WHERE id = ?", (permission_id,)
            ).fetchone()
        return AgentPermission.model_validate(dict(result))

    def list_permissions(self, agent_id: uuid.UUID) -> list[AgentPermission]:
        connection = self.database.connect()
        try:
            rows = connection.execute(
                "SELECT * FROM agent_permissions WHERE agent_id = ? ORDER BY scope, scope_id, "
                "operation",
                (str(agent_id),),
            ).fetchall()
        finally:
            connection.close()
        return [AgentPermission.model_validate(dict(row)) for row in rows]

    def list_agents(self) -> list[Agent]:
        """List registered agents without exposing credential hashes."""
        connection = self.database.connect()
        try:
            rows = connection.execute(
                "SELECT id, name, description, identity_type, is_active, created_at, updated_at "
                "FROM agents ORDER BY created_at ASC, id ASC"
            ).fetchall()
        finally:
            connection.close()
        return [_agent_from_row(row) for row in rows]

    def get_agent(self, agent_id: uuid.UUID) -> Agent | None:
        """Fetch one registered agent by ID without exposing credential hashes."""
        connection = self.database.connect()
        try:
            row = connection.execute(
                "SELECT id, name, description, identity_type, is_active, created_at, updated_at "
                "FROM agents WHERE id = ?",
                (str(agent_id),),
            ).fetchone()
        finally:
            connection.close()
        return _agent_from_row(row) if row is not None else None

    def is_admin_agent(self, agent_id: uuid.UUID) -> bool:
        """Return True iff an active agent holds unrestricted grants across all scopes/ops."""
        connection = self.database.connect()
        try:
            active = connection.execute(
                "SELECT 1 FROM agents WHERE id = ? AND is_active = 1", (str(agent_id),)
            ).fetchone()
            if active is None:
                return False
            rows = connection.execute(
                "SELECT scope, operation, granted FROM agent_permissions "
                "WHERE agent_id = ? AND scope_id IS NULL",
                (str(agent_id),),
            ).fetchall()
            granted_pairs = {(r["scope"], r["operation"]) for r in rows if bool(r["granted"])}
            denied_pairs = {(r["scope"], r["operation"]) for r in rows if not bool(r["granted"])}
        finally:
            connection.close()
        required = {(s.value, op.value) for s in Scope for op in PermissionOperation}
        return required <= granted_pairs and not (required & denied_pairs)

    def set_permission_by_actor(
        self,
        actor_agent_id: uuid.UUID,
        target_agent_id: uuid.UUID,
        scope: Scope,
        operation: PermissionOperation,
        *,
        scope_id: str | None = None,
        granted: bool = True,
    ) -> AgentPermission:
        """Update an agent permission while recording the acting admin agent in audit_events."""
        if scope_id is not None and not scope_id.strip():
            raise ValueError("scope_id must not be blank when provided")
        now = _timestamp()
        with self.database.transaction() as connection:
            if (
                connection.execute(
                    "SELECT 1 FROM agents WHERE id = ? AND is_active = 1", (str(target_agent_id),)
                ).fetchone()
                is None
            ):
                raise ValueError("agent does not exist or is inactive")
            row = connection.execute(
                "SELECT id FROM agent_permissions WHERE agent_id = ? AND scope = ? "
                "AND scope_id IS ? AND operation = ?",
                (str(target_agent_id), scope.value, scope_id, operation.value),
            ).fetchone()
            if row:
                permission_id = row["id"]
                connection.execute(
                    "UPDATE agent_permissions SET granted = ?, created_at = ? WHERE id = ?",
                    (int(granted), now, permission_id),
                )
            else:
                permission_id = str(uuid.uuid4())
                connection.execute(
                    "INSERT INTO agent_permissions "
                    "(id, agent_id, scope, scope_id, operation, granted, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        permission_id,
                        str(target_agent_id),
                        scope.value,
                        scope_id,
                        operation.value,
                        int(granted),
                        now,
                    ),
                )
            connection.execute(
                "INSERT INTO audit_events (id, event_type, actor_agent_id, details, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    str(uuid.uuid4()),
                    "agent.permission_granted" if granted else "agent.permission_revoked",
                    str(actor_agent_id),
                    _json(
                        {
                            "agent_id": str(target_agent_id),
                            "scope": scope.value,
                            "scope_id": scope_id,
                            "operation": operation.value,
                        }
                    ),
                    now,
                ),
            )
            result = connection.execute(
                "SELECT * FROM agent_permissions WHERE id = ?", (permission_id,)
            ).fetchone()
        return AgentPermission.model_validate(dict(result))


def _json(value: dict[str, Any]) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
