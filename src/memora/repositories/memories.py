from __future__ import annotations

import json
import re
import sqlite3
import uuid
from datetime import datetime
from typing import Any

from memora.database.connection import Database
from memora.models.memory import (
    Feedback,
    FeedbackCreate,
    Memory,
    MemoryCreate,
    MemoryFilter,
    MemorySource,
    MemoryVersion,
    PermissionOperation,
    Scope,
)
from memora.repositories.permissions import (
    AccessDenied,
    content_hash,
    format_timestamp,
    insert_audit_event,
    json_dumps,
    permission_predicate,
    require_permission,
    utc_now_str,
)

__all__ = [
    "AccessDenied",
    "IdempotencyConflict",
    "MemoryNotFound",
    "MemoryRepository",
]


class MemoryNotFound(LookupError):
    """Raised when a memory does not exist or is not visible to the caller."""


class IdempotencyConflict(ValueError):
    """Raised when an idempotency key is reused for different memory data."""


class MemoryRepository:
    """Persist memories and enforce scope permissions in every database query."""

    def __init__(self, database: Database) -> None:
        self.database = database

    def create(self, data: MemoryCreate, agent_id: uuid.UUID) -> tuple[Memory, bool]:
        now = _now()
        memory_id = str(uuid.uuid4())
        content_hash = _content_hash(data.content)
        with self.database.transaction() as connection:
            _require_permission(
                connection, agent_id, PermissionOperation.WRITE, data.scope, data.scope_id
            )
            if data.idempotency_key is not None:
                existing = connection.execute(
                    "SELECT * FROM memories WHERE idempotency_key = ?",
                    (data.idempotency_key,),
                ).fetchone()
                if existing:
                    old = _memory_from_row(existing)
                    _require_permission(
                        connection,
                        agent_id,
                        PermissionOperation.READ,
                        old.scope,
                        old.scope_id,
                    )
                    _ensure_same_request(connection, old, data, agent_id)
                    return old, False

            connection.execute(
                "INSERT INTO memories "
                "(id, content, normalized_content_hash, memory_type, scope, scope_id, "
                "project_id, source_agent_id, source_type, confidence, status, sensitivity, "
                "valid_from, valid_until, expires_at, created_at, updated_at, metadata, "
                "subject, predicate, object, idempotency_key) "
                "VALUES (:id, :content, :content_hash, :memory_type, :scope, :scope_id, "
                ":project_id, :source_agent_id, :source_type, :confidence, 'active', "
                ":sensitivity, :valid_from, :valid_until, :expires_at, :created_at, "
                ":updated_at, :metadata, :subject, :predicate, :object, :idempotency_key)",
                {
                    "id": memory_id,
                    "content": data.content,
                    "content_hash": content_hash,
                    "memory_type": data.memory_type,
                    "scope": data.scope.value,
                    "scope_id": data.scope_id,
                    "project_id": data.project_id,
                    "source_agent_id": str(agent_id),
                    "source_type": data.source_type.value,
                    "confidence": data.confidence,
                    "sensitivity": data.sensitivity,
                    "valid_from": _timestamp(data.valid_from),
                    "valid_until": _timestamp(data.valid_until),
                    "expires_at": _timestamp(data.expires_at),
                    "created_at": now,
                    "updated_at": now,
                    "metadata": _json(data.metadata),
                    "subject": data.subject,
                    "predicate": data.predicate,
                    "object": data.object,
                    "idempotency_key": data.idempotency_key,
                },
            )
            source_id = str(uuid.uuid4())
            connection.execute(
                "INSERT INTO memory_sources "
                "(id, memory_id, source_type, source_name, source_reference, imported_at, "
                "metadata, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    source_id,
                    memory_id,
                    data.source_type.value,
                    data.source_name,
                    data.source_reference,
                    now if data.source_type.value == "import" else None,
                    _json(data.source_metadata),
                    now,
                ),
            )
            _insert_audit(
                connection,
                "memory.created",
                agent_id,
                memory_id,
                {
                    "scope": data.scope.value,
                    "scope_id": data.scope_id,
                    "source_type": data.source_type.value,
                },
                now,
            )
            row = connection.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        return _memory_from_row(row), True

    def get(self, memory_id: uuid.UUID, agent_id: uuid.UUID) -> Memory:
        connection = self.database.connect()
        try:
            row = connection.execute(
                "SELECT m.* FROM memories AS m WHERE m.id = ? AND "
                + _permission_predicate("m", "read"),
                (str(memory_id), str(agent_id), str(agent_id), str(agent_id)),
            ).fetchone()
        finally:
            connection.close()
        if row is None:
            raise MemoryNotFound("Memory does not exist or is not accessible")
        return _memory_from_row(row)

    def update(
        self,
        memory_id: uuid.UUID,
        changes: dict[str, Any],
        agent_id: uuid.UUID,
        *,
        change_reason: str | None,
    ) -> Memory:
        allowed = {
            "content",
            "memory_type",
            "scope",
            "scope_id",
            "project_id",
            "confidence",
            "sensitivity",
            "valid_from",
            "valid_until",
            "expires_at",
            "metadata",
            "subject",
            "predicate",
            "object",
        }
        if not changes or changes.keys() - allowed:
            raise ValueError("update must include supported memory fields")

        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM memories WHERE id = ?", (str(memory_id),)
            ).fetchone()
            if row is None:
                raise MemoryNotFound("Memory does not exist or is not accessible")
            current = _memory_from_row(row)
            _require_permission(
                connection, agent_id, PermissionOperation.UPDATE, current.scope, current.scope_id
            )
            _require_permission(
                connection, agent_id, PermissionOperation.READ, current.scope, current.scope_id
            )
            next_values = current.model_dump(mode="python")
            next_values.update(changes)
            if "scope" in changes and isinstance(next_values["scope"], str):
                next_values["scope"] = Scope(next_values["scope"])
            next_memory = Memory.model_validate(next_values)
            if next_memory.scope != current.scope or next_memory.scope_id != current.scope_id:
                _require_permission(
                    connection,
                    agent_id,
                    PermissionOperation.WRITE,
                    next_memory.scope,
                    next_memory.scope_id,
                )

            changed_fields = [
                key for key in changes if current.model_dump(mode="python").get(key) != changes[key]
            ]
            if not changed_fields:
                return current

            next_version = int(
                connection.execute(
                    "SELECT COALESCE(MAX(version), 0) + 1 FROM memory_versions WHERE memory_id = ?",
                    (str(memory_id),),
                ).fetchone()[0]
            )
            version_id = str(uuid.uuid4())
            changed_at = _now()
            connection.execute(
                "INSERT INTO memory_versions "
                "(id, memory_id, version, content, memory_type, scope, scope_id, confidence, "
                "sensitivity, valid_from, valid_until, expires_at, metadata, changed_by_agent_id, "
                "changed_at, change_reason, snapshot_json, changed_fields) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    version_id,
                    str(memory_id),
                    next_version,
                    current.content,
                    current.memory_type,
                    current.scope.value,
                    current.scope_id,
                    current.confidence,
                    current.sensitivity,
                    _timestamp(current.valid_from),
                    _timestamp(current.valid_until),
                    _timestamp(current.expires_at),
                    _json(current.metadata),
                    str(agent_id),
                    changed_at,
                    change_reason,
                    _json(current.model_dump(mode="json")),
                    _json(changed_fields),
                ),
            )

            assignments: list[str] = []
            parameters: list[Any] = []
            for key, value in changes.items():
                if key == "scope":
                    value = value.value if isinstance(value, Scope) else str(value)
                elif key in {"valid_from", "valid_until", "expires_at"}:
                    value = _timestamp(value)
                elif key == "metadata":
                    value = _json(value)
                elif key == "content":
                    content_hash = _content_hash(value)
                    assignments.append("normalized_content_hash = ?")
                    parameters.append(content_hash)
                assignments.append(f"{key} = ?")
                parameters.append(value)
            assignments.append("updated_at = ?")
            parameters.append(changed_at)
            parameters.append(str(memory_id))
            connection.execute(
                f"UPDATE memories SET {', '.join(assignments)} WHERE id = ?", parameters
            )
            _insert_audit(
                connection,
                "memory.updated",
                agent_id,
                str(memory_id),
                {"changed_fields": changed_fields},
                changed_at,
            )
            updated = connection.execute(
                "SELECT * FROM memories WHERE id = ?", (str(memory_id),)
            ).fetchone()
        return _memory_from_row(updated)

    def forget(self, memory_id: uuid.UUID, agent_id: uuid.UUID) -> None:
        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM memories WHERE id = ?", (str(memory_id),)
            ).fetchone()
            if row is None:
                raise MemoryNotFound("Memory does not exist or is not accessible")
            memory = _memory_from_row(row)
            _require_permission(
                connection, agent_id, PermissionOperation.DELETE, memory.scope, memory.scope_id
            )
            _require_permission(
                connection, agent_id, PermissionOperation.READ, memory.scope, memory.scope_id
            )
            _insert_audit(
                connection,
                "memory.deleted",
                agent_id,
                str(memory_id),
                {},
                _now(),
            )
            connection.execute(
                "DELETE FROM relationships WHERE "
                "(source_type = 'memory' AND source_id = ?) OR "
                "(target_type = 'memory' AND target_id = ?)",
                (str(memory_id), str(memory_id)),
            )
            connection.execute("DELETE FROM memories WHERE id = ?", (str(memory_id),))

    def list_memories(self, filters: MemoryFilter, agent_id: uuid.UUID) -> tuple[list[Memory], int]:
        where, values = _filter_sql(filters)
        where.append(_permission_predicate("m", "read"))
        parameters = [*values, str(agent_id), str(agent_id), str(agent_id)]
        connection = self.database.connect()
        try:
            total = int(
                connection.execute(
                    f"SELECT COUNT(*) FROM memories AS m WHERE {' AND '.join(where)}",
                    parameters,
                ).fetchone()[0]
            )
            rows = connection.execute(
                f"SELECT m.* FROM memories AS m WHERE {' AND '.join(where)} "
                "ORDER BY m.created_at DESC, m.id LIMIT ? OFFSET ?",
                [*parameters, filters.limit, filters.offset],
            ).fetchall()
        finally:
            connection.close()
        return [_memory_from_row(row) for row in rows], total

    def search(
        self, query: str, filters: MemoryFilter, agent_id: uuid.UUID
    ) -> list[tuple[Memory, float]]:
        match = _fts_query(query)
        where, values = _filter_sql(filters)
        where.append("m.status = 'active'")
        where.append("memory_fts MATCH ?")
        where.append(_permission_predicate("m", "read"))
        parameters = [*values, match, str(agent_id), str(agent_id), str(agent_id)]
        connection = self.database.connect()
        try:
            rows = connection.execute(
                "SELECT m.*, bm25(memory_fts) AS rank FROM memory_fts "
                "JOIN memories AS m ON m.id = memory_fts.memory_id "
                f"WHERE {' AND '.join(where)} ORDER BY rank ASC, m.updated_at DESC LIMIT ?",
                [*parameters, filters.limit],
            ).fetchall()
        finally:
            connection.close()
        return [(_memory_from_row(row), float(row["rank"])) for row in rows]

    def versions(self, memory_id: uuid.UUID, agent_id: uuid.UUID) -> list[MemoryVersion]:
        connection = self.database.connect()
        try:
            accessible = connection.execute(
                "SELECT m.id FROM memories AS m WHERE m.id = ? AND "
                + _permission_predicate("m", "read"),
                (str(memory_id), str(agent_id), str(agent_id), str(agent_id)),
            ).fetchone()
            if accessible is None:
                raise MemoryNotFound("Memory does not exist or is not accessible")
            rows = connection.execute(
                "SELECT * FROM memory_versions WHERE memory_id = ? ORDER BY version",
                (str(memory_id),),
            ).fetchall()
        finally:
            connection.close()
        return [
            MemoryVersion.model_validate(
                {
                    "id": row["id"],
                    "memory_id": row["memory_id"],
                    "version": row["version"],
                    "snapshot": json.loads(row["snapshot_json"]),
                    "changed_by_agent_id": row["changed_by_agent_id"],
                    "changed_at": row["changed_at"],
                    "changed_fields": json.loads(row["changed_fields"]),
                    "change_reason": row["change_reason"],
                }
            )
            for row in rows
        ]

    def sources(self, memory_id: uuid.UUID, agent_id: uuid.UUID) -> list[MemorySource]:
        connection = self.database.connect()
        try:
            accessible = connection.execute(
                "SELECT m.id FROM memories AS m WHERE m.id = ? AND "
                + _permission_predicate("m", "read"),
                (str(memory_id), str(agent_id), str(agent_id), str(agent_id)),
            ).fetchone()
            if accessible is None:
                raise MemoryNotFound("Memory does not exist or is not accessible")
            rows = connection.execute(
                "SELECT * FROM memory_sources WHERE memory_id = ? ORDER BY created_at",
                (str(memory_id),),
            ).fetchall()
        finally:
            connection.close()
        return [
            MemorySource.model_validate(
                {
                    "id": row["id"],
                    "memory_id": row["memory_id"],
                    "source_type": row["source_type"],
                    "source_name": row["source_name"],
                    "source_reference": row["source_reference"],
                    "imported_at": row["imported_at"],
                    "metadata": json.loads(row["metadata"]),
                    "created_at": row["created_at"],
                }
            )
            for row in rows
        ]

    def record_feedback(self, data: FeedbackCreate, agent_id: uuid.UUID) -> Feedback:
        now = _now()
        feedback_id = str(uuid.uuid4())
        with self.database.transaction() as connection:
            accessible = connection.execute(
                "SELECT m.id FROM memories AS m WHERE m.id = ? AND "
                + _permission_predicate("m", PermissionOperation.READ),
                (str(data.memory_id), str(agent_id), str(agent_id), str(agent_id)),
            ).fetchone()
            if accessible is None:
                raise MemoryNotFound("Memory does not exist or is not accessible")
            connection.execute(
                "INSERT INTO feedback (id, memory_id, agent_id, useful, reason, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    feedback_id,
                    str(data.memory_id),
                    str(agent_id),
                    int(data.useful),
                    data.reason,
                    now,
                ),
            )
            _insert_audit(
                connection,
                "memory.feedback_recorded",
                agent_id,
                str(data.memory_id),
                {"useful": data.useful, "has_reason": data.reason is not None},
                now,
            )
            row = connection.execute(
                "SELECT * FROM feedback WHERE id = ?", (feedback_id,)
            ).fetchone()
        return Feedback.model_validate(
            {
                "id": row["id"],
                "memory_id": row["memory_id"],
                "agent_id": row["agent_id"],
                "useful": bool(row["useful"]),
                "reason": row["reason"],
                "created_at": row["created_at"],
            }
        )

    def list_feedback(self, memory_id: uuid.UUID, agent_id: uuid.UUID) -> list[Feedback]:
        connection = self.database.connect()
        try:
            accessible = connection.execute(
                "SELECT m.id FROM memories AS m WHERE m.id = ? AND "
                + _permission_predicate("m", PermissionOperation.READ),
                (str(memory_id), str(agent_id), str(agent_id), str(agent_id)),
            ).fetchone()
            if accessible is None:
                raise MemoryNotFound("Memory does not exist or is not accessible")
            rows = connection.execute(
                "SELECT * FROM feedback WHERE memory_id = ? ORDER BY created_at ASC, id ASC",
                (str(memory_id),),
            ).fetchall()
        finally:
            connection.close()
        return [
            Feedback.model_validate(
                {
                    "id": row["id"],
                    "memory_id": row["memory_id"],
                    "agent_id": row["agent_id"],
                    "useful": bool(row["useful"]),
                    "reason": row["reason"],
                    "created_at": row["created_at"],
                }
            )
            for row in rows
        ]

    def rebuild_search_index(self) -> int:
        with self.database.transaction() as connection:
            connection.execute("DELETE FROM memory_fts")
            connection.execute(
                "INSERT INTO memory_fts (content, memory_id, memory_type, scope, scope_id) "
                "SELECT content, id, memory_type, scope, scope_id FROM memories "
                "WHERE status = 'active'"
            )
            return int(connection.execute("SELECT COUNT(*) FROM memory_fts").fetchone()[0])


def _require_permission(
    connection: sqlite3.Connection,
    agent_id: uuid.UUID,
    operation: PermissionOperation,
    scope: Scope,
    scope_id: str,
) -> None:
    require_permission(connection, agent_id, operation, scope, scope_id)


def _permission_predicate(memory_alias: str, operation: str) -> str:
    return permission_predicate(memory_alias, operation)


def _filter_sql(filters: MemoryFilter) -> tuple[list[str], list[Any]]:
    conditions = ["m.status = ?"]
    values: list[Any] = [filters.status.value]
    for column, value in (
        ("scope", filters.scope.value if filters.scope else None),
        ("scope_id", filters.scope_id),
        ("project_id", filters.project_id),
        ("memory_type", filters.memory_type),
        ("created_at", _timestamp(filters.created_after)),
    ):
        if value is not None:
            conditions.append(f"m.{column} = ?" if column != "created_at" else "m.created_at >= ?")
            values.append(value)
    if filters.valid_at is not None:
        valid_at = _timestamp(filters.valid_at)
        conditions.append("(m.valid_from IS NULL OR m.valid_from <= ?)")
        values.append(valid_at)
        conditions.append("(m.valid_until IS NULL OR m.valid_until > ?)")
        values.append(valid_at)
    if not filters.include_expired:
        reference = _timestamp(filters.valid_at) if filters.valid_at is not None else _now()
        conditions.append("(m.expires_at IS NULL OR m.expires_at > ?)")
        values.append(reference)
    if filters.created_before:
        conditions.append("m.created_at <= ?")
        values.append(_timestamp(filters.created_before))
    if filters.updated_after:
        conditions.append("m.updated_at >= ?")
        values.append(_timestamp(filters.updated_after))
    if filters.updated_before:
        conditions.append("m.updated_at <= ?")
        values.append(_timestamp(filters.updated_before))
    return conditions, values


def _memory_from_row(row: sqlite3.Row) -> Memory:
    values = dict(row)
    values["metadata"] = json.loads(values["metadata"])
    return Memory.model_validate(values)


def _timestamp(value: datetime | None = None) -> str | None:
    return format_timestamp(value)


def _now() -> str:
    return utc_now_str()


def _json(value: Any) -> str:
    return json_dumps(value)


def _content_hash(content: str) -> str:
    return content_hash(content)


def _fts_query(query: str) -> str:
    terms = re.findall(r"[^\W_]+", query, flags=re.UNICODE)
    if not terms:
        raise ValueError("Search query must contain at least one word")
    return " AND ".join(f'"{term.replace(chr(34), chr(34) * 2)}"' for term in terms)


def _insert_audit(
    connection: sqlite3.Connection,
    event_type: str,
    actor_agent_id: uuid.UUID,
    memory_id: str,
    details: dict[str, Any],
    created_at: str,
) -> None:
    insert_audit_event(
        connection,
        event_type,
        actor_agent_id,
        details,
        created_at,
        memory_id=memory_id,
    )


def _ensure_same_request(
    connection: sqlite3.Connection,
    memory: Memory,
    data: MemoryCreate,
    agent_id: uuid.UUID,
) -> None:
    source = connection.execute(
        "SELECT source_name, source_reference, metadata FROM memory_sources "
        "WHERE memory_id = ? ORDER BY created_at LIMIT 1",
        (str(memory.id),),
    ).fetchone()
    if (
        memory.content != data.content
        or memory.memory_type != data.memory_type
        or memory.scope != data.scope
        or memory.scope_id != data.scope_id
        or memory.project_id != data.project_id
        or memory.source_agent_id != agent_id
        or memory.source_type != data.source_type
        or memory.confidence != data.confidence
        or memory.sensitivity != data.sensitivity
        or memory.metadata != data.metadata
        or memory.subject != data.subject
        or memory.predicate != data.predicate
        or memory.object != data.object
        or memory.valid_from != data.valid_from
        or memory.valid_until != data.valid_until
        or memory.expires_at != data.expires_at
        or source is None
        or source["source_name"] != data.source_name
        or source["source_reference"] != data.source_reference
        or json.loads(source["metadata"]) != data.source_metadata
    ):
        raise IdempotencyConflict("Idempotency key was already used for different memory data")
