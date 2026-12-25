from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any

from memora.database.connection import Database
from memora.models.entity import Entity, EntityCreate, EntityFilter
from memora.models.memory import PermissionOperation, Scope
from memora.repositories.permissions import (
    canonicalize_name,
    insert_audit_event,
    json_dumps,
    permission_params,
    permission_predicate,
    require_permission,
    utc_now_str,
)


class EntityNotFound(LookupError):
    """Raised when an entity does not exist or is not visible to the caller."""


class EntityConflict(ValueError):
    """Raised when an entity with the same type and canonical name already exists in scope."""


class EntityRepository:
    """Persist scope-aware entities with permission checks enforced in SQLite."""

    def __init__(self, database: Database) -> None:
        self.database = database

    def create(self, data: EntityCreate, agent_id: uuid.UUID) -> Entity:
        now = utc_now_str()
        entity_id = str(uuid.uuid4())
        canonical = canonicalize_name(data.name)
        entity_type = canonicalize_name(data.entity_type)
        with self.database.transaction() as connection:
            require_permission(
                connection, agent_id, PermissionOperation.WRITE, data.scope, data.scope_id
            )
            existing = connection.execute(
                "SELECT id FROM entities WHERE scope = ? AND scope_id = ? "
                "AND entity_type = ? AND canonical_name = ?",
                (data.scope.value, data.scope_id, entity_type, canonical),
            ).fetchone()
            if existing is not None:
                raise EntityConflict(
                    f"Entity '{data.name}' of type '{entity_type}' already exists in this scope"
                )
            connection.execute(
                "INSERT INTO entities "
                "(id, name, entity_type, canonical_name, scope, scope_id, project_id, "
                "metadata, created_by_agent_id, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    entity_id,
                    data.name,
                    entity_type,
                    canonical,
                    data.scope.value,
                    data.scope_id,
                    data.project_id,
                    json_dumps(data.metadata),
                    str(agent_id),
                    now,
                    now,
                ),
            )
            insert_audit_event(
                connection,
                "entity.created",
                agent_id,
                {
                    "scope": data.scope.value,
                    "scope_id": data.scope_id,
                    "entity_type": entity_type,
                },
                now,
                entity_id=entity_id,
            )
            row = connection.execute("SELECT * FROM entities WHERE id = ?", (entity_id,)).fetchone()
        return entity_from_row(row)

    def get_or_create(self, data: EntityCreate, agent_id: uuid.UUID) -> tuple[Entity, bool]:
        canonical = canonicalize_name(data.name)
        entity_type = canonicalize_name(data.entity_type)
        with self.database.transaction() as connection:
            require_permission(
                connection, agent_id, PermissionOperation.WRITE, data.scope, data.scope_id
            )
            existing = connection.execute(
                "SELECT * FROM entities WHERE scope = ? AND scope_id = ? "
                "AND entity_type = ? AND canonical_name = ?",
                (data.scope.value, data.scope_id, entity_type, canonical),
            ).fetchone()
            if existing is not None:
                require_permission(
                    connection, agent_id, PermissionOperation.READ, data.scope, data.scope_id
                )
                return entity_from_row(existing), False
            now = utc_now_str()
            entity_id = str(uuid.uuid4())
            connection.execute(
                "INSERT INTO entities "
                "(id, name, entity_type, canonical_name, scope, scope_id, project_id, "
                "metadata, created_by_agent_id, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    entity_id,
                    data.name,
                    entity_type,
                    canonical,
                    data.scope.value,
                    data.scope_id,
                    data.project_id,
                    json_dumps(data.metadata),
                    str(agent_id),
                    now,
                    now,
                ),
            )
            insert_audit_event(
                connection,
                "entity.created",
                agent_id,
                {
                    "scope": data.scope.value,
                    "scope_id": data.scope_id,
                    "entity_type": entity_type,
                },
                now,
                entity_id=entity_id,
            )
            row = connection.execute("SELECT * FROM entities WHERE id = ?", (entity_id,)).fetchone()
        return entity_from_row(row), True

    def get(self, entity_id: uuid.UUID, agent_id: uuid.UUID) -> Entity:
        connection = self.database.connect()
        try:
            row = connection.execute(
                "SELECT e.* FROM entities AS e WHERE e.id = ? AND "
                + permission_predicate("e", PermissionOperation.READ),
                (str(entity_id), *permission_params(agent_id)),
            ).fetchone()
        finally:
            connection.close()
        if row is None:
            raise EntityNotFound("Entity does not exist or is not accessible")
        return entity_from_row(row)

    def update(
        self,
        entity_id: uuid.UUID,
        changes: dict[str, Any],
        agent_id: uuid.UUID,
    ) -> Entity:
        allowed = {"name", "entity_type", "scope", "scope_id", "project_id", "metadata"}
        if not changes or changes.keys() - allowed:
            raise ValueError("update must include supported entity fields")

        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM entities WHERE id = ?", (str(entity_id),)
            ).fetchone()
            if row is None:
                raise EntityNotFound("Entity does not exist or is not accessible")
            current = entity_from_row(row)
            require_permission(
                connection, agent_id, PermissionOperation.READ, current.scope, current.scope_id
            )
            require_permission(
                connection, agent_id, PermissionOperation.UPDATE, current.scope, current.scope_id
            )

            next_scope = changes.get("scope", current.scope)
            if isinstance(next_scope, str):
                next_scope = Scope(next_scope)
            next_scope_id = changes.get("scope_id", current.scope_id)
            if next_scope != current.scope or next_scope_id != current.scope_id:
                require_permission(
                    connection, agent_id, PermissionOperation.WRITE, next_scope, next_scope_id
                )

            normalized_changes = dict(changes)
            if "entity_type" in normalized_changes:
                normalized_changes["entity_type"] = canonicalize_name(
                    normalized_changes["entity_type"]
                )
            next_name = normalized_changes.get("name", current.name)
            next_type = normalized_changes.get("entity_type", current.entity_type)
            next_canonical = canonicalize_name(next_name)

            changed_fields = [
                key
                for key, value in normalized_changes.items()
                if current.model_dump(mode="python").get(key) != value
            ]
            if not changed_fields:
                return current

            duplicate = connection.execute(
                "SELECT id FROM entities WHERE scope = ? AND scope_id = ? "
                "AND entity_type = ? AND canonical_name = ? AND id != ?",
                (next_scope.value, next_scope_id, next_type, next_canonical, str(entity_id)),
            ).fetchone()
            if duplicate is not None:
                raise EntityConflict(
                    f"Entity '{next_name}' of type '{next_type}' already exists in target scope"
                )

            assignments: list[str] = []
            parameters: list[Any] = []
            for key, value in normalized_changes.items():
                if key == "scope":
                    value = value.value if isinstance(value, Scope) else str(value)
                elif key == "metadata":
                    value = json_dumps(value)
                elif key == "name":
                    assignments.append("canonical_name = ?")
                    parameters.append(next_canonical)
                assignments.append(f"{key} = ?")
                parameters.append(value)

            now = utc_now_str()
            assignments.append("updated_at = ?")
            parameters.append(now)
            parameters.append(str(entity_id))
            connection.execute(
                f"UPDATE entities SET {', '.join(assignments)} WHERE id = ?",
                parameters,
            )
            insert_audit_event(
                connection,
                "entity.updated",
                agent_id,
                {"changed_fields": changed_fields},
                now,
                entity_id=str(entity_id),
            )
            updated = connection.execute(
                "SELECT * FROM entities WHERE id = ?", (str(entity_id),)
            ).fetchone()
        return entity_from_row(updated)

    def delete(self, entity_id: uuid.UUID, agent_id: uuid.UUID) -> None:
        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM entities WHERE id = ?", (str(entity_id),)
            ).fetchone()
            if row is None:
                raise EntityNotFound("Entity does not exist or is not accessible")
            entity = entity_from_row(row)
            require_permission(
                connection, agent_id, PermissionOperation.READ, entity.scope, entity.scope_id
            )
            require_permission(
                connection, agent_id, PermissionOperation.DELETE, entity.scope, entity.scope_id
            )
            now = utc_now_str()
            insert_audit_event(
                connection,
                "entity.deleted",
                agent_id,
                {},
                now,
                entity_id=str(entity_id),
            )
            connection.execute(
                "DELETE FROM relationships WHERE "
                "(source_type = 'entity' AND source_id = ?) OR "
                "(target_type = 'entity' AND target_id = ?)",
                (str(entity_id), str(entity_id)),
            )
            connection.execute("DELETE FROM entities WHERE id = ?", (str(entity_id),))

    def list_entities(self, filters: EntityFilter, agent_id: uuid.UUID) -> tuple[list[Entity], int]:
        where: list[str] = []
        values: list[Any] = []
        if filters.scope is not None:
            where.append("e.scope = ?")
            values.append(filters.scope.value)
        if filters.scope_id is not None:
            where.append("e.scope_id = ?")
            values.append(filters.scope_id)
        if filters.project_id is not None:
            where.append("e.project_id = ?")
            values.append(filters.project_id)
        if filters.entity_type is not None:
            where.append("e.entity_type = ?")
            values.append(canonicalize_name(filters.entity_type))
        if filters.query is not None:
            escaped = _escape_like(canonicalize_name(filters.query))
            where.append("e.canonical_name LIKE ? ESCAPE '\\'")
            values.append(f"%{escaped}%")
        where.append(permission_predicate("e", PermissionOperation.READ))
        parameters = [*values, *permission_params(agent_id)]

        connection = self.database.connect()
        try:
            total = int(
                connection.execute(
                    f"SELECT COUNT(*) FROM entities AS e WHERE {' AND '.join(where)}",
                    parameters,
                ).fetchone()[0]
            )
            rows = connection.execute(
                f"SELECT e.* FROM entities AS e WHERE {' AND '.join(where)} "
                "ORDER BY e.canonical_name ASC, e.id ASC LIMIT ? OFFSET ?",
                [*parameters, filters.limit, filters.offset],
            ).fetchall()
        finally:
            connection.close()
        return [entity_from_row(row) for row in rows], total


def entity_from_row(row: sqlite3.Row) -> Entity:
    values = dict(row)
    values["metadata"] = json.loads(values["metadata"])
    return Entity.model_validate(values)


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
