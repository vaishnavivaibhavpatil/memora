import uuid
from datetime import UTC, datetime, timedelta

from memora.models.memory import Memory, MemoryStatus, Scope, SourceType
from memora.search.base import RankingConfig
from memora.search.keyword import normalize_bm25_score
from memora.search.ranking import (
    CandidateSignals,
    compute_feedback_score,
    compute_graph_relevance,
    compute_recency_score,
    compute_scope_project_relevance,
    rank_candidates,
)

REF_TIME = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)


def _mem(
    *,
    content: str = "Test memory",
    memory_id: uuid.UUID | None = None,
    confidence: float = 1.0,
    updated_at: datetime = REF_TIME,
    status: MemoryStatus = MemoryStatus.ACTIVE,
    scope: Scope = Scope.PROJECT,
    scope_id: str = "alpha",
    project_id: str | None = "alpha",
    valid_from: datetime | None = None,
    valid_until: datetime | None = None,
    expires_at: datetime | None = None,
) -> Memory:
    return Memory(
        id=memory_id or uuid.uuid4(),
        content=content,
        memory_type="fact",
        scope=scope,
        scope_id=scope_id,
        project_id=project_id,
        source_agent_id=None,
        source_type=SourceType.AGENT,
        confidence=confidence,
        status=status,
        sensitivity="normal",
        valid_from=valid_from,
        valid_until=valid_until,
        expires_at=expires_at,
        created_at=updated_at,
        updated_at=updated_at,
        metadata={},
        subject=None,
        predicate=None,
        object=None,
        idempotency_key=None,
    )


def test_normalize_bm25_is_monotonic_for_sqlite_negative_scores() -> None:
    strong = normalize_bm25_score(-8.0)
    medium = normalize_bm25_score(-2.0)
    weak = normalize_bm25_score(-0.2)
    zero = normalize_bm25_score(0.0)
    assert 0.0 == zero < weak < medium < strong < 1.0


def test_recency_half_life_decay() -> None:
    assert compute_recency_score(REF_TIME, REF_TIME, 30.0) == 1.0
    assert compute_recency_score(REF_TIME - timedelta(days=30), REF_TIME, 30.0) == 0.5
    assert compute_recency_score(REF_TIME - timedelta(days=60), REF_TIME, 30.0) == 0.25
    # Future updated_at clamps to 1.0 rather than exceeding 1.0.
    assert compute_recency_score(REF_TIME + timedelta(days=5), REF_TIME, 30.0) == 1.0


def test_graph_relevance_and_feedback_formulas() -> None:
    assert compute_graph_relevance(None) == 0.0
    assert compute_graph_relevance(1) == 1.0
    assert compute_graph_relevance(2) == 0.5
    assert compute_graph_relevance(4) == 0.25

    assert compute_feedback_score(0, 0, smoothing=2.0) == 0.0
    pos = compute_feedback_score(2, 0, smoothing=2.0)
    neg = compute_feedback_score(0, 2, smoothing=2.0)
    assert pos == 0.5
    assert neg == -0.5


def test_ranking_orders_by_text_recency_confidence_feedback_and_graph() -> None:
    # 1. Text relevance dominates equal candidates.
    high_text = CandidateSignals(
        memory=_mem(content="high text"),
        text_relevance=0.95,
        raw_fts_score=-19.0,
        retrieval_methods={"keyword"},
    )
    low_text = CandidateSignals(
        memory=_mem(content="low text"),
        text_relevance=0.2,
        raw_fts_score=-0.25,
        retrieval_methods={"keyword"},
    )
    ranked = rank_candidates([low_text, high_text], reference_time=REF_TIME)
    assert ranked[0].memory.id == high_text.memory.id
    assert ranked[0].score_breakdown.text_relevance == 0.95
    assert ranked[0].score_breakdown.raw_fts_score == -19.0
    assert "semantic" not in ranked[0].score_breakdown.weights_used

    # 2. Recency breaks ties on identical relevance & confidence.
    fresh = CandidateSignals(
        memory=_mem(content="fresh", updated_at=REF_TIME - timedelta(days=1)),
        text_relevance=0.5,
        retrieval_methods={"keyword"},
    )
    stale = CandidateSignals(
        memory=_mem(content="stale", updated_at=REF_TIME - timedelta(days=120)),
        text_relevance=0.5,
        retrieval_methods={"keyword"},
    )
    ranked = rank_candidates([stale, fresh], reference_time=REF_TIME)
    assert ranked[0].memory.id == fresh.memory.id
    assert ranked[0].score_breakdown.recency > ranked[1].score_breakdown.recency

    # 3. Confidence breaks ties on identical relevance & recency.
    sure = CandidateSignals(
        memory=_mem(content="sure", confidence=0.95),
        text_relevance=0.5,
        retrieval_methods={"keyword"},
    )
    unsure = CandidateSignals(
        memory=_mem(content="unsure", confidence=0.2),
        text_relevance=0.5,
        retrieval_methods={"keyword"},
    )
    ranked = rank_candidates([unsure, sure], reference_time=REF_TIME)
    assert ranked[0].memory.id == sure.memory.id

    # 4. Positive feedback boosts, negative feedback demotes.
    liked = CandidateSignals(
        memory=_mem(content="liked"),
        text_relevance=0.5,
        useful_count=4,
        retrieval_methods={"keyword"},
    )
    disliked = CandidateSignals(
        memory=_mem(content="disliked"),
        text_relevance=0.5,
        not_useful_count=4,
        retrieval_methods={"keyword"},
    )
    ranked = rank_candidates([disliked, liked], reference_time=REF_TIME)
    assert ranked[0].memory.id == liked.memory.id
    assert ranked[0].score_breakdown.feedback_adjustment > 0
    assert ranked[1].score_breakdown.feedback_adjustment < 0

    # 5. Graph distance ranks closer hop higher.
    hop1 = CandidateSignals(
        memory=_mem(content="hop1"),
        graph_distance=1,
        retrieval_methods={"graph"},
    )
    hop3 = CandidateSignals(
        memory=_mem(content="hop3"),
        graph_distance=3,
        retrieval_methods={"graph"},
    )
    ranked = rank_candidates(
        [hop3, hop1],
        reference_time=REF_TIME,
        include_text=False,
        include_graph=True,
    )
    assert ranked[0].memory.id == hop1.memory.id
    assert ranked[0].score_breakdown.graph_relevance == 1.0
    assert ranked[1].score_breakdown.graph_relevance < 0.4


def test_temporal_validity_and_scope_project_relevance_and_tiebreak() -> None:
    valid = CandidateSignals(
        memory=_mem(content="valid", scope=Scope.PROJECT, scope_id="alpha", project_id="alpha"),
        text_relevance=0.6,
        retrieval_methods={"keyword"},
    )
    expired = CandidateSignals(
        memory=_mem(
            content="expired",
            scope=Scope.PROJECT,
            scope_id="alpha",
            project_id="alpha",
            expires_at=REF_TIME - timedelta(hours=1),
        ),
        text_relevance=0.6,
        retrieval_methods={"keyword"},
    )
    archived = CandidateSignals(
        memory=_mem(
            content="archived",
            status=MemoryStatus.ARCHIVED,
            scope=Scope.PROJECT,
            scope_id="alpha",
            project_id="alpha",
        ),
        text_relevance=0.6,
        retrieval_methods={"keyword"},
    )
    ranked = rank_candidates(
        [archived, expired, valid],
        config=RankingConfig(),
        reference_time=REF_TIME,
        requested_scope=Scope.PROJECT,
        requested_scope_id="alpha",
        requested_project_id="alpha",
    )
    assert [r.memory.content for r in ranked] == ["valid", "expired", "archived"]
    assert ranked[0].score_breakdown.scope_project_relevance == 1.0
    assert ranked[0].score_breakdown.temporal_validity == 1.0
    assert ranked[1].score_breakdown.temporal_validity == 0.35
    assert ranked[2].score_breakdown.temporal_validity == 0.25

    assert (
        compute_scope_project_relevance(
            valid.memory,
            requested_scope=None,
            requested_scope_id=None,
            requested_project_id=None,
        )
        == 0.5
    )

    # Deterministic UUID tie-breaker when all scores and timestamps match.
    id_a = uuid.UUID("00000000-0000-0000-0000-000000000001")
    id_b = uuid.UUID("00000000-0000-0000-0000-000000000002")
    tied = rank_candidates(
        [
            CandidateSignals(memory=_mem(memory_id=id_b), text_relevance=0.5),
            CandidateSignals(memory=_mem(memory_id=id_a), text_relevance=0.5),
        ],
        reference_time=REF_TIME,
    )
    assert [r.memory.id for r in tied] == [id_a, id_b]
