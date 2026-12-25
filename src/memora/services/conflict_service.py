from __future__ import annotations

import difflib
import json
import re
import sqlite3
import unicodedata
import uuid
from collections import defaultdict
from typing import Any

from memora.database.connection import Database
from memora.models.conflict import (
    CandidateType,
    ConflictCandidate,
    ConflictDetectionOptions,
    ConflictResolutionRequest,
    ConflictScanResult,
    ConflictStatus,
    MatchKind,
    ResolutionAction,
)
from memora.models.memory import Memory, PermissionOperation, utc_now
from memora.repositories.agents import AgentRepository
from memora.repositories.memories import _memory_from_row
from memora.services.lifecycle_service import (
    archive_memory_in_tx,
    supersede_memory_in_tx,
)
from memora.services.permissions import (
    format_timestamp,
    insert_audit_event,
    json_dumps,
    normalize_text,
    permission_params,
    permission_predicate,
    require_permission,
)

_PUNCT_RE = re.compile(r"[\W_]+", flags=re.UNICODE)


class ConflictNotFound(LookupError):
    """Raised when a conflict candidate does not exist or is not accessible."""


class InvalidConflictState(ValueError):
    """Raised when attempting to resolve an already resolved or dismissed candidate."""


class ConflictService:
    """Deterministic, LLM-free duplicate and conflict candidate detection and resolution.

    Heuristic detections are always recorded as candidates requiring explicit human or
    authorized-agent resolution. Memories are never auto-merged or silently deleted.
    """

    def __init__(self, database: Database) -> None:
        self.database = database
        self.agents = AgentRepository(database)

    def detect_candidates(
        self,
        credential: str,
        options: ConflictDetectionOptions | None = None,
    ) -> ConflictScanResult:
        agent = self.agents.resolve_identity(credential)
        opts = options or ConflictDetectionOptions()
        now_str = _now_str()

        where = ["m.status = 'active'"]
        params: list[Any] = []
        if opts.scope is not None:
            where.append("m.scope = ?")
            params.append(opts.scope.value)
        if opts.scope_id is not None:
            where.append("m.scope_id = ?")
            params.append(opts.scope_id)
        if opts.project_id is not None:
            where.append("m.project_id = ?")
            params.append(opts.project_id)
        where.append(permission_predicate("m", PermissionOperation.READ))
        params.extend(permission_params(agent.id))

        with self.database.transaction() as connection:
            rows = connection.execute(
                f"SELECT m.* FROM memories AS m WHERE {' AND '.join(where)} ORDER BY m.id ASC",
                params,
            ).fetchall()

            groups: dict[tuple[str, str], list[tuple[Memory, str, str, frozenset[str]]]] = (
                defaultdict(list)
            )
            for row in rows:
                memory = _memory_from_row(row)
                group_key = (
                    ("*", "*") if opts.cross_scope else (memory.scope.value, memory.scope_id)
                )
                norm_text = _normalize_for_similarity(memory.content)
                tokens = frozenset(norm_text.split())
                groups[group_key].append(
                    (memory, str(row["normalized_content_hash"]), norm_text, tokens)
                )

            detected_candidates: list[ConflictCandidate] = []
            created_count = 0

            for items in groups.values():
                # Items are already sorted by memory.id ASC, guaranteeing memory_a_id < memory_b_id.
                for idx in range(len(items)):
                    mem_a, hash_a, norm_a, tokens_a = items[idx]
                    for jdx in range(idx + 1, len(items)):
                        mem_b, hash_b, norm_b, tokens_b = items[jdx]
                        findings = _evaluate_pair(
                            mem_a,
                            hash_a,
                            norm_a,
                            tokens_a,
                            mem_b,
                            hash_b,
                            norm_b,
                            tokens_b,
                            similarity_threshold=opts.similarity_threshold,
                        )
                        for candidate_type, match_kind, reason, similarity, details in findings:
                            candidate, created = _upsert_candidate_in_tx(
                                connection,
                                memory_a_id=mem_a.id,
                                memory_b_id=mem_b.id,
                                candidate_type=candidate_type,
                                match_kind=match_kind,
                                reason=reason,
                                similarity=similarity,
                                details=details,
                                now_str=now_str,
                            )
                            detected_candidates.append(candidate)
                            if created:
                                created_count += 1

        return ConflictScanResult(
            detected_count=len(detected_candidates),
            created_count=created_count,
            candidates=detected_candidates,
        )

    def list_candidates(
        self,
        credential: str,
        *,
        status: ConflictStatus | None = None,
        candidate_type: CandidateType | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> list[ConflictCandidate]:
        if offset < 0:
            raise ValueError("offset must be non-negative")
        if limit < 1 or limit > 500:
            raise ValueError("limit must be between 1 and 500")
        agent = self.agents.resolve_identity(credential)
        where: list[str] = []
        params: list[Any] = []
        if status is not None:
            where.append("c.status = ?")
            params.append(status.value)
        if candidate_type is not None:
            where.append("c.candidate_type = ?")
            params.append(candidate_type.value)
        where.append(permission_predicate("ma", PermissionOperation.READ))
        where.append(permission_predicate("mb", PermissionOperation.READ))
        params.extend(permission_params(agent.id))
        params.extend(permission_params(agent.id))
        params.extend([limit, offset])

        connection = self.database.connect()
        try:
            rows = connection.execute(
                "SELECT c.* FROM conflict_candidates AS c "
                "JOIN memories AS ma ON ma.id = c.memory_a_id "
                "JOIN memories AS mb ON mb.id = c.memory_b_id "
                f"WHERE {' AND '.join(where)} "
                "ORDER BY c.created_at DESC, c.id ASC LIMIT ? OFFSET ?",
                params,
            ).fetchall()
        finally:
            connection.close()
        return [_candidate_from_row(row) for row in rows]

    def get_candidate(
        self,
        credential: str,
        candidate_id: uuid.UUID,
    ) -> ConflictCandidate:
        agent = self.agents.resolve_identity(credential)
        connection = self.database.connect()
        try:
            row = connection.execute(
                "SELECT c.* FROM conflict_candidates AS c "
                "JOIN memories AS ma ON ma.id = c.memory_a_id "
                "JOIN memories AS mb ON mb.id = c.memory_b_id "
                "WHERE c.id = ? AND "
                + permission_predicate("ma", PermissionOperation.READ)
                + " AND "
                + permission_predicate("mb", PermissionOperation.READ),
                (str(candidate_id), *permission_params(agent.id), *permission_params(agent.id)),
            ).fetchone()
        finally:
            connection.close()
        if row is None:
            raise ConflictNotFound("Conflict candidate does not exist or is not accessible")
        return _candidate_from_row(row)

    def resolve_candidate(
        self,
        credential: str,
        candidate_id: uuid.UUID,
        request: ConflictResolutionRequest,
    ) -> ConflictCandidate:
        agent = self.agents.resolve_identity(credential)
        now_str = _now_str()

        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT c.* FROM conflict_candidates AS c "
                "JOIN memories AS ma ON ma.id = c.memory_a_id "
                "JOIN memories AS mb ON mb.id = c.memory_b_id "
                "WHERE c.id = ? AND "
                + permission_predicate("ma", PermissionOperation.READ)
                + " AND "
                + permission_predicate("mb", PermissionOperation.READ),
                (str(candidate_id), *permission_params(agent.id), *permission_params(agent.id)),
            ).fetchone()
            if row is None:
                raise ConflictNotFound("Conflict candidate does not exist or is not accessible")
            candidate = _candidate_from_row(row)
            if candidate.status != ConflictStatus.OPEN:
                raise InvalidConflictState(
                    f"Conflict candidate is already '{candidate.status.value}'"
                )

            mem_a = _memory_from_row(
                connection.execute(
                    "SELECT * FROM memories WHERE id = ?", (str(candidate.memory_a_id),)
                ).fetchone()
            )
            mem_b = _memory_from_row(
                connection.execute(
                    "SELECT * FROM memories WHERE id = ?", (str(candidate.memory_b_id),)
                ).fetchone()
            )

            winning_memory_id: uuid.UUID | None = None
            new_status = ConflictStatus.RESOLVED
            audit_event_type = "conflict.resolved"
            action = request.action

            if action == ResolutionAction.DISMISS:
                new_status = ConflictStatus.DISMISSED
                audit_event_type = "conflict.dismissed"
            elif action == ResolutionAction.KEEP_BOTH:
                pass
            elif action == ResolutionAction.KEEP_A:
                winning_memory_id = mem_a.id
                archive_memory_in_tx(
                    connection,
                    mem_b.id,
                    actor_agent_id=agent.id,
                    reason=f"conflict resolution ({action.value}): {request.resolution}",
                    enforce_permissions=True,
                    changed_at=now_str,
                )
            elif action == ResolutionAction.KEEP_B:
                winning_memory_id = mem_b.id
                archive_memory_in_tx(
                    connection,
                    mem_a.id,
                    actor_agent_id=agent.id,
                    reason=f"conflict resolution ({action.value}): {request.resolution}",
                    enforce_permissions=True,
                    changed_at=now_str,
                )
            elif action == ResolutionAction.ARCHIVE_A:
                archive_memory_in_tx(
                    connection,
                    mem_a.id,
                    actor_agent_id=agent.id,
                    reason=f"conflict resolution ({action.value}): {request.resolution}",
                    enforce_permissions=True,
                    changed_at=now_str,
                )
            elif action == ResolutionAction.ARCHIVE_B:
                archive_memory_in_tx(
                    connection,
                    mem_b.id,
                    actor_agent_id=agent.id,
                    reason=f"conflict resolution ({action.value}): {request.resolution}",
                    enforce_permissions=True,
                    changed_at=now_str,
                )
            elif action == ResolutionAction.SUPERSEDE_A_WITH_B:
                if mem_a.scope != mem_b.scope or mem_a.scope_id != mem_b.scope_id:
                    require_permission(
                        connection, agent.id, PermissionOperation.WRITE, mem_b.scope, mem_b.scope_id
                    )
                winning_memory_id = mem_b.id
                supersede_memory_in_tx(
                    connection,
                    old_memory_id=mem_a.id,
                    replacement_memory=mem_b,
                    actor_agent_id=agent.id,
                    changed_at=now_str,
                    reason=f"conflict resolution ({action.value}): {request.resolution}",
                    enforce_permissions=True,
                )
            elif action == ResolutionAction.SUPERSEDE_B_WITH_A:
                if mem_a.scope != mem_b.scope or mem_a.scope_id != mem_b.scope_id:
                    require_permission(
                        connection, agent.id, PermissionOperation.WRITE, mem_a.scope, mem_a.scope_id
                    )
                winning_memory_id = mem_a.id
                supersede_memory_in_tx(
                    connection,
                    old_memory_id=mem_b.id,
                    replacement_memory=mem_a,
                    actor_agent_id=agent.id,
                    changed_at=now_str,
                    reason=f"conflict resolution ({action.value}): {request.resolution}",
                    enforce_permissions=True,
                )

            connection.execute(
                "UPDATE conflict_candidates "
                "SET status = ?, resolution = ?, resolution_action = ?, "
                "winning_memory_id = ?, resolved_by_agent_id = ?, resolved_at = ?, updated_at = ? "
                "WHERE id = ?",
                (
                    new_status.value,
                    request.resolution,
                    action.value,
                    str(winning_memory_id) if winning_memory_id is not None else None,
                    str(agent.id),
                    now_str,
                    now_str,
                    str(candidate_id),
                ),
            )
            insert_audit_event(
                connection,
                audit_event_type,
                agent.id,
                {
                    "candidate_id": str(candidate_id),
                    "candidate_type": candidate.candidate_type.value,
                    "match_kind": candidate.match_kind.value,
                    "action": action.value,
                    "memory_a_id": str(candidate.memory_a_id),
                    "memory_b_id": str(candidate.memory_b_id),
                    "winning_memory_id": str(winning_memory_id) if winning_memory_id else None,
                },
                now_str,
                memory_id=str(winning_memory_id) if winning_memory_id else None,
            )
            updated = connection.execute(
                "SELECT * FROM conflict_candidates WHERE id = ?", (str(candidate_id),)
            ).fetchone()
        return _candidate_from_row(updated)


def _evaluate_pair(
    mem_a: Memory,
    hash_a: str,
    norm_a: str,
    tokens_a: frozenset[str],
    mem_b: Memory,
    hash_b: str,
    norm_b: str,
    tokens_b: frozenset[str],
    *,
    similarity_threshold: float,
) -> list[tuple[CandidateType, MatchKind, str, float, dict[str, Any]]]:
    findings: list[tuple[CandidateType, MatchKind, str, float, dict[str, Any]]] = []

    if hash_a == hash_b:
        findings.append(
            (
                CandidateType.DUPLICATE,
                MatchKind.EXACT_DUPLICATE,
                "Candidate duplicate: normalized content SHA-256 hashes match exactly.",
                1.0,
                {"heuristic": True, "hash_match": True},
            )
        )
    else:
        if norm_a and norm_b:
            jaccard = _jaccard_similarity(tokens_a, tokens_b)
            seq_ratio = difflib.SequenceMatcher(None, norm_a, norm_b).ratio()
            similarity = round(min(1.0, 0.5 * jaccard + 0.5 * seq_ratio), 4)
            if similarity >= similarity_threshold:
                findings.append(
                    (
                        CandidateType.DUPLICATE,
                        MatchKind.NEAR_DUPLICATE,
                        (
                            f"Candidate near-duplicate: deterministic similarity {similarity:.4f} "
                            f">= threshold {similarity_threshold:.2f}."
                        ),
                        similarity,
                        {
                            "heuristic": True,
                            "jaccard": round(jaccard, 4),
                            "sequence_ratio": round(seq_ratio, 4),
                            "threshold": similarity_threshold,
                        },
                    )
                )

    if (
        mem_a.subject
        and mem_a.predicate
        and mem_a.object
        and mem_b.subject
        and mem_b.predicate
        and mem_b.object
    ):
        subj_a = _normalize_for_similarity(mem_a.subject)
        subj_b = _normalize_for_similarity(mem_b.subject)
        pred_a = _normalize_for_similarity(mem_a.predicate)
        pred_b = _normalize_for_similarity(mem_b.predicate)
        obj_a = _normalize_object_value(mem_a.object)
        obj_b = _normalize_object_value(mem_b.object)
        if (
            subj_a
            and pred_a
            and subj_a == subj_b
            and pred_a == pred_b
            and obj_a != obj_b
            and _validity_windows_overlap(mem_a, mem_b)
        ):
            obj_similarity = round(difflib.SequenceMatcher(None, obj_a, obj_b).ratio(), 4)
            findings.append(
                (
                    CandidateType.CONFLICT,
                    MatchKind.SUBJECT_ATTRIBUTE_CONFLICT,
                    (
                        "Candidate conflict: matching normalized subject and predicate with "
                        "different object values and overlapping validity windows "
                        "(heuristic only, not a proven contradiction)."
                    ),
                    obj_similarity,
                    {
                        "heuristic": True,
                        "subject": subj_a,
                        "predicate": pred_a,
                        "object_a": mem_a.object,
                        "object_b": mem_b.object,
                        "overlapping_validity": True,
                    },
                )
            )

    return findings


def _upsert_candidate_in_tx(
    connection: sqlite3.Connection,
    *,
    memory_a_id: uuid.UUID,
    memory_b_id: uuid.UUID,
    candidate_type: CandidateType,
    match_kind: MatchKind,
    reason: str,
    similarity: float,
    details: dict[str, Any],
    now_str: str,
) -> tuple[ConflictCandidate, bool]:
    a_id, b_id = (
        (str(memory_a_id), str(memory_b_id))
        if str(memory_a_id) < str(memory_b_id)
        else (str(memory_b_id), str(memory_a_id))
    )
    existing = connection.execute(
        "SELECT * FROM conflict_candidates "
        "WHERE memory_a_id = ? AND memory_b_id = ? AND candidate_type = ? AND match_kind = ?",
        (a_id, b_id, candidate_type.value, match_kind.value),
    ).fetchone()
    if existing is not None:
        return _candidate_from_row(existing), False

    candidate_id = str(uuid.uuid4())
    connection.execute(
        "INSERT INTO conflict_candidates "
        "(id, memory_a_id, memory_b_id, candidate_type, match_kind, reason, similarity, "
        "details, status, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)",
        (
            candidate_id,
            a_id,
            b_id,
            candidate_type.value,
            match_kind.value,
            reason,
            similarity,
            json_dumps(details),
            now_str,
            now_str,
        ),
    )
    row = connection.execute(
        "SELECT * FROM conflict_candidates WHERE id = ?", (candidate_id,)
    ).fetchone()
    return _candidate_from_row(row), True


def _normalize_for_similarity(text: str) -> str:
    nfkc = unicodedata.normalize("NFKC", text).casefold()
    stripped = _PUNCT_RE.sub(" ", nfkc)
    return " ".join(stripped.split())


def _normalize_object_value(text: str) -> str:
    return normalize_text(text).rstrip(".,;:!?")


def _jaccard_similarity(tokens_a: frozenset[str], tokens_b: frozenset[str]) -> float:
    if not tokens_a or not tokens_b:
        return 0.0
    return len(tokens_a & tokens_b) / len(tokens_a | tokens_b)


def _validity_windows_overlap(mem_a: Memory, mem_b: Memory) -> bool:
    if (
        mem_a.valid_until is not None
        and mem_b.valid_from is not None
        and mem_a.valid_until <= mem_b.valid_from
    ):
        return False
    return not (
        mem_b.valid_until is not None
        and mem_a.valid_from is not None
        and mem_b.valid_until <= mem_a.valid_from
    )


def _candidate_from_row(row: sqlite3.Row) -> ConflictCandidate:
    values = dict(row)
    values["details"] = json.loads(values["details"])
    values["is_heuristic"] = True
    return ConflictCandidate.model_validate(values)


def _now_str() -> str:
    formatted = format_timestamp(utc_now())
    assert formatted is not None
    return formatted
