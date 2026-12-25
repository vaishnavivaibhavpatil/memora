from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator

from memora.models.memory import Scope, utc_timestamp


class CandidateType(StrEnum):
    DUPLICATE = "duplicate"
    CONFLICT = "conflict"


class MatchKind(StrEnum):
    EXACT_DUPLICATE = "exact_duplicate"
    NEAR_DUPLICATE = "near_duplicate"
    SUBJECT_ATTRIBUTE_CONFLICT = "subject_attribute_conflict"


class ConflictStatus(StrEnum):
    OPEN = "open"
    RESOLVED = "resolved"
    DISMISSED = "dismissed"


class ResolutionAction(StrEnum):
    KEEP_BOTH = "keep_both"
    KEEP_A = "keep_a"
    KEEP_B = "keep_b"
    SUPERSEDE_A_WITH_B = "supersede_a_with_b"
    SUPERSEDE_B_WITH_A = "supersede_b_with_a"
    ARCHIVE_A = "archive_a"
    ARCHIVE_B = "archive_b"
    DISMISS = "dismiss"


class ConflictDetectionOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    similarity_threshold: float = Field(default=0.75, ge=0.0, le=1.0)
    scope: Scope | None = None
    scope_id: str | None = Field(default=None, min_length=1, max_length=256)
    project_id: str | None = Field(default=None, min_length=1, max_length=256)
    cross_scope: bool = False

    @field_validator("scope_id", "project_id")
    @classmethod
    def strip_optional_filter(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("filter value must not be blank")
        return stripped


class ConflictCandidate(BaseModel):
    id: UUID
    memory_a_id: UUID
    memory_b_id: UUID
    candidate_type: CandidateType
    match_kind: MatchKind
    reason: str
    similarity: float = Field(ge=0.0, le=1.0)
    details: dict[str, JsonValue] = Field(default_factory=dict)
    status: ConflictStatus
    resolution: str | None = None
    resolution_action: ResolutionAction | None = None
    winning_memory_id: UUID | None = None
    resolved_by_agent_id: UUID | None = None
    resolved_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    is_heuristic: bool = True

    @field_validator("resolved_at", "created_at", "updated_at")
    @classmethod
    def normalize_timestamps(cls, value: datetime | None) -> datetime | None:
        return utc_timestamp(value) if value is not None else None


class ConflictResolutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: ResolutionAction
    resolution: str = Field(min_length=1, max_length=2048)

    @field_validator("resolution")
    @classmethod
    def strip_resolution(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("resolution explanation must not be blank")
        return stripped


class ConflictScanResult(BaseModel):
    detected_count: int
    created_count: int
    candidates: list[ConflictCandidate]
