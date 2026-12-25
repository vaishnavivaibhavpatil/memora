"""Typed interfaces, protocols, and DTOs for Memora's modular retrieval stack."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from memora.models.memory import (
    Memory,
    MemoryFilter,
    MemorySource,
    MemoryStatus,
    Scope,
    utc_timestamp,
)


class RetrievalMode(StrEnum):
    KEYWORD = "keyword"
    GRAPH = "graph"
    SEMANTIC = "semantic"
    HYBRID = "hybrid"


class VectorBackendUnavailable(RuntimeError):
    """Raised when semantic/vector operations are invoked while unavailable."""


class VectorIndexMetadata(BaseModel):
    """Recorded metadata for a persistent local vector index."""

    backend: str
    provider: str | None = None
    model: str | None = None
    index_version: str = "1"
    dimensions: int | None = None
    indexed_count: int = 0
    rebuilt_at: datetime | None = None
    updated_at: datetime | None = None

    @field_validator("rebuilt_at", "updated_at")
    @classmethod
    def normalize_timestamps(cls, value: datetime | None) -> datetime | None:
        return utc_timestamp(value) if value is not None else None


class VectorBackendStatus(BaseModel):
    """Honest runtime availability report for the configured vector backend."""

    backend: str
    enabled: bool
    available: bool
    provider: str | None = None
    model: str | None = None
    index_version: str = "1"
    dimensions: int | None = None
    indexed_count: int = 0
    rebuilt_at: datetime | None = None
    reason: str | None = None

    @field_validator("rebuilt_at")
    @classmethod
    def normalize_timestamp(cls, value: datetime | None) -> datetime | None:
        return utc_timestamp(value) if value is not None else None


class KeywordIndexHealth(BaseModel):
    """Health and parity report for the derived SQLite FTS5 keyword index."""

    available: bool
    indexed_count: int = 0
    active_memory_count: int = 0
    in_sync: bool = False
    error: str | None = None


class FeedbackSummary(BaseModel):
    """Aggregated retrieval feedback recorded in SQLite for a memory."""

    useful_count: int = 0
    not_useful_count: int = 0
    net_score: float = 0.0


class KeywordHit(BaseModel):
    """Result from keyword (FTS5 or non-active status fallback) retrieval."""

    memory: Memory
    raw_score: float
    normalized_score: float
    matched_terms: list[str] = Field(default_factory=list)
    search_source: Literal["fts5", "sqlite_status_filter"] = "fts5"
    sources: list[MemorySource] = Field(default_factory=list)


class GraphHit(BaseModel):
    """Result discovered via explicit entity/memory relationship traversal."""

    memory: Memory
    distance: int = Field(ge=1)
    matched_entity_ids: list[uuid.UUID] = Field(default_factory=list)
    matched_entity_names: list[str] = Field(default_factory=list)
    seed_memory_ids: list[uuid.UUID] = Field(default_factory=list)


class SemanticHit(BaseModel):
    """Result returned by an optional vector similarity backend."""

    memory: Memory
    similarity: float = Field(ge=-1.0, le=1.0)
    normalized_score: float = Field(ge=0.0, le=1.0)
    model: str | None = None
    provider: str | None = None
    index_version: str | None = None


class ScoreBreakdown(BaseModel):
    """Explainable deterministic ranking components for one retrieved memory."""

    text_relevance: float = 0.0
    graph_relevance: float = 0.0
    semantic_relevance: float = 0.0
    recency: float = 0.0
    confidence: float = 0.0
    temporal_validity: float = 1.0
    feedback: float = 0.0
    scope_project_relevance: float = 0.5
    weighted_base_score: float = 0.0
    feedback_adjustment: float = 0.0
    raw_fts_score: float | None = None
    raw_semantic_similarity: float | None = None
    graph_distance: int | None = None
    weights_used: dict[str, float] = Field(default_factory=dict)
    total_score: float = 0.0


class RankingConfig(BaseModel):
    """Documented deterministic ranking weights and decay parameters."""

    model_config = ConfigDict(extra="forbid")

    text_weight: float = Field(default=0.38, ge=0.0)
    graph_weight: float = Field(default=0.17, ge=0.0)
    semantic_weight: float = Field(default=0.20, ge=0.0)
    recency_weight: float = Field(default=0.10, ge=0.0)
    confidence_weight: float = Field(default=0.08, ge=0.0)
    scope_project_weight: float = Field(default=0.07, ge=0.0)
    feedback_weight: float = Field(default=0.12, ge=0.0)
    recency_half_life_days: float = Field(default=30.0, gt=0.0)
    feedback_smoothing: float = Field(default=2.0, gt=0.0)
    invalid_temporal_multiplier: float = Field(default=0.35, gt=0.0, le=1.0)
    inactive_status_multiplier: float = Field(default=0.25, gt=0.0, le=1.0)


class RetrievalQuery(BaseModel):
    """Transport-independent retrieval query and filter specification."""

    model_config = ConfigDict(extra="forbid")

    query: str | None = Field(default=None, max_length=2048)
    mode: RetrievalMode = RetrievalMode.HYBRID
    scope: Scope | None = None
    scope_id: str | None = Field(default=None, min_length=1, max_length=256)
    project_id: str | None = Field(default=None, min_length=1, max_length=256)
    memory_type: str | None = Field(default=None, min_length=1, max_length=64)
    status: MemoryStatus = MemoryStatus.ACTIVE
    valid_at: datetime | None = None
    include_expired: bool = False
    created_after: datetime | None = None
    created_before: datetime | None = None
    updated_after: datetime | None = None
    updated_before: datetime | None = None
    limit: int = Field(default=20, ge=1, le=200)
    max_depth: int = Field(default=1, ge=1, le=3)
    expand_graph: bool = True
    use_semantic: bool = True
    reference_time: datetime | None = None

    @field_validator("query")
    @classmethod
    def strip_optional_query(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @field_validator(
        "valid_at",
        "created_after",
        "created_before",
        "updated_after",
        "updated_before",
        "reference_time",
    )
    @classmethod
    def normalize_timestamps(cls, value: datetime | None) -> datetime | None:
        return utc_timestamp(value) if value is not None else None

    @model_validator(mode="after")
    def validate_date_ranges(self) -> RetrievalQuery:
        if self.created_after and self.created_before and self.created_before < self.created_after:
            raise ValueError("created_before must not precede created_after")
        if self.updated_after and self.updated_before and self.updated_before < self.updated_after:
            raise ValueError("updated_before must not precede updated_after")
        return self

    def to_memory_filter(self, *, limit: int | None = None) -> MemoryFilter:
        return MemoryFilter(
            scope=self.scope,
            scope_id=self.scope_id,
            project_id=self.project_id,
            memory_type=self.memory_type,
            status=self.status,
            valid_at=self.valid_at,
            include_expired=self.include_expired,
            created_after=self.created_after,
            created_before=self.created_before,
            updated_after=self.updated_after,
            updated_before=self.updated_before,
            offset=0,
            limit=limit if limit is not None else self.limit,
        )


class RetrievalResult(BaseModel):
    """Ranked memory result with full explanation and provenance metadata."""

    memory: Memory
    score: float
    method: str
    retrieval_methods: list[str] = Field(default_factory=list)
    matched_terms: list[str] = Field(default_factory=list)
    search_source: str | None = None
    graph_distance: int | None = None
    matched_entity_ids: list[uuid.UUID] = Field(default_factory=list)
    matched_entity_names: list[str] = Field(default_factory=list)
    sources: list[MemorySource] = Field(default_factory=list)
    feedback_summary: FeedbackSummary = Field(default_factory=FeedbackSummary)
    score_breakdown: ScoreBreakdown


class RetrievalResponse(BaseModel):
    """Structured response from retrieval across keyword, graph, semantic, and hybrid modes."""

    query: str | None
    mode: RetrievalMode
    capabilities_used: list[str] = Field(default_factory=list)
    vector_search_used: bool = False
    vector_status: VectorBackendStatus
    warnings: list[dict[str, Any]] = Field(default_factory=list)
    total_candidates: int = 0
    results: list[RetrievalResult] = Field(default_factory=list)


@runtime_checkable
class KeywordRetriever(Protocol):
    """Protocol for keyword-based retrieval backends."""

    def search(
        self,
        query: str,
        filters: MemoryFilter,
        agent_id: uuid.UUID,
    ) -> list[KeywordHit]: ...

    def health_check(self) -> KeywordIndexHealth: ...


@runtime_checkable
class GraphRetriever(Protocol):
    """Protocol for explicit graph-based retrieval expansion."""

    def search(
        self,
        query: str | None,
        seed_memory_ids: list[uuid.UUID],
        filters: MemoryFilter,
        agent_id: uuid.UUID,
        *,
        max_depth: int = 1,
    ) -> list[GraphHit]: ...


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Replaceable embedding provider interface requiring no hosted service."""

    @property
    def provider_name(self) -> str: ...

    @property
    def model_name(self) -> str: ...

    @property
    def dimensions(self) -> int: ...

    def embed(self, texts: list[str]) -> list[list[float]]: ...


@runtime_checkable
class VectorBackend(Protocol):
    """Replaceable optional semantic/vector retrieval backend interface."""

    def status(self) -> VectorBackendStatus: ...

    def metadata(self) -> VectorIndexMetadata | None: ...

    def rebuild_from_sqlite(self) -> int: ...

    def upsert_memory(self, memory_id: uuid.UUID, content: str, content_hash: str) -> None: ...

    def delete_memory(self, memory_id: uuid.UUID) -> None: ...

    def search(
        self,
        query: str,
        filters: MemoryFilter,
        agent_id: uuid.UUID,
    ) -> list[SemanticHit]: ...


@runtime_checkable
class HybridRetriever(Protocol):
    """Protocol for transport-independent multi-signal retrieval services."""

    def retrieve(
        self,
        credential: str,
        request: RetrievalQuery,
    ) -> RetrievalResponse: ...
