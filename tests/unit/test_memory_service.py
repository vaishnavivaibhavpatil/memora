import json
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from memora.models.memory import (
    MemoryCreate,
    MemoryFilter,
    MemoryStatus,
    MemoryUpdate,
    PermissionOperation,
    Scope,
    SourceType,
)
from memora.repositories.agents import AgentRepository, InvalidAgentIdentity
from memora.repositories.memories import AccessDenied, MemoryNotFound
from memora.services.memory_service import MemoryService


def memory_input(**overrides: object) -> MemoryCreate:
    values: dict[str, object] = {
        "content": "The project uses SQLite for durable storage.",
        "memory_type": "fact",
        "scope": Scope.PROJECT,
        "scope_id": "project-alpha",
        "project_id": "project-alpha",
        "source_name": "design meeting",
        "source_reference": "meeting://2026-02-01",
        "metadata": {"verified": True, "tags": ["database"]},
    }
    values.update(overrides)
    return MemoryCreate.model_validate(values)


def test_create_retrieve_provenance_and_creation_audit(authorized_memora) -> None:
    service, _agents, credential = authorized_memora
    memory = service.create_memory(credential.token, memory_input())

    assert memory.content == "The project uses SQLite for durable storage."
    assert memory.source_agent_id == credential.agent.id
    assert memory.metadata["verified"] is True
    sources = service.get_sources(credential.token, memory.id)
    assert len(sources) == 1
    assert sources[0].source_name == "design meeting"
    assert sources[0].source_reference == "meeting://2026-02-01"
    assert service.get_memory(credential.token, memory.id) == memory

    connection = service.memories.database.connect()
    try:
        audit = connection.execute(
            "SELECT event_type, actor_agent_id, details FROM audit_events WHERE memory_id = ?",
            (str(memory.id),),
        ).fetchone()
        assert audit["event_type"] == "memory.created"
        assert audit["actor_agent_id"] == str(credential.agent.id)
        assert json.loads(audit["details"])["scope_id"] == "project-alpha"
        assert "The project uses SQLite" not in audit["details"]
    finally:
        connection.close()


def test_update_preserves_complete_previous_version_and_audits_changes(
    authorized_memora,
) -> None:
    service, _agents, credential = authorized_memora
    original = service.create_memory(credential.token, memory_input())

    updated = service.update_memory(
        credential.token,
        original.id,
        MemoryUpdate(
            content="The project uses SQLite and FTS5.",
            confidence=0.85,
            change_reason="Added search-index decision",
        ),
    )

    assert updated.content == "The project uses SQLite and FTS5."
    assert updated.updated_at > original.updated_at
    history = service.get_versions(credential.token, original.id)
    assert len(history) == 1
    assert history[0].version == 1
    assert history[0].snapshot == original
    assert history[0].changed_by_agent_id == credential.agent.id
    assert set(history[0].changed_fields) == {"content", "confidence"}
    assert history[0].change_reason == "Added search-index decision"

    connection = service.memories.database.connect()
    try:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            connection.execute(
                "UPDATE memory_versions SET content = 'tampered' WHERE id = ?",
                (str(history[0].id),),
            )
        audit = connection.execute(
            "SELECT event_type, details FROM audit_events WHERE memory_id = ? "
            "ORDER BY created_at DESC LIMIT 1",
            (str(original.id),),
        ).fetchone()
        assert audit["event_type"] == "memory.updated"
        details = json.loads(audit["details"])
        assert set(details["changed_fields"]) == {"content", "confidence"}
        assert "change_reason" not in details
    finally:
        connection.close()


def test_list_filters_and_paginates_authorized_records(authorized_memora) -> None:
    service, _agents, credential = authorized_memora
    service.create_memory(credential.token, memory_input())
    service.create_memory(
        credential.token,
        memory_input(
            content="The project deploys with Uvicorn.",
            memory_type="decision",
            scope_id="project-beta",
            project_id="project-beta",
        ),
    )
    service.create_memory(
        credential.token,
        memory_input(
            content="Personal preference: concise release notes.",
            scope=Scope.PERSONAL,
            scope_id="user-1",
            project_id=None,
        ),
    )

    page = service.list_memories(
        credential.token,
        MemoryFilter(scope=Scope.PROJECT, project_id="project-alpha", offset=0, limit=1),
    )
    assert page.total == 1
    assert len(page.items) == 1
    assert page.items[0].scope_id == "project-alpha"

    all_memories = service.list_memories(credential.token, MemoryFilter(limit=2))
    assert all_memories.total == 3
    assert len(all_memories.items) == 2
    next_page = service.list_memories(credential.token, MemoryFilter(offset=2, limit=2))
    assert len(next_page.items) == 1


def test_list_filters_by_type_and_created_updated_date(authorized_memora) -> None:
    service, _agents, credential = authorized_memora
    fact = service.create_memory(credential.token, memory_input())
    service.create_memory(
        credential.token,
        memory_input(content="A decision record.", memory_type="decision"),
    )

    fact_page = service.list_memories(
        credential.token,
        MemoryFilter(
            memory_type="fact",
            created_after=fact.created_at,
            created_before=fact.created_at,
        ),
    )
    assert fact_page.total == 1
    assert fact_page.items[0].id == fact.id

    updated = service.update_memory(
        credential.token, fact.id, MemoryUpdate(content="Updated fact content.")
    )
    updated_page = service.list_memories(
        credential.token,
        MemoryFilter(updated_after=updated.updated_at, updated_before=updated.updated_at),
    )
    assert updated_page.total == 1
    assert updated_page.items[0].id == fact.id


def test_scopes_and_unregistered_identity_are_enforced(
    tmp_database,
) -> None:
    from memora.database.migrations import migrate_database

    migrate_database(tmp_database)
    agents = AgentRepository(tmp_database)
    writer = agents.register("project-only")
    reader = agents.register("second-project-only")
    for operation in (PermissionOperation.WRITE, PermissionOperation.READ):
        agents.set_permission(writer.agent.id, Scope.PROJECT, operation, scope_id="project-a")
    agents.set_permission(
        reader.agent.id, Scope.PROJECT, PermissionOperation.READ, scope_id="project-a"
    )
    agents.set_permission(
        writer.agent.id,
        Scope.PROJECT,
        PermissionOperation.UPDATE,
        scope_id="project-a",
    )
    service = MemoryService(tmp_database)
    project_memory = service.create_memory(
        writer.token,
        memory_input(scope_id="project-a", project_id="project-a"),
    )
    personal = agents.register("personal-agent")
    agents.set_permission(personal.agent.id, Scope.PERSONAL, PermissionOperation.WRITE)
    agents.set_permission(personal.agent.id, Scope.PERSONAL, PermissionOperation.READ)
    personal_memory = service.create_memory(
        personal.token,
        memory_input(
            content="Personal detail not shared with project agent.",
            scope=Scope.PERSONAL,
            scope_id="owner-a",
            project_id=None,
        ),
    )

    assert service.get_memory(reader.token, project_memory.id) == project_memory
    with pytest.raises(AccessDenied):
        service.update_memory(
            writer.token,
            project_memory.id,
            MemoryUpdate(scope_id="project-b", project_id="project-b"),
        )
    assert service.get_memory(writer.token, project_memory.id) == project_memory
    with pytest.raises(MemoryNotFound):
        service.get_memory(reader.token, personal_memory.id)
    with pytest.raises(AccessDenied):
        service.create_memory(
            reader.token,
            memory_input(content="Write is not permitted.", scope_id="project-a"),
        )

    session_agent = agents.register("session-only")
    agents.set_permission(
        session_agent.agent.id, Scope.SESSION, PermissionOperation.WRITE, scope_id="session-1"
    )
    agents.set_permission(
        session_agent.agent.id, Scope.SESSION, PermissionOperation.READ, scope_id="session-1"
    )
    session_memory = service.create_memory(
        session_agent.token,
        memory_input(
            content="Session-specific context.",
            scope=Scope.SESSION,
            scope_id="session-1",
            project_id=None,
        ),
    )
    with pytest.raises(MemoryNotFound):
        service.get_memory(reader.token, session_memory.id)

    with pytest.raises(InvalidAgentIdentity):
        service.list_memories("caller-supplied-agent-id", MemoryFilter())


def test_explicit_scope_deny_overrides_a_wildcard_grant(authorized_memora) -> None:
    service, agents, credential = authorized_memora
    memory = service.create_memory(credential.token, memory_input())
    agents.set_permission(
        credential.agent.id,
        Scope.PROJECT,
        PermissionOperation.READ,
        scope_id="project-alpha",
        granted=False,
    )
    with pytest.raises(MemoryNotFound):
        service.get_memory(credential.token, memory.id)


def test_update_and_delete_require_permissions(authorized_memora) -> None:
    service, agents, credential = authorized_memora
    memory = service.create_memory(credential.token, memory_input())
    agents.set_permission(
        credential.agent.id,
        Scope.PROJECT,
        PermissionOperation.UPDATE,
        scope_id="project-alpha",
        granted=False,
    )
    with pytest.raises(AccessDenied):
        service.update_memory(credential.token, memory.id, MemoryUpdate(content="Change denied."))

    agents.set_permission(
        credential.agent.id,
        Scope.PROJECT,
        PermissionOperation.UPDATE,
        scope_id="project-alpha",
    )
    agents.set_permission(
        credential.agent.id,
        Scope.PROJECT,
        PermissionOperation.DELETE,
        scope_id="project-alpha",
        granted=False,
    )
    with pytest.raises(AccessDenied):
        service.forget_memory(credential.token, memory.id)


def test_forget_removes_content_history_provenance_and_search_but_keeps_minimal_audit(
    authorized_memora,
) -> None:
    service, _agents, credential = authorized_memora
    memory = service.create_memory(credential.token, memory_input())
    service.update_memory(
        credential.token, memory.id, MemoryUpdate(content="Updated secret detail")
    )
    assert service.search_memories(credential.token, "secret detail")

    service.forget_memory(credential.token, memory.id)
    assert service.search_memories(credential.token, "secret detail") == []
    with pytest.raises(MemoryNotFound):
        service.get_memory(credential.token, memory.id)
    connection = service.memories.database.connect()
    try:
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM memories WHERE id = ?", (str(memory.id),)
            ).fetchone()[0]
            == 0
        )
        audit = connection.execute(
            "SELECT event_type, details FROM audit_events WHERE memory_id = ? "
            "ORDER BY created_at DESC LIMIT 1",
            (str(memory.id),),
        ).fetchone()
        assert audit["event_type"] == "memory.deleted"
        assert json.loads(audit["details"]) == {}
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM memory_versions WHERE memory_id = ?", (str(memory.id),)
            ).fetchone()[0]
            == 0
        )
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM memory_sources WHERE memory_id = ?", (str(memory.id),)
            ).fetchone()[0]
            == 0
        )
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM memory_fts WHERE memory_id = ?", (str(memory.id),)
            ).fetchone()[0]
            == 0
        )
        connection.execute(
            "INSERT INTO memory_fts (content, memory_id, memory_type, scope, scope_id) "
            "VALUES ('stale forgotten text', ?, 'fact', 'project', 'project-alpha')",
            (str(memory.id),),
        )
        connection.commit()
        assert service.search_memories(credential.token, "forgotten text") == []
    finally:
        connection.close()


def test_keyword_search_sync_filters_scope_and_rebuilds_index(authorized_memora) -> None:
    service, _agents, credential = authorized_memora
    memory = service.create_memory(
        credential.token,
        memory_input(content="Python sqlite indexing is deterministic."),
    )
    other_scope = service.create_memory(
        credential.token,
        memory_input(
            content="Python is used by a different project.",
            scope_id="project-beta",
            project_id="project-beta",
        ),
    )
    assert [result.memory.id for result in service.search_memories(credential.token, "Python")] == [
        memory.id,
        other_scope.id,
    ]
    assert [
        result.memory.id
        for result in service.search_memories(
            credential.token,
            "Python",
            MemoryFilter(scope_id="project-alpha"),
        )
    ] == [memory.id]

    service.update_memory(credential.token, memory.id, MemoryUpdate(content="Rust FTS index"))
    assert service.search_memories(credential.token, "sqlite") == []
    assert service.search_memories(credential.token, "Rust")

    connection = service.memories.database.connect()
    try:
        connection.execute("DELETE FROM memory_fts")
        connection.commit()
        assert connection.execute("SELECT COUNT(*) FROM memory_fts").fetchone()[0] == 0
    finally:
        connection.close()
    assert service.rebuild_search_index() == 2
    assert service.search_memories(credential.token, "Rust")


def test_search_rejects_empty_or_non_word_queries(authorized_memora) -> None:
    service, _agents, credential = authorized_memora
    with pytest.raises(ValueError, match="at least one word"):
        service.search_memories(credential.token, "!!!")


def test_idempotency_prevents_duplicates_and_rejects_key_reuse(authorized_memora) -> None:
    service, _agents, credential = authorized_memora
    data = memory_input(idempotency_key="request-1")
    first = service.create_memory(credential.token, data)
    retry = service.create_memory(credential.token, data)
    assert retry.id == first.id

    with pytest.raises(ValueError, match="different memory data"):
        service.create_memory(
            credential.token,
            memory_input(idempotency_key="request-1", content="Different payload"),
        )


def test_model_rejects_invalid_memory_and_filter_ranges() -> None:
    with pytest.raises(ValidationError):
        memory_input(content="   ")
    with pytest.raises(ValidationError):
        memory_input(confidence=1.1)
    with pytest.raises(ValidationError):
        MemoryFilter(offset=-1)
    with pytest.raises(ValidationError):
        MemoryUpdate()


def test_update_revalidates_combined_temporal_range_without_mutating_memory(
    authorized_memora,
) -> None:
    service, _agents, credential = authorized_memora
    valid_from = datetime.now(UTC)
    memory = service.create_memory(
        credential.token,
        memory_input(
            valid_from=valid_from,
            valid_until=valid_from + timedelta(days=2),
        ),
    )
    with pytest.raises(ValidationError, match="valid_until must be later"):
        service.update_memory(
            credential.token,
            memory.id,
            MemoryUpdate(valid_until=valid_from - timedelta(days=1)),
        )
    assert service.get_memory(credential.token, memory.id) == memory
    assert service.get_versions(credential.token, memory.id) == []


def test_import_source_retains_import_provenance(authorized_memora) -> None:
    service, _agents, credential = authorized_memora
    memory = service.create_memory(
        credential.token,
        memory_input(
            source_type=SourceType.IMPORT,
            source_name="portable archive",
            source_reference="archive.json#/memories/7",
            source_metadata={"archive_version": 1},
        ),
    )
    assert memory.source_type == SourceType.IMPORT
    source = service.get_sources(credential.token, memory.id)[0]
    assert source.imported_at is not None
    assert source.metadata == {"archive_version": 1}


def test_memory_id_is_stable_uuid_and_fts_query_cannot_change_search_syntax(
    authorized_memora,
) -> None:
    service, _agents, credential = authorized_memora
    memory = service.create_memory(credential.token, memory_input())
    assert isinstance(memory.id, uuid.UUID)
    assert service.search_memories(credential.token, '"OR" OR *') == []


def test_fts_trigger_excludes_archived_rows_and_delete_is_consistent(
    authorized_memora,
) -> None:
    service, _agents, credential = authorized_memora
    memory = service.create_memory(credential.token, memory_input())
    connection = service.memories.database.connect()
    try:
        connection.execute(
            "UPDATE memories SET status = 'archived' WHERE id = ?", (str(memory.id),)
        )
        connection.commit()
        archived_page = service.list_memories(
            credential.token, MemoryFilter(status=MemoryStatus.ARCHIVED)
        )
        assert [item.id for item in archived_page.items] == [memory.id]
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM memory_fts WHERE memory_id = ?", (str(memory.id),)
            ).fetchone()[0]
            == 0
        )
        connection.execute(
            "INSERT INTO memory_fts (content, memory_id, memory_type, scope, scope_id) "
            "VALUES ('stale injected', ?, 'fact', 'project', 'project-alpha')",
            (str(memory.id),),
        )
        connection.commit()
    finally:
        connection.close()
    assert service.search_memories(credential.token, "stale") == []
    assert service.rebuild_search_index() == 0


def test_forget_removes_only_relationships_connected_to_that_memory(authorized_memora) -> None:
    service, _agents, credential = authorized_memora
    memory = service.create_memory(credential.token, memory_input())
    connection = service.memories.database.connect()
    try:
        connection.executemany(
            "INSERT INTO relationships "
            "(id, source_type, source_id, target_type, target_id, relationship_type, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    str(uuid.uuid4()),
                    "memory",
                    str(memory.id),
                    "entity",
                    "e1",
                    "mentions",
                    "2026-01-01T00:00:00Z",
                ),
                (
                    str(uuid.uuid4()),
                    "entity",
                    "e2",
                    "memory",
                    str(memory.id),
                    "about",
                    "2026-01-01T00:00:00Z",
                ),
                (
                    str(uuid.uuid4()),
                    "entity",
                    "e3",
                    "entity",
                    "e4",
                    "related",
                    "2026-01-01T00:00:00Z",
                ),
            ],
        )
        connection.commit()
    finally:
        connection.close()

    service.forget_memory(credential.token, memory.id)
    connection = service.memories.database.connect()
    try:
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM relationships WHERE "
                "(source_type = 'memory' AND source_id = ?) OR "
                "(target_type = 'memory' AND target_id = ?)",
                (str(memory.id), str(memory.id)),
            ).fetchone()[0]
            == 0
        )
        assert connection.execute("SELECT COUNT(*) FROM relationships").fetchone()[0] == 1
    finally:
        connection.close()


def test_audit_events_are_append_only(authorized_memora) -> None:
    service, _agents, credential = authorized_memora
    memory = service.create_memory(credential.token, memory_input())
    connection = service.memories.database.connect()
    try:
        event_id = connection.execute(
            "SELECT id FROM audit_events WHERE memory_id = ?", (str(memory.id),)
        ).fetchone()["id"]
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute("UPDATE audit_events SET details = '{}' WHERE id = ?", (event_id,))
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute("DELETE FROM audit_events WHERE id = ?", (event_id,))
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM audit_events WHERE id = ?", (event_id,)
            ).fetchone()[0]
            == 1
        )
    finally:
        connection.close()


def test_search_does_not_leak_inaccessible_scope(tmp_database) -> None:
    from memora.database.migrations import migrate_database

    migrate_database(tmp_database)
    agents = AgentRepository(tmp_database)
    owner = agents.register("owner")
    agents.set_permission(owner.agent.id, Scope.PROJECT, PermissionOperation.WRITE)
    agents.set_permission(owner.agent.id, Scope.PROJECT, PermissionOperation.READ)
    service = MemoryService(tmp_database)
    memory = service.create_memory(
        owner.token,
        memory_input(content="confidential phrase", scope_id="secret-project"),
    )
    isolated = agents.register("isolated")
    agents.set_permission(
        isolated.agent.id,
        Scope.PROJECT,
        PermissionOperation.READ,
        scope_id="other-project",
    )
    assert service.search_memories(isolated.token, "confidential") == []
    assert memory.id not in {
        item.memory.id for item in service.search_memories(isolated.token, "confidential")
    }


def test_revoked_agent_credential_is_rejected(authorized_memora) -> None:
    service, _agents, credential = authorized_memora
    connection = service.memories.database.connect()
    try:
        connection.execute(
            "UPDATE agents SET is_active = 0 WHERE id = ?", (str(credential.agent.id),)
        )
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(InvalidAgentIdentity):
        service.list_memories(credential.token, MemoryFilter())


def test_permission_changes_are_audited(authorized_memora) -> None:
    _service, agents, credential = authorized_memora
    agents.set_permission(
        credential.agent.id,
        Scope.PERSONAL,
        PermissionOperation.READ,
        scope_id="profile-2",
        granted=False,
    )
    connection = agents.database.connect()
    try:
        event = connection.execute(
            "SELECT event_type, actor_agent_id, details FROM audit_events "
            "WHERE event_type = 'agent.permission_revoked' ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        assert event["actor_agent_id"] is None
        details = json.loads(event["details"])
        assert details["scope_id"] == "profile-2"
        assert details["operation"] == "read"
    finally:
        connection.close()


def test_update_rejects_null_required_fields_and_preserves_noop(authorized_memora) -> None:
    service, _agents, credential = authorized_memora
    memory = service.create_memory(credential.token, memory_input())
    with pytest.raises(ValidationError):
        MemoryUpdate.model_validate({"content": None})
    unchanged = service.update_memory(
        credential.token, memory.id, MemoryUpdate(content=memory.content)
    )
    assert unchanged == memory
    assert service.get_versions(credential.token, memory.id) == []
