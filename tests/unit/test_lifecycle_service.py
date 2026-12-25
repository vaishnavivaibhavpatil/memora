from datetime import UTC, datetime, timedelta

import pytest

from memora.database.connection import Database
from memora.database.migrations import migrate_database
from memora.models.memory import (
    MemoryCreate,
    MemoryFilter,
    MemoryStatus,
    PermissionOperation,
    Scope,
)
from memora.models.relationship import GraphNodeRef, GraphTraversalOptions, NodeType
from memora.repositories.agents import AgentRepository
from memora.repositories.memories import AccessDenied
from memora.services.graph_service import GraphService
from memora.services.lifecycle_service import (
    InvalidStateTransition,
    LifecycleService,
    is_memory_valid_at,
)
from memora.services.memory_service import MemoryService


def _make_memory(content: str = "Lifecycle fact", **overrides: object) -> MemoryCreate:
    values: dict[str, object] = {
        "content": content,
        "memory_type": "fact",
        "scope": Scope.PROJECT,
        "scope_id": "alpha",
        "project_id": "alpha",
    }
    values.update(overrides)
    return MemoryCreate.model_validate(values)


def test_archive_and_restore_preserve_versions_audit_and_sync_fts(authorized_memora) -> None:
    memories, _agents, cred = authorized_memora
    lifecycle = LifecycleService(memories.memories.database)

    original = memories.create_memory(
        cred.token, _make_memory("Temporary project deployment note.")
    )
    assert memories.search_memories(cred.token, "deployment")

    archived = lifecycle.archive_memory(cred.token, original.id, reason="no longer active")
    assert archived.status == MemoryStatus.ARCHIVED
    assert memories.search_memories(cred.token, "deployment") == []

    # Idempotent re-archive creates no extra version snapshot.
    archived_again = lifecycle.archive_memory(cred.token, original.id)
    assert archived_again == archived
    versions = memories.get_versions(cred.token, original.id)
    assert len(versions) == 1
    assert versions[0].snapshot.status == MemoryStatus.ACTIVE
    assert versions[0].changed_fields == ["status"]
    assert versions[0].change_reason == "no longer active"

    restored = lifecycle.restore_memory(cred.token, original.id, reason="reopened")
    assert restored.status == MemoryStatus.ACTIVE
    assert memories.search_memories(cred.token, "deployment")

    # Idempotent re-restore creates no extra version snapshot.
    restored_again = lifecycle.restore_memory(cred.token, original.id)
    assert restored_again == restored
    assert len(memories.get_versions(cred.token, original.id)) == 2

    connection = memories.memories.database.connect()
    try:
        events = [
            row["event_type"]
            for row in connection.execute(
                "SELECT event_type FROM audit_events WHERE memory_id = ? ORDER BY created_at ASC",
                (str(original.id),),
            ).fetchall()
        ]
        assert events == ["memory.created", "memory.archived", "memory.restored"]
    finally:
        connection.close()


def test_restore_rejects_expired_or_superseded_memory(authorized_memora) -> None:
    memories, _agents, cred = authorized_memora
    lifecycle = LifecycleService(memories.memories.database)
    past = datetime.now(UTC) - timedelta(hours=1)

    expiring = memories.create_memory(cred.token, _make_memory("Expiring note", expires_at=past))
    lifecycle.archive_memory(cred.token, expiring.id)
    with pytest.raises(InvalidStateTransition, match="expired"):
        lifecycle.restore_memory(cred.token, expiring.id)

    old = memories.create_memory(cred.token, _make_memory("Old fact"))
    lifecycle.supersede_memory(cred.token, old.id, _make_memory("New fact"))
    with pytest.raises(InvalidStateTransition, match="superseded"):
        lifecycle.restore_memory(cred.token, old.id)
    with pytest.raises(InvalidStateTransition, match="superseded"):
        lifecycle.archive_memory(cred.token, old.id)


def test_supersede_creates_replacement_links_graph_and_excludes_old_from_fts(
    authorized_memora,
) -> None:
    memories, _agents, cred = authorized_memora
    db = memories.memories.database
    lifecycle = LifecycleService(db)
    graph = GraphService(db)

    old = memories.create_memory(cred.token, _make_memory("Database engine is Postgres."))
    result = lifecycle.supersede_memory(
        cred.token,
        old.id,
        _make_memory("Database engine is SQLite."),
        reason="Switched to local-first storage",
    )

    assert result.superseded_memory.status == MemoryStatus.SUPERSEDED
    assert result.superseded_memory.superseded_by_memory_id == result.replacement_memory.id
    assert result.replacement_memory.status == MemoryStatus.ACTIVE
    assert result.relationship is not None
    assert result.relationship.relationship_type == "supersedes"
    assert result.relationship.directed is True
    assert result.relationship.source_id == result.replacement_memory.id
    assert result.relationship.target_id == old.id

    assert memories.search_memories(cred.token, "Postgres") == []
    assert [r.memory.id for r in memories.search_memories(cred.token, "SQLite")] == [
        result.replacement_memory.id
    ]

    # Version snapshot preserved.
    versions = memories.get_versions(cred.token, old.id)
    assert len(versions) == 1
    assert set(versions[0].changed_fields) == {"status", "superseded_by_memory_id"}

    # Graph traversal with include_inactive_memories=True exposes lineage.
    traversal = graph.traverse(
        cred.token,
        GraphNodeRef(node_type=NodeType.MEMORY, node_id=result.replacement_memory.id),
        GraphTraversalOptions(max_depth=1, include_inactive_memories=True),
    )
    assert {n.node_id for n in traversal.nodes} == {result.replacement_memory.id, old.id}

    # Self-supersede and re-supersede rejected.
    with pytest.raises(ValueError, match="itself"):
        lifecycle.supersede_memory(
            cred.token, result.replacement_memory.id, result.replacement_memory.id
        )
    with pytest.raises(InvalidStateTransition, match="superseded"):
        lifecycle.supersede_memory(cred.token, old.id, _make_memory("Third version"))


def test_supersede_existing_memory_works_with_update_only_same_scope(
    tmp_database: Database,
) -> None:
    migrate_database(tmp_database)
    agents = AgentRepository(tmp_database)
    writer = agents.register("writer")
    updater = agents.register("updater")
    for op in (PermissionOperation.READ, PermissionOperation.WRITE):
        agents.set_permission(writer.agent.id, Scope.PROJECT, op, scope_id="alpha")
    for op in (PermissionOperation.READ, PermissionOperation.UPDATE):
        agents.set_permission(updater.agent.id, Scope.PROJECT, op, scope_id="alpha")

    memories = MemoryService(tmp_database)
    lifecycle = LifecycleService(tmp_database)
    old = memories.create_memory(writer.token, _make_memory("Version 1"))
    new = memories.create_memory(writer.token, _make_memory("Version 2"))

    res = lifecycle.supersede_memory(updater.token, old.id, new.id, reason="confirmed v2")
    assert res.superseded_memory.status == MemoryStatus.SUPERSEDED
    assert res.superseded_memory.superseded_by_memory_id == new.id

    # Reader without UPDATE cannot archive.
    reader = agents.register("reader")
    agents.set_permission(
        reader.agent.id, Scope.PROJECT, PermissionOperation.READ, scope_id="alpha"
    )
    with pytest.raises(AccessDenied):
        lifecycle.archive_memory(reader.token, new.id)


def test_temporal_validity_filtering(authorized_memora) -> None:
    memories, _agents, cred = authorized_memora
    lifecycle = LifecycleService(memories.memories.database)
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    t1 = t0 + timedelta(days=10)
    t2 = t0 + timedelta(days=20)
    t3 = t0 + timedelta(days=30)

    past_fact = memories.create_memory(
        cred.token,
        _make_memory("Valid Jan 1-11", valid_from=t0, valid_until=t1),
    )
    current_fact = memories.create_memory(
        cred.token,
        _make_memory("Valid Jan 10-31", valid_from=t1, valid_until=t3),
    )
    expiring_fact = memories.create_memory(
        cred.token,
        _make_memory("Expires Jan 20", valid_from=t0, expires_at=t2),
    )

    assert is_memory_valid_at(past_fact, at=t0 + timedelta(days=5))
    assert not is_memory_valid_at(past_fact, at=t1)
    assert is_memory_valid_at(current_fact, at=t2)
    assert not is_memory_valid_at(expiring_fact, at=t2)

    valid_at_day_5 = lifecycle.get_valid_memories(cred.token, at=t0 + timedelta(days=5))
    assert {m.id for m in valid_at_day_5} == {past_fact.id, expiring_fact.id}

    valid_at_day_20 = lifecycle.get_valid_memories(cred.token, at=t2)
    assert {m.id for m in valid_at_day_20} == {current_fact.id}

    # MemoryFilter supports valid_at + include_expired directly too.
    page = memories.list_memories(
        cred.token,
        MemoryFilter(valid_at=t2, include_expired=False),
    )
    assert [m.id for m in page.items] == [current_fact.id]


def test_cleanup_expires_due_memories_idempotently_and_purges_old_tombstones(
    authorized_memora,
) -> None:
    memories, _agents, cred = authorized_memora
    db = memories.memories.database
    lifecycle = LifecycleService(db)
    base = datetime(2026, 6, 1, tzinfo=UTC)

    due = memories.create_memory(
        cred.token,
        _make_memory("Expired cache fact", expires_at=base - timedelta(minutes=5)),
    )
    future = memories.create_memory(
        cred.token,
        _make_memory("Still valid fact", expires_at=base + timedelta(days=5)),
    )
    tombstone = memories.create_memory(cred.token, _make_memory("Old tombstone"))
    connection = db.connect()
    try:
        connection.execute(
            "UPDATE memories SET status = 'deleted', updated_at = ? WHERE id = ?",
            ("2026-01-01T00:00:00.000000Z", str(tombstone.id)),
        )
        connection.commit()
    finally:
        connection.close()

    first = lifecycle.run_cleanup(
        cred.token,
        now=base,
        rebuild_index=True,
        purge_tombstones_before=base - timedelta(days=30),
    )
    assert first.expired_count == 1
    assert first.expired_memory_ids == [due.id]
    assert first.tombstoned_purged_count == 1
    assert first.reindexed_count == 1

    # Expired memory is archived (history preserved, NOT deleted) and absent from FTS.
    assert memories.get_memory(cred.token, due.id).status == MemoryStatus.ARCHIVED
    assert memories.search_memories(cred.token, "cache") == []
    assert len(memories.get_versions(cred.token, due.id)) == 1
    assert memories.get_memory(cred.token, future.id).status == MemoryStatus.ACTIVE

    # Rerunning cleanup is strictly idempotent.
    second = lifecycle.run_cleanup(
        now=base,
        rebuild_index=True,
        purge_tombstones_before=base - timedelta(days=30),
    )
    assert second.expired_count == 0
    assert second.expired_memory_ids == []
    assert second.tombstoned_purged_count == 0
    assert second.reindexed_count == 1

    connection = db.connect()
    try:
        audit_types = {
            row["event_type"]
            for row in connection.execute("SELECT event_type FROM audit_events").fetchall()
        }
        assert {"memory.expired", "memory.tombstone_purged"} <= audit_types
    finally:
        connection.close()


def test_find_and_explicitly_expire_memory_with_scope_enforcement(
    tmp_database: Database,
) -> None:
    migrate_database(tmp_database)
    agents = AgentRepository(tmp_database)
    admin = agents.register("admin")
    for scope in Scope:
        for op in PermissionOperation:
            agents.set_permission(admin.agent.id, scope, op)

    alpha_updater = agents.register("alpha-updater")
    for op in (PermissionOperation.READ, PermissionOperation.UPDATE):
        agents.set_permission(alpha_updater.agent.id, Scope.PROJECT, op, scope_id="alpha")

    alpha_reader = agents.register("alpha-reader")
    agents.set_permission(
        alpha_reader.agent.id, Scope.PROJECT, PermissionOperation.READ, scope_id="alpha"
    )

    memories = MemoryService(tmp_database)
    lifecycle = LifecycleService(tmp_database)
    base = datetime(2026, 7, 1, tzinfo=UTC)

    alpha_due = memories.create_memory(
        admin.token, _make_memory("Alpha expired", scope_id="alpha", expires_at=base)
    )
    alpha_future = memories.create_memory(
        admin.token,
        _make_memory("Alpha future", scope_id="alpha", expires_at=base + timedelta(days=2)),
    )
    beta_due = memories.create_memory(
        admin.token, _make_memory("Beta expired", scope_id="beta", expires_at=base)
    )

    # Read-only preview is permission-filtered and does not mutate state.
    assert [m.id for m in lifecycle.find_expired_memories(alpha_reader.token, now=base)] == [
        alpha_due.id
    ]
    assert memories.get_memory(admin.token, alpha_due.id).status == MemoryStatus.ACTIVE

    # Reader cannot expire via cleanup.
    reader_cleanup = lifecycle.run_cleanup(alpha_reader.token, now=base)
    assert reader_cleanup.expired_count == 0

    # Explicit expire rejects non-expired memory.
    with pytest.raises(InvalidStateTransition, match="expires_at"):
        lifecycle.expire_memory(alpha_updater.token, alpha_future.id, now=base)

    # Explicit expire archives the due memory with audit + version snapshot and is idempotent.
    expired = lifecycle.expire_memory(alpha_updater.token, alpha_due.id, now=base)
    assert expired.status == MemoryStatus.ARCHIVED
    assert lifecycle.expire_memory(alpha_updater.token, alpha_due.id, now=base) == expired
    assert len(memories.get_versions(admin.token, alpha_due.id)) == 1
    assert memories.get_memory(admin.token, beta_due.id).status == MemoryStatus.ACTIVE

    # Scoped cleanup by alpha_updater never touches beta_due.
    scoped_cleanup = lifecycle.run_cleanup(alpha_updater.token, now=base)
    assert scoped_cleanup.expired_count == 0
    assert memories.get_memory(admin.token, beta_due.id).status == MemoryStatus.ACTIVE


def test_supersede_rolls_back_atomically_and_rejects_naive_timestamps(
    tmp_database: Database,
) -> None:
    import uuid

    migrate_database(tmp_database)
    agents = AgentRepository(tmp_database)
    alpha_only = agents.register("alpha-only")
    for op in (PermissionOperation.READ, PermissionOperation.WRITE, PermissionOperation.UPDATE):
        agents.set_permission(alpha_only.agent.id, Scope.PROJECT, op, scope_id="alpha")

    memories = MemoryService(tmp_database)
    lifecycle = LifecycleService(tmp_database)

    old = memories.create_memory(alpha_only.token, _make_memory("Old alpha"))
    # Denied target scope leaves old memory ACTIVE.
    with pytest.raises(AccessDenied):
        lifecycle.supersede_memory(
            alpha_only.token,
            old.id,
            _make_memory("Unauthorized beta", scope_id="beta", project_id="beta"),
        )
    assert memories.get_memory(alpha_only.token, old.id).status == MemoryStatus.ACTIVE

    # Missing old memory rolls back newly created replacement memory.
    with pytest.raises(LookupError):
        lifecycle.supersede_memory(
            alpha_only.token,
            uuid.uuid4(),
            _make_memory("Should roll back"),
        )
    assert memories.list_memories(alpha_only.token, MemoryFilter()).total == 1

    # Naive timestamps are rejected everywhere.
    naive = datetime(2026, 7, 1)
    with pytest.raises(ValueError, match="timezone"):
        lifecycle.get_valid_memories(alpha_only.token, at=naive)
    with pytest.raises(ValueError, match="timezone"):
        lifecycle.run_cleanup(now=naive)
    with pytest.raises(ValueError, match="timezone"):
        memories.list_memories(alpha_only.token, MemoryFilter(valid_at=naive))


def test_forgetting_replacement_clears_superseded_by_and_preserves_history(
    authorized_memora,
) -> None:
    memories, _agents, cred = authorized_memora
    lifecycle = LifecycleService(memories.memories.database)

    old = memories.create_memory(cred.token, _make_memory("Original fact"))
    res = lifecycle.supersede_memory(cred.token, old.id, _make_memory("Replacement fact"))
    assert res.superseded_memory.superseded_by_memory_id == res.replacement_memory.id

    memories.forget_memory(cred.token, res.replacement_memory.id)

    refreshed = memories.get_memory(cred.token, old.id)
    assert refreshed.status == MemoryStatus.SUPERSEDED
    assert refreshed.superseded_by_memory_id is None
    assert len(memories.get_versions(cred.token, old.id)) == 1
