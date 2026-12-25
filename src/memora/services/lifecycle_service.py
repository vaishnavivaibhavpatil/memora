from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime

from memora.database.connection import Database
from memora.models.lifecycle import CleanupResult, SupersedeResult
from memora.models.memory import (
    Memory,
    MemoryCreate,
    MemoryFilter,
    MemoryStatus,
    PermissionOperation,
    utc_now,
    utc_timestamp,
)
from memora.models.relationship import NodeType, Relationship
from memora.repositories.agents import AgentRepository
from memora.repositories.memories import MemoryNotFound, MemoryRepository, _memory_from_row
from memora.repositories.relationships import create_relationship_in_tx
from memora.services.permissions import (
    content_hash,
    format_timestamp,
    insert_audit_event,
    json_dumps,
    permission_params,
    permission_predicate,
    require_permission,
)


class InvalidStateTransition(ValueError):
    """Raised when a requested memory lifecycle transition is not allowed."""


def is_memory_valid_at(memory: Memory, at: datetime | None = None) -> bool:
    """Return True if a memory is active, within its validity window, and not expired."""
    reference = utc_timestamp(at) if at is not None else utc_now()
    if memory.status != MemoryStatus.ACTIVE:
        return False
    if memory.valid_from is not None and reference < memory.valid_from:
        return False
    if memory.valid_until is not None and reference >= memory.valid_until:
        return False
    return not (memory.expires_at is not None and reference >= memory.expires_at)


class LifecycleService:
    """Deterministic expiration, archiving, restoration, superseding, and cleanup."""

    def __init__(self, database: Database) -> None:
        self.database = database
        self.agents = AgentRepository(database)
        self.memories = MemoryRepository(database)

    def archive_memory(
        self,
        credential: str,
        memory_id: uuid.UUID,
        *,
        reason: str | None = None,
    ) -> Memory:
        agent = self.agents.resolve_identity(credential)
        cleaned_reason = reason.strip() if reason and reason.strip() else None
        with self.database.transaction() as connection:
            return archive_memory_in_tx(
                connection,
                memory_id,
                actor_agent_id=agent.id,
                reason=cleaned_reason,
                enforce_permissions=True,
                event_type="memory.archived",
            )

    def restore_memory(
        self,
        credential: str,
        memory_id: uuid.UUID,
        *,
        reason: str | None = None,
        now: datetime | None = None,
    ) -> Memory:
        agent = self.agents.resolve_identity(credential)
        reference = utc_timestamp(now) if now is not None else utc_now()
        reference_str = _req_timestamp(reference)
        cleaned_reason = reason.strip() if reason and reason.strip() else None

        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM memories WHERE id = ?", (str(memory_id),)
            ).fetchone()
            if row is None:
                raise MemoryNotFound("Memory does not exist or is not accessible")
            current = _memory_from_row(row)
            require_permission(
                connection, agent.id, PermissionOperation.READ, current.scope, current.scope_id
            )
            require_permission(
                connection, agent.id, PermissionOperation.UPDATE, current.scope, current.scope_id
            )

            if current.status == MemoryStatus.ACTIVE:
                return current
            if current.status != MemoryStatus.ARCHIVED:
                raise InvalidStateTransition(
                    f"Cannot restore memory with status '{current.status.value}'"
                )
            if current.expires_at is not None and current.expires_at <= reference:
                raise InvalidStateTransition(
                    "Cannot restore an expired memory; update expires_at first"
                )

            write_version_snapshot(
                connection,
                current,
                changed_by_agent_id=agent.id,
                changed_at=reference_str,
                changed_fields=["status"],
                change_reason=cleaned_reason,
            )
            connection.execute(
                "UPDATE memories SET status = 'active', updated_at = ? WHERE id = ?",
                (reference_str, str(memory_id)),
            )
            insert_audit_event(
                connection,
                "memory.restored",
                agent.id,
                {"from_status": current.status.value, "to_status": "active"},
                reference_str,
                memory_id=str(memory_id),
            )
            updated = connection.execute(
                "SELECT * FROM memories WHERE id = ?", (str(memory_id),)
            ).fetchone()
        return _memory_from_row(updated)

    def supersede_memory(
        self,
        credential: str,
        old_memory_id: uuid.UUID,
        replacement: MemoryCreate | uuid.UUID,
        *,
        reason: str | None = None,
    ) -> SupersedeResult:
        agent = self.agents.resolve_identity(credential)
        cleaned_reason = reason.strip() if reason and reason.strip() else None
        now_str = _req_timestamp(utc_now())

        with self.database.transaction() as connection:
            if isinstance(replacement, MemoryCreate):
                new_memory = _create_memory_in_tx(connection, replacement, agent.id, now_str)
            else:
                new_memory_id = replacement
                if new_memory_id == old_memory_id:
                    raise ValueError("A memory cannot supersede itself")
                row = connection.execute(
                    "SELECT * FROM memories WHERE id = ?", (str(new_memory_id),)
                ).fetchone()
                if row is None:
                    raise MemoryNotFound("Replacement memory does not exist or is not accessible")
                new_memory = _memory_from_row(row)
                require_permission(
                    connection,
                    agent.id,
                    PermissionOperation.READ,
                    new_memory.scope,
                    new_memory.scope_id,
                )

            superseded, relationship = supersede_memory_in_tx(
                connection,
                old_memory_id=old_memory_id,
                replacement_memory=new_memory,
                actor_agent_id=agent.id,
                changed_at=now_str,
                reason=cleaned_reason,
                enforce_permissions=True,
            )
        return SupersedeResult(
            superseded_memory=superseded,
            replacement_memory=new_memory,
            relationship=relationship,
        )

    def find_expired_memories(
        self,
        credential: str,
        *,
        now: datetime | None = None,
    ) -> list[Memory]:
        """List active accessible memories whose expires_at timestamp has passed."""
        agent = self.agents.resolve_identity(credential)
        reference = utc_timestamp(now) if now is not None else utc_now()
        reference_str = _req_timestamp(reference)
        connection = self.database.connect()
        try:
            rows = connection.execute(
                "SELECT m.* FROM memories AS m "
                "WHERE m.status = 'active' AND m.expires_at IS NOT NULL AND m.expires_at <= ? "
                "AND "
                + permission_predicate("m", PermissionOperation.READ)
                + " ORDER BY m.expires_at ASC, m.id ASC",
                (reference_str, *permission_params(agent.id)),
            ).fetchall()
        finally:
            connection.close()
        return [_memory_from_row(row) for row in rows]

    def expire_memory(
        self,
        credential: str,
        memory_id: uuid.UUID,
        *,
        now: datetime | None = None,
        reason: str | None = None,
    ) -> Memory:
        """Explicitly expire (archive) a single memory if its expires_at has passed."""
        agent = self.agents.resolve_identity(credential)
        reference = utc_timestamp(now) if now is not None else utc_now()
        reference_str = _req_timestamp(reference)
        cleaned_reason = reason.strip() if reason and reason.strip() else "expired"
        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM memories WHERE id = ?", (str(memory_id),)
            ).fetchone()
            if row is None:
                raise MemoryNotFound("Memory does not exist or is not accessible")
            current = _memory_from_row(row)
            require_permission(
                connection, agent.id, PermissionOperation.READ, current.scope, current.scope_id
            )
            require_permission(
                connection, agent.id, PermissionOperation.UPDATE, current.scope, current.scope_id
            )
            if current.status == MemoryStatus.ARCHIVED:
                return current
            if current.status != MemoryStatus.ACTIVE:
                raise InvalidStateTransition(
                    f"Cannot expire memory with status '{current.status.value}'"
                )
            if current.expires_at is None or current.expires_at > reference:
                raise InvalidStateTransition("Memory has not reached its expires_at timestamp")
            return archive_memory_in_tx(
                connection,
                memory_id,
                actor_agent_id=agent.id,
                reason=cleaned_reason,
                enforce_permissions=False,
                event_type="memory.expired",
                changed_at=reference_str,
            )

    def get_valid_memories(
        self,
        credential: str,
        *,
        at: datetime | None = None,
        filters: MemoryFilter | None = None,
    ) -> list[Memory]:
        reference = utc_timestamp(at) if at is not None else utc_now()
        base = filters or MemoryFilter()
        selected = base.model_copy(
            update={
                "status": MemoryStatus.ACTIVE,
                "valid_at": reference,
                "include_expired": False,
            }
        )
        agent = self.agents.resolve_identity(credential)
        items, _total = self.memories.list_memories(selected, agent.id)
        return items

    def run_cleanup(
        self,
        credential: str | None = None,
        *,
        now: datetime | None = None,
        rebuild_index: bool = False,
        purge_tombstones_before: datetime | None = None,
    ) -> CleanupResult:
        """Expire due active memories (by archiving) and optionally purge old tombstones.

        Safe and idempotent to rerun. When ``credential`` is omitted, runs as trusted
        local maintenance (mirroring ``rebuild_search_index``).
        """
        actor_agent_id: uuid.UUID | None = None
        if credential is not None:
            actor_agent_id = self.agents.resolve_identity(credential).id

        reference = utc_timestamp(now) if now is not None else utc_now()
        reference_str = _req_timestamp(reference)
        expired_ids: list[uuid.UUID] = []
        tombstoned_purged_count = 0

        with self.database.transaction() as connection:
            if actor_agent_id is not None:
                rows = connection.execute(
                    "SELECT m.* FROM memories AS m "
                    "WHERE m.status = 'active' AND m.expires_at IS NOT NULL AND m.expires_at <= ? "
                    "AND "
                    + permission_predicate("m", PermissionOperation.READ)
                    + " AND "
                    + permission_predicate("m", PermissionOperation.UPDATE)
                    + " ORDER BY m.expires_at ASC, m.id ASC",
                    (
                        reference_str,
                        *permission_params(actor_agent_id),
                        *permission_params(actor_agent_id),
                    ),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM memories "
                    "WHERE status = 'active' AND expires_at IS NOT NULL AND expires_at <= ? "
                    "ORDER BY expires_at ASC, id ASC",
                    (reference_str,),
                ).fetchall()

            for row in rows:
                current = _memory_from_row(row)
                write_version_snapshot(
                    connection,
                    current,
                    changed_by_agent_id=actor_agent_id,
                    changed_at=reference_str,
                    changed_fields=["status"],
                    change_reason="expired",
                )
                connection.execute(
                    "UPDATE memories SET status = 'archived', updated_at = ? WHERE id = ?",
                    (reference_str, str(current.id)),
                )
                insert_audit_event(
                    connection,
                    "memory.expired",
                    actor_agent_id,
                    {
                        "from_status": "active",
                        "to_status": "archived",
                        "expires_at": _req_timestamp(current.expires_at)
                        if current.expires_at
                        else None,
                    },
                    reference_str,
                    memory_id=str(current.id),
                )
                expired_ids.append(current.id)

            if purge_tombstones_before is not None:
                cutoff_str = _req_timestamp(utc_timestamp(purge_tombstones_before))
                if actor_agent_id is not None:
                    tombstones = connection.execute(
                        "SELECT m.id FROM memories AS m "
                        "WHERE m.status = 'deleted' AND m.updated_at <= ? "
                        "AND "
                        + permission_predicate("m", PermissionOperation.READ)
                        + " AND "
                        + permission_predicate("m", PermissionOperation.DELETE)
                        + " ORDER BY m.updated_at ASC, m.id ASC",
                        (
                            cutoff_str,
                            *permission_params(actor_agent_id),
                            *permission_params(actor_agent_id),
                        ),
                    ).fetchall()
                else:
                    tombstones = connection.execute(
                        "SELECT id FROM memories WHERE status = 'deleted' AND updated_at <= ? "
                        "ORDER BY updated_at ASC, id ASC",
                        (cutoff_str,),
                    ).fetchall()

                for tombstone in tombstones:
                    tid = str(tombstone["id"])
                    insert_audit_event(
                        connection,
                        "memory.tombstone_purged",
                        actor_agent_id,
                        {"cutoff": cutoff_str},
                        reference_str,
                        memory_id=tid,
                    )
                    connection.execute(
                        "DELETE FROM relationships WHERE "
                        "(source_type = 'memory' AND source_id = ?) OR "
                        "(target_type = 'memory' AND target_id = ?)",
                        (tid, tid),
                    )
                    connection.execute("DELETE FROM memories WHERE id = ?", (tid,))
                    tombstoned_purged_count += 1

        reindexed_count: int | None = None
        if rebuild_index:
            reindexed_count = self.memories.rebuild_search_index()

        return CleanupResult(
            expired_count=len(expired_ids),
            expired_memory_ids=expired_ids,
            tombstoned_purged_count=tombstoned_purged_count,
            reference_time=reference,
            reindexed_count=reindexed_count,
        )


def write_version_snapshot(
    connection: sqlite3.Connection,
    current: Memory,
    *,
    changed_by_agent_id: uuid.UUID | None,
    changed_at: str,
    changed_fields: list[str],
    change_reason: str | None,
) -> None:
    next_version = int(
        connection.execute(
            "SELECT COALESCE(MAX(version), 0) + 1 FROM memory_versions WHERE memory_id = ?",
            (str(current.id),),
        ).fetchone()[0]
    )
    connection.execute(
        "INSERT INTO memory_versions "
        "(id, memory_id, version, content, memory_type, scope, scope_id, confidence, "
        "sensitivity, valid_from, valid_until, expires_at, metadata, changed_by_agent_id, "
        "changed_at, change_reason, snapshot_json, changed_fields) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            str(uuid.uuid4()),
            str(current.id),
            next_version,
            current.content,
            current.memory_type,
            current.scope.value,
            current.scope_id,
            current.confidence,
            current.sensitivity,
            format_timestamp(current.valid_from),
            format_timestamp(current.valid_until),
            format_timestamp(current.expires_at),
            json_dumps(current.metadata),
            str(changed_by_agent_id) if changed_by_agent_id is not None else None,
            changed_at,
            change_reason,
            json_dumps(current.model_dump(mode="json")),
            json_dumps(changed_fields),
        ),
    )


def archive_memory_in_tx(
    connection: sqlite3.Connection,
    memory_id: uuid.UUID,
    *,
    actor_agent_id: uuid.UUID | None,
    reason: str | None,
    enforce_permissions: bool,
    event_type: str = "memory.archived",
    changed_at: str | None = None,
) -> Memory:
    row = connection.execute("SELECT * FROM memories WHERE id = ?", (str(memory_id),)).fetchone()
    if row is None:
        raise MemoryNotFound("Memory does not exist or is not accessible")
    current = _memory_from_row(row)
    if enforce_permissions and actor_agent_id is not None:
        require_permission(
            connection, actor_agent_id, PermissionOperation.READ, current.scope, current.scope_id
        )
        require_permission(
            connection, actor_agent_id, PermissionOperation.UPDATE, current.scope, current.scope_id
        )
    if current.status == MemoryStatus.ARCHIVED:
        return current
    if current.status != MemoryStatus.ACTIVE:
        raise InvalidStateTransition(f"Cannot archive memory with status '{current.status.value}'")

    now_str = changed_at or _req_timestamp(utc_now())
    write_version_snapshot(
        connection,
        current,
        changed_by_agent_id=actor_agent_id,
        changed_at=now_str,
        changed_fields=["status"],
        change_reason=reason,
    )
    connection.execute(
        "UPDATE memories SET status = 'archived', updated_at = ? WHERE id = ?",
        (now_str, str(memory_id)),
    )
    insert_audit_event(
        connection,
        event_type,
        actor_agent_id,
        {"from_status": current.status.value, "to_status": "archived"},
        now_str,
        memory_id=str(memory_id),
    )
    updated = connection.execute(
        "SELECT * FROM memories WHERE id = ?", (str(memory_id),)
    ).fetchone()
    return _memory_from_row(updated)


def supersede_memory_in_tx(
    connection: sqlite3.Connection,
    *,
    old_memory_id: uuid.UUID,
    replacement_memory: Memory,
    actor_agent_id: uuid.UUID,
    changed_at: str,
    reason: str | None,
    enforce_permissions: bool,
) -> tuple[Memory, Relationship | None]:
    if old_memory_id == replacement_memory.id:
        raise ValueError("A memory cannot supersede itself")
    row = connection.execute(
        "SELECT * FROM memories WHERE id = ?", (str(old_memory_id),)
    ).fetchone()
    if row is None:
        raise MemoryNotFound("Memory does not exist or is not accessible")
    current = _memory_from_row(row)
    if enforce_permissions:
        require_permission(
            connection, actor_agent_id, PermissionOperation.READ, current.scope, current.scope_id
        )
        require_permission(
            connection, actor_agent_id, PermissionOperation.UPDATE, current.scope, current.scope_id
        )
        if (
            replacement_memory.scope != current.scope
            or replacement_memory.scope_id != current.scope_id
        ):
            require_permission(
                connection,
                actor_agent_id,
                PermissionOperation.WRITE,
                replacement_memory.scope,
                replacement_memory.scope_id,
            )
    if current.status in {MemoryStatus.SUPERSEDED, MemoryStatus.DELETED}:
        raise InvalidStateTransition(
            f"Cannot supersede memory with status '{current.status.value}'"
        )
    if replacement_memory.status != MemoryStatus.ACTIVE:
        raise InvalidStateTransition(
            f"Replacement memory must be active, got '{replacement_memory.status.value}'"
        )

    write_version_snapshot(
        connection,
        current,
        changed_by_agent_id=actor_agent_id,
        changed_at=changed_at,
        changed_fields=["status", "superseded_by_memory_id"],
        change_reason=reason,
    )
    connection.execute(
        "UPDATE memories SET status = 'superseded', superseded_by_memory_id = ?, updated_at = ? "
        "WHERE id = ?",
        (str(replacement_memory.id), changed_at, str(old_memory_id)),
    )
    relationship, _created = create_relationship_in_tx(
        connection,
        source_type=NodeType.MEMORY,
        source_id=replacement_memory.id,
        target_type=NodeType.MEMORY,
        target_id=old_memory_id,
        relationship_type="supersedes",
        directed=True,
        metadata={"reason": reason} if reason else {},
        agent_id=actor_agent_id,
        enforce_write_permissions=False,
    )
    insert_audit_event(
        connection,
        "memory.superseded",
        actor_agent_id,
        {
            "from_status": current.status.value,
            "to_status": "superseded",
            "superseded_by_memory_id": str(replacement_memory.id),
        },
        changed_at,
        memory_id=str(old_memory_id),
    )
    updated = connection.execute(
        "SELECT * FROM memories WHERE id = ?", (str(old_memory_id),)
    ).fetchone()
    return _memory_from_row(updated), relationship


def _create_memory_in_tx(
    connection: sqlite3.Connection,
    data: MemoryCreate,
    agent_id: uuid.UUID,
    now_str: str,
) -> Memory:
    require_permission(connection, agent_id, PermissionOperation.WRITE, data.scope, data.scope_id)
    memory_id = str(uuid.uuid4())
    connection.execute(
        "INSERT INTO memories "
        "(id, content, normalized_content_hash, memory_type, scope, scope_id, "
        "project_id, source_agent_id, source_type, confidence, status, sensitivity, "
        "valid_from, valid_until, expires_at, created_at, updated_at, metadata, "
        "subject, predicate, object, idempotency_key) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            memory_id,
            data.content,
            content_hash(data.content),
            data.memory_type,
            data.scope.value,
            data.scope_id,
            data.project_id,
            str(agent_id),
            data.source_type.value,
            data.confidence,
            data.sensitivity,
            format_timestamp(data.valid_from),
            format_timestamp(data.valid_until),
            format_timestamp(data.expires_at),
            now_str,
            now_str,
            json_dumps(data.metadata),
            data.subject,
            data.predicate,
            data.object,
            data.idempotency_key,
        ),
    )
    connection.execute(
        "INSERT INTO memory_sources "
        "(id, memory_id, source_type, source_name, source_reference, imported_at, "
        "metadata, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            str(uuid.uuid4()),
            memory_id,
            data.source_type.value,
            data.source_name,
            data.source_reference,
            now_str if data.source_type.value == "import" else None,
            json_dumps(data.source_metadata),
            now_str,
        ),
    )
    insert_audit_event(
        connection,
        "memory.created",
        agent_id,
        {
            "scope": data.scope.value,
            "scope_id": data.scope_id,
            "source_type": data.source_type.value,
        },
        now_str,
        memory_id=memory_id,
    )
    row = connection.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
    return _memory_from_row(row)


def _req_timestamp(value: datetime) -> str:
    formatted = format_timestamp(value)
    assert formatted is not None
    return formatted
