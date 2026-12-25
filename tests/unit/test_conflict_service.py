import json
from datetime import UTC, datetime

import pytest

from memora.database.connection import Database
from memora.database.migrations import migrate_database
from memora.models.conflict import (
    CandidateType,
    ConflictDetectionOptions,
    ConflictResolutionRequest,
    ConflictStatus,
    MatchKind,
    ResolutionAction,
)
from memora.models.memory import MemoryCreate, MemoryStatus, PermissionOperation, Scope
from memora.repositories.agents import AgentRepository
from memora.repositories.memories import AccessDenied
from memora.services.conflict_service import (
    ConflictNotFound,
    ConflictService,
    InvalidConflictState,
)
from memora.services.memory_service import MemoryService


def _mem(content: str, **overrides: object) -> MemoryCreate:
    values: dict[str, object] = {
        "content": content,
        "memory_type": "fact",
        "scope": Scope.PROJECT,
        "scope_id": "alpha",
        "project_id": "alpha",
    }
    values.update(overrides)
    return MemoryCreate.model_validate(values)


def test_exact_and_near_duplicate_detection_is_idempotent_and_non_destructive(
    authorized_memora,
) -> None:
    memories, _agents, cred = authorized_memora
    conflicts = ConflictService(memories.memories.database)

    m1 = memories.create_memory(
        cred.token, _mem("The project uses SQLite for persistent local storage.")
    )
    m2 = memories.create_memory(
        cred.token, _mem("  the project uses   SQLite for persistent local storage.  ")
    )
    m3 = memories.create_memory(
        cred.token, _mem("The project uses SQLite for durable local storage.")
    )
    memories.create_memory(cred.token, _mem("Unrelated note about frontend accessibility audits."))

    scan1 = conflicts.detect_candidates(
        cred.token, ConflictDetectionOptions(similarity_threshold=0.70)
    )
    assert scan1.created_count == 3
    by_kind = {}
    for item in scan1.candidates:
        assert item.is_heuristic is True
        assert item.memory_a_id < item.memory_b_id
        assert item.status == ConflictStatus.OPEN
        by_kind.setdefault(item.match_kind, []).append(item)

    assert len(by_kind[MatchKind.EXACT_DUPLICATE]) == 1
    exact = by_kind[MatchKind.EXACT_DUPLICATE][0]
    assert {exact.memory_a_id, exact.memory_b_id} == {m1.id, m2.id}
    assert exact.similarity == 1.0

    assert len(by_kind[MatchKind.NEAR_DUPLICATE]) == 2
    for near in by_kind[MatchKind.NEAR_DUPLICATE]:
        assert m3.id in {near.memory_a_id, near.memory_b_id}
        assert "jaccard" in near.details
        assert "sequence_ratio" in near.details

    # Detection NEVER silently modifies, archives, or deletes memories.
    for mid in (m1.id, m2.id, m3.id):
        assert memories.get_memory(cred.token, mid).status == MemoryStatus.ACTIVE

    # Rerunning scan creates no duplicate candidates.
    scan2 = conflicts.detect_candidates(
        cred.token, ConflictDetectionOptions(similarity_threshold=0.70)
    )
    assert scan2.created_count == 0
    assert scan2.detected_count == 3


def test_subject_attribute_conflict_respects_temporal_validity(authorized_memora) -> None:
    memories, _agents, cred = authorized_memora
    conflicts = ConflictService(memories.memories.database)
    t0 = datetime(2025, 1, 1, tzinfo=UTC)
    t1 = datetime(2026, 1, 1, tzinfo=UTC)
    t2 = datetime(2027, 1, 1, tzinfo=UTC)

    # Non-overlapping validity windows -> NOT a conflict!
    memories.create_memory(
        cred.token,
        _mem(
            "Team used Postgres in 2025.",
            subject="Memora",
            predicate="storage_engine",
            object="Postgres",
            valid_from=t0,
            valid_until=t1,
        ),
    )
    current = memories.create_memory(
        cred.token,
        _mem(
            "Team uses SQLite starting 2026.",
            subject="Memora",
            predicate="storage_engine",
            object="SQLite",
            valid_from=t1,
            valid_until=t2,
        ),
    )
    assert conflicts.detect_candidates(cred.token).candidates == []

    # Overlapping validity window -> conflict candidate!
    conflicting = memories.create_memory(
        cred.token,
        _mem(
            "Team uses DuckDB for storage.",
            subject="  memora ",
            predicate="Storage_Engine",
            object="DuckDB",
            valid_from=t1,
        ),
    )
    scan = conflicts.detect_candidates(cred.token)
    assert len(scan.candidates) == 1
    candidate = scan.candidates[0]
    assert candidate.candidate_type == CandidateType.CONFLICT
    assert candidate.match_kind == MatchKind.SUBJECT_ATTRIBUTE_CONFLICT
    assert candidate.is_heuristic is True
    assert {candidate.memory_a_id, candidate.memory_b_id} == {current.id, conflicting.id}
    assert "heuristic only" in candidate.reason


@pytest.mark.parametrize(
    ("action", "expected_status", "expected_a", "expected_b", "winner_is"),
    [
        (
            ResolutionAction.KEEP_BOTH,
            ConflictStatus.RESOLVED,
            MemoryStatus.ACTIVE,
            MemoryStatus.ACTIVE,
            None,
        ),
        (
            ResolutionAction.DISMISS,
            ConflictStatus.DISMISSED,
            MemoryStatus.ACTIVE,
            MemoryStatus.ACTIVE,
            None,
        ),
        (
            ResolutionAction.KEEP_A,
            ConflictStatus.RESOLVED,
            MemoryStatus.ACTIVE,
            MemoryStatus.ARCHIVED,
            "a",
        ),
        (
            ResolutionAction.KEEP_B,
            ConflictStatus.RESOLVED,
            MemoryStatus.ARCHIVED,
            MemoryStatus.ACTIVE,
            "b",
        ),
        (
            ResolutionAction.ARCHIVE_A,
            ConflictStatus.RESOLVED,
            MemoryStatus.ARCHIVED,
            MemoryStatus.ACTIVE,
            None,
        ),
        (
            ResolutionAction.ARCHIVE_B,
            ConflictStatus.RESOLVED,
            MemoryStatus.ACTIVE,
            MemoryStatus.ARCHIVED,
            None,
        ),
        (
            ResolutionAction.SUPERSEDE_A_WITH_B,
            ConflictStatus.RESOLVED,
            MemoryStatus.SUPERSEDED,
            MemoryStatus.ACTIVE,
            "b",
        ),
        (
            ResolutionAction.SUPERSEDE_B_WITH_A,
            ConflictStatus.RESOLVED,
            MemoryStatus.ACTIVE,
            MemoryStatus.SUPERSEDED,
            "a",
        ),
    ],
)
def test_explicit_resolution_actions_preserve_history_and_audit(
    authorized_memora,
    action: ResolutionAction,
    expected_status: ConflictStatus,
    expected_a: MemoryStatus,
    expected_b: MemoryStatus,
    winner_is: str | None,
) -> None:
    memories, _agents, cred = authorized_memora
    conflicts = ConflictService(memories.memories.database)

    memories.create_memory(
        cred.token,
        _mem("Default port is 8000.", subject="api", predicate="port", object="8000"),
    )
    memories.create_memory(
        cred.token,
        _mem("Default port is 8765.", subject="api", predicate="port", object="8765"),
    )
    scan = conflicts.detect_candidates(cred.token)
    candidate = next(
        c for c in scan.candidates if c.match_kind == MatchKind.SUBJECT_ATTRIBUTE_CONFLICT
    )

    resolved = conflicts.resolve_candidate(
        cred.token,
        candidate.id,
        ConflictResolutionRequest(action=action, resolution="Reviewed by owner"),
    )
    assert resolved.status == expected_status
    assert resolved.resolution_action == action
    assert resolved.resolved_by_agent_id == cred.agent.id
    assert resolved.resolved_at is not None

    expected_winner = (
        candidate.memory_a_id
        if winner_is == "a"
        else candidate.memory_b_id
        if winner_is == "b"
        else None
    )
    assert resolved.winning_memory_id == expected_winner

    mem_a = memories.get_memory(cred.token, candidate.memory_a_id)
    mem_b = memories.get_memory(cred.token, candidate.memory_b_id)
    assert mem_a.status == expected_a
    assert mem_b.status == expected_b

    if expected_a != MemoryStatus.ACTIVE:
        assert len(memories.get_versions(cred.token, mem_a.id)) == 1
    if expected_b != MemoryStatus.ACTIVE:
        assert len(memories.get_versions(cred.token, mem_b.id)) == 1

    # Re-resolving is rejected; re-scanning does NOT reopen resolved/dismissed candidate.
    with pytest.raises(InvalidConflictState):
        conflicts.resolve_candidate(
            cred.token,
            candidate.id,
            ConflictResolutionRequest(action=ResolutionAction.DISMISS, resolution="Second attempt"),
        )
    rescan = conflicts.detect_candidates(cred.token)
    assert rescan.created_count == 0
    assert conflicts.get_candidate(cred.token, candidate.id).status == expected_status

    # Audit event exists and contains no raw memory content.
    expected_event = (
        "conflict.dismissed" if action == ResolutionAction.DISMISS else "conflict.resolved"
    )
    connection = memories.memories.database.connect()
    try:
        event = connection.execute(
            "SELECT event_type, details FROM audit_events WHERE event_type = ? "
            "ORDER BY created_at DESC LIMIT 1",
            (expected_event,),
        ).fetchone()
        assert event is not None
        details = json.loads(event["details"])
        assert details["candidate_id"] == str(candidate.id)
        assert details["action"] == action.value
        assert "Default port is" not in event["details"]
    finally:
        connection.close()


def test_conflict_detection_and_resolution_enforce_double_endpoint_permissions(
    tmp_database: Database,
) -> None:
    migrate_database(tmp_database)
    agents = AgentRepository(tmp_database)
    admin = agents.register("admin")
    for scope in Scope:
        for op in PermissionOperation:
            agents.set_permission(admin.agent.id, scope, op)

    reader_alpha = agents.register("reader-alpha")
    agents.set_permission(
        reader_alpha.agent.id, Scope.PROJECT, PermissionOperation.READ, scope_id="alpha"
    )

    memories = MemoryService(tmp_database)
    conflicts = ConflictService(tmp_database)

    memories.create_memory(
        admin.token, _mem("Shared secret value.", scope=Scope.PROJECT, scope_id="alpha")
    )
    memories.create_memory(
        admin.token, _mem("Shared secret value.", scope=Scope.PERSONAL, scope_id="owner")
    )
    # Cross-scope duplicate detected by admin.
    scan = conflicts.detect_candidates(admin.token, ConflictDetectionOptions(cross_scope=True))
    assert len(scan.candidates) == 1
    candidate = scan.candidates[0]

    # reader_alpha cannot see or resolve cross-scope candidate.
    assert conflicts.list_candidates(reader_alpha.token) == []
    with pytest.raises(ConflictNotFound):
        conflicts.get_candidate(reader_alpha.token, candidate.id)
    with pytest.raises(ConflictNotFound):
        conflicts.resolve_candidate(
            reader_alpha.token,
            candidate.id,
            ConflictResolutionRequest(action=ResolutionAction.DISMISS, resolution="attempt"),
        )

    # Same-scope candidate visible to reader_alpha, but mutating resolution requires UPDATE.
    memories.create_memory(
        admin.token, _mem("Same scope duplicate.", scope=Scope.PROJECT, scope_id="alpha")
    )
    memories.create_memory(
        admin.token, _mem("Same scope duplicate.", scope=Scope.PROJECT, scope_id="alpha")
    )
    alpha_scan = conflicts.detect_candidates(reader_alpha.token)
    assert len(alpha_scan.candidates) == 1
    with pytest.raises(AccessDenied):
        conflicts.resolve_candidate(
            reader_alpha.token,
            alpha_scan.candidates[0].id,
            ConflictResolutionRequest(action=ResolutionAction.KEEP_A, resolution="try mutate"),
        )

    # Cross-scope updater with UPDATE on alpha only rolls back cleanly when KEEP_A targets beta.
    partial_updater = agents.register("partial-updater")
    agents.set_permission(
        partial_updater.agent.id, Scope.PROJECT, PermissionOperation.READ, scope_id="alpha"
    )
    agents.set_permission(
        partial_updater.agent.id, Scope.PROJECT, PermissionOperation.UPDATE, scope_id="alpha"
    )
    agents.set_permission(
        partial_updater.agent.id, Scope.PERSONAL, PermissionOperation.READ, scope_id="owner"
    )
    with pytest.raises(AccessDenied):
        conflicts.resolve_candidate(
            partial_updater.token,
            candidate.id,
            ConflictResolutionRequest(
                action=ResolutionAction.KEEP_A
                if memories.get_memory(admin.token, candidate.memory_a_id).scope == Scope.PROJECT
                else ResolutionAction.KEEP_B,
                resolution="try archiving personal memory",
            ),
        )
    assert conflicts.get_candidate(admin.token, candidate.id).status == ConflictStatus.OPEN


def test_normalized_identical_objects_are_not_flagged_as_conflict(authorized_memora) -> None:
    memories, _agents, cred = authorized_memora
    conflicts = ConflictService(memories.memories.database)

    memories.create_memory(
        cred.token,
        _mem(
            "Primary DB choice documented in RFC 1.",
            subject="Memora",
            predicate="storage_engine",
            object="SQLite.",
        ),
    )
    memories.create_memory(
        cred.token,
        _mem(
            "Totally separate note confirming engine.",
            subject="  memora ",
            predicate="Storage Engine",
            object="  sqlite ",
        ),
    )
    scan = conflicts.detect_candidates(
        cred.token, ConflictDetectionOptions(similarity_threshold=0.95)
    )
    assert [c for c in scan.candidates if c.candidate_type == CandidateType.CONFLICT] == []


def test_predicate_underscore_space_and_punctuation_sensitive_objects(authorized_memora) -> None:
    memories, _agents, cred = authorized_memora
    conflicts = ConflictService(memories.memories.database)

    # Underscore vs space predicate names normalize identically.
    memories.create_memory(
        cred.token,
        _mem(
            "Primary database is Postgres.",
            subject="Memora",
            predicate="storage_engine",
            object="Postgres",
        ),
    )
    memories.create_memory(
        cred.token,
        _mem(
            "Primary database is SQLite.",
            subject="memora",
            predicate="Storage Engine",
            object="SQLite",
        ),
    )
    # Sign/symbol differences in object values are preserved and detected.
    memories.create_memory(
        cred.token,
        _mem(
            "Offset is negative ten.",
            subject="Calibration",
            predicate="offset",
            object="-10",
        ),
    )
    memories.create_memory(
        cred.token,
        _mem(
            "Offset is positive ten.",
            subject="Calibration",
            predicate="offset",
            object="10",
        ),
    )
    memories.create_memory(
        cred.token,
        _mem(
            "Language is C++.",
            subject="Parser",
            predicate="language",
            object="C++",
        ),
    )
    memories.create_memory(
        cred.token,
        _mem(
            "Language is C#.",
            subject="Parser",
            predicate="language",
            object="C#",
        ),
    )

    scan = conflicts.detect_candidates(
        cred.token, ConflictDetectionOptions(similarity_threshold=0.95)
    )
    conflict_predicates = {
        c.details["predicate"]
        for c in scan.candidates
        if c.match_kind == MatchKind.SUBJECT_ATTRIBUTE_CONFLICT
    }
    assert conflict_predicates == {"storage engine", "offset", "language"}


def test_punctuation_only_contents_not_flagged_and_validation_bounds(authorized_memora) -> None:
    from pydantic import ValidationError

    memories, _agents, cred = authorized_memora
    conflicts = ConflictService(memories.memories.database)

    memories.create_memory(cred.token, _mem("!!!"))
    memories.create_memory(cred.token, _mem("???"))

    scan = conflicts.detect_candidates(
        cred.token, ConflictDetectionOptions(similarity_threshold=0.1)
    )
    assert scan.candidates == []

    with pytest.raises(ValueError, match="offset"):
        conflicts.list_candidates(cred.token, offset=-1)
    with pytest.raises(ValueError, match="limit"):
        conflicts.list_candidates(cred.token, limit=0)
    with pytest.raises(ValueError, match="limit"):
        conflicts.list_candidates(cred.token, limit=501)
    with pytest.raises(ValidationError, match="blank"):
        ConflictDetectionOptions(scope_id="   ")
    with pytest.raises(ValidationError, match="blank"):
        ConflictDetectionOptions(project_id="   ")
