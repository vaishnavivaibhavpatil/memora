"""Deterministic, explainable ranking combining lexical, graph, semantic, and trust signals.

Important security invariant: ranking functions never decide access control. Callers MUST
filter all candidates through SQLite scope/permission checks before passing them here.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from memora.models.memory import Memory, MemorySource, MemoryStatus, Scope, utc_now, utc_timestamp
from memora.search.base import (
    FeedbackSummary,
    RankingConfig,
    RetrievalResult,
    ScoreBreakdown,
)
from memora.services.lifecycle_service import is_memory_valid_at


@dataclass
class CandidateSignals:
    """Collected retrieval signals for one already-authorized memory."""

    memory: Memory
    text_relevance: float = 0.0
    raw_fts_score: float | None = None
    matched_terms: list[str] = field(default_factory=list)
    search_source: str | None = None
    graph_distance: int | None = None
    matched_entity_ids: list[uuid.UUID] = field(default_factory=list)
    matched_entity_names: list[str] = field(default_factory=list)
    semantic_relevance: float = 0.0
    raw_semantic_similarity: float | None = None
    retrieval_methods: set[str] = field(default_factory=set)
    sources: list[MemorySource] = field(default_factory=list)
    useful_count: int = 0
    not_useful_count: int = 0


def compute_recency_score(
    updated_at: datetime,
    reference_time: datetime,
    half_life_days: float,
) -> float:
    """Compute exponential half-life recency decay in (0.0, 1.0].

    Formula: ``0.5 ** (age_days / half_life_days)`` where ``age_days >= 0``.
    A memory updated at or after ``reference_time`` receives ``1.0``; after one
    ``half_life_days`` it receives ``0.5``; after two half-lives ``0.25``.
    """
    ref = utc_timestamp(reference_time)
    ts = utc_timestamp(updated_at)
    age_days = max(0.0, (ref - ts).total_seconds() / 86400.0)
    return round(float(0.5 ** (age_days / half_life_days)), 6)


def compute_graph_relevance(graph_distance: int | None) -> float:
    """Convert minimum hop distance into a monotonic score in [0.0, 1.0].

    1 hop (directly linked) -> 1.0, 2 hops -> 0.5, 3 hops -> 0.3333, None -> 0.0.
    """
    if graph_distance is None or graph_distance < 1:
        return 0.0
    return round(1.0 / float(graph_distance), 6)


def compute_feedback_score(
    useful_count: int,
    not_useful_count: int,
    smoothing: float,
) -> float:
    """Compute bounded Laplace-smoothed feedback sentiment in [-1.0, 1.0].

    Formula: ``(useful - not_useful) / (useful + not_useful + smoothing)``.
    With no feedback, returns ``0.0``.
    """
    total = useful_count + not_useful_count
    if total == 0:
        return 0.0
    return round((useful_count - not_useful_count) / (total + smoothing), 6)


def compute_temporal_validity_factor(
    memory: Memory,
    reference_time: datetime,
    config: RankingConfig,
) -> float:
    """Return a multiplier penalizing expired, invalid, or non-active memories."""
    if memory.status != MemoryStatus.ACTIVE:
        return config.inactive_status_multiplier
    if is_memory_valid_at(memory, reference_time):
        return 1.0
    return config.invalid_temporal_multiplier


def compute_scope_project_relevance(
    memory: Memory,
    *,
    requested_scope: Scope | None,
    requested_scope_id: str | None,
    requested_project_id: str | None,
) -> float:
    """Score alignment with requested scope and project filters in [0.5, 1.0]."""
    if requested_scope is None and requested_scope_id is None and requested_project_id is None:
        return 0.5
    score = 0.5
    if requested_scope is not None and memory.scope == requested_scope:
        score += 0.2
    if requested_scope_id is not None and memory.scope_id == requested_scope_id:
        score += 0.15
    if requested_project_id is not None and memory.project_id == requested_project_id:
        score += 0.15
    return round(min(1.0, score), 6)


def effective_weights(
    config: RankingConfig,
    *,
    include_text: bool,
    include_graph: bool,
    include_semantic: bool,
) -> dict[str, float]:
    """Normalize active positive signal weights so disabled backends do not distort scores."""
    raw: dict[str, float] = {
        "recency": config.recency_weight,
        "confidence": config.confidence_weight,
        "scope_project": config.scope_project_weight,
    }
    if include_text:
        raw["text"] = config.text_weight
    if include_graph:
        raw["graph"] = config.graph_weight
    if include_semantic:
        raw["semantic"] = config.semantic_weight

    total = sum(raw.values())
    if total <= 0.0:
        return {key: 0.0 for key in raw}
    return {key: round(val / total, 6) for key, val in raw.items()}


def rank_candidates(
    candidates: list[CandidateSignals],
    *,
    config: RankingConfig | None = None,
    reference_time: datetime | None = None,
    requested_scope: Scope | None = None,
    requested_scope_id: str | None = None,
    requested_project_id: str | None = None,
    include_text: bool = True,
    include_graph: bool = False,
    include_semantic: bool = False,
) -> list[RetrievalResult]:
    """Deterministically rank authorized candidate memories and attach score explanations."""
    cfg = config or RankingConfig()
    ref_time = utc_timestamp(reference_time) if reference_time is not None else utc_now()
    weights = effective_weights(
        cfg,
        include_text=include_text,
        include_graph=include_graph,
        include_semantic=include_semantic,
    )

    results: list[RetrievalResult] = []
    for cand in candidates:
        mem = cand.memory
        text_rel = max(0.0, min(1.0, cand.text_relevance)) if include_text else 0.0
        graph_rel = compute_graph_relevance(cand.graph_distance) if include_graph else 0.0
        semantic_rel = max(0.0, min(1.0, cand.semantic_relevance)) if include_semantic else 0.0
        recency = compute_recency_score(mem.updated_at, ref_time, cfg.recency_half_life_days)
        confidence = max(0.0, min(1.0, mem.confidence))
        temporal = compute_temporal_validity_factor(mem, ref_time, cfg)
        feedback = compute_feedback_score(
            cand.useful_count, cand.not_useful_count, cfg.feedback_smoothing
        )
        scope_rel = compute_scope_project_relevance(
            mem,
            requested_scope=requested_scope,
            requested_scope_id=requested_scope_id,
            requested_project_id=requested_project_id,
        )

        base = (
            weights.get("text", 0.0) * text_rel
            + weights.get("graph", 0.0) * graph_rel
            + weights.get("semantic", 0.0) * semantic_rel
            + weights.get("recency", 0.0) * recency
            + weights.get("confidence", 0.0) * confidence
            + weights.get("scope_project", 0.0) * scope_rel
        )
        feedback_adj = cfg.feedback_weight * feedback
        total_score = round(max(0.0, (base + feedback_adj) * temporal), 6)

        ordered_methods = sorted(cand.retrieval_methods)
        if len(ordered_methods) > 1:
            method_label = "hybrid"
        elif ordered_methods:
            method_label = ordered_methods[0]
        else:
            method_label = "browse"

        breakdown = ScoreBreakdown(
            text_relevance=round(text_rel, 6),
            graph_relevance=round(graph_rel, 6),
            semantic_relevance=round(semantic_rel, 6),
            recency=recency,
            confidence=round(confidence, 6),
            temporal_validity=round(temporal, 6),
            feedback=feedback,
            scope_project_relevance=scope_rel,
            weighted_base_score=round(base, 6),
            feedback_adjustment=round(feedback_adj, 6),
            raw_fts_score=cand.raw_fts_score,
            raw_semantic_similarity=cand.raw_semantic_similarity,
            graph_distance=cand.graph_distance,
            weights_used=weights,
            total_score=total_score,
        )
        results.append(
            RetrievalResult(
                memory=mem,
                score=total_score,
                method=method_label,
                retrieval_methods=ordered_methods,
                matched_terms=cand.matched_terms,
                search_source=cand.search_source,
                graph_distance=cand.graph_distance,
                matched_entity_ids=cand.matched_entity_ids,
                matched_entity_names=cand.matched_entity_names,
                sources=cand.sources,
                feedback_summary=FeedbackSummary(
                    useful_count=cand.useful_count,
                    not_useful_count=cand.not_useful_count,
                    net_score=feedback,
                ),
                score_breakdown=breakdown,
            )
        )

    results.sort(
        key=lambda r: (
            -r.score,
            -r.memory.updated_at.timestamp(),
            str(r.memory.id),
        )
    )
    return results
