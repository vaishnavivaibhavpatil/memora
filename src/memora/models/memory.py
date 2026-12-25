from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator


class Scope(StrEnum):
    PERSONAL = "personal"
    PROJECT = "project"
    SESSION = "session"


class MemoryStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"
    SUPERSEDED = "superseded"
    DELETED = "deleted"


class SourceType(StrEnum):
    USER = "user"
    AGENT = "agent"
    IMPORT = "import"
    SYSTEM = "system"


class PermissionOperation(StrEnum):
    READ = "read"
    WRITE = "write"
    UPDATE = "update"
    DELETE = "delete"
    EXPORT = "export"


def utc_now() -> datetime:
    return datetime.now(UTC)


def utc_timestamp(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamps must include a timezone")
    return value.astimezone(UTC)


class MemoryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=100_000)
    memory_type: str = Field(min_length=1, max_length=64)
    scope: Scope
    scope_id: str = Field(min_length=1, max_length=256)
    project_id: str | None = Field(default=None, max_length=256)
    source_type: SourceType = SourceType.AGENT
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    sensitivity: str = Field(default="normal", min_length=1, max_length=64)
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    expires_at: datetime | None = None
    metadata: dict[str, JsonValue] = Field(default_factory=dict)
    subject: str | None = Field(default=None, max_length=512)
    predicate: str | None = Field(default=None, max_length=256)
    object: str | None = Field(default=None, max_length=2048)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=256)
    source_name: str | None = Field(default=None, max_length=512)
    source_reference: str | None = Field(default=None, max_length=2048)
    source_metadata: dict[str, JsonValue] = Field(default_factory=dict)

    @field_validator("content")
    @classmethod
    def content_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("content must not be blank")
        return value

    @field_validator("memory_type", "scope_id", "sensitivity")
    @classmethod
    def strip_nonempty_strings(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("value must not be blank")
        return stripped

    @field_validator("valid_from", "valid_until", "expires_at")
    @classmethod
    def normalize_timestamps(cls, value: datetime | None) -> datetime | None:
        return utc_timestamp(value) if value is not None else None

    @model_validator(mode="after")
    def validate_temporal_range(self) -> "MemoryCreate":
        if self.valid_from and self.valid_until and self.valid_until <= self.valid_from:
            raise ValueError("valid_until must be later than valid_from")
        return self


class MemoryUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str | None = Field(default=None, min_length=1, max_length=100_000)
    memory_type: str | None = Field(default=None, min_length=1, max_length=64)
    scope: Scope | None = None
    scope_id: str | None = Field(default=None, min_length=1, max_length=256)
    project_id: str | None = Field(default=None, max_length=256)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    sensitivity: str | None = Field(default=None, min_length=1, max_length=64)
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    expires_at: datetime | None = None
    metadata: dict[str, JsonValue] | None = None
    subject: str | None = Field(default=None, max_length=512)
    predicate: str | None = Field(default=None, max_length=256)
    object: str | None = Field(default=None, max_length=2048)
    change_reason: str | None = Field(default=None, max_length=1024)

    @field_validator("content")
    @classmethod
    def content_must_not_be_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("content must not be blank")
        return value

    @field_validator("memory_type", "scope_id", "sensitivity")
    @classmethod
    def strip_nonempty_strings(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("value must not be blank")
        return stripped

    @field_validator("valid_from", "valid_until", "expires_at")
    @classmethod
    def normalize_timestamps(cls, value: datetime | None) -> datetime | None:
        return utc_timestamp(value) if value is not None else None

    @model_validator(mode="after")
    def validate_nonempty_update(self) -> "MemoryUpdate":
        changed_fields = self.model_fields_set - {"change_reason"}
        if not changed_fields:
            raise ValueError("at least one memory field must be provided")
        nullable_fields = {
            "project_id",
            "valid_from",
            "valid_until",
            "expires_at",
            "subject",
            "predicate",
            "object",
        }
        for field in changed_fields - nullable_fields:
            if getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class MemoryFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: Scope | None = None
    scope_id: str | None = Field(default=None, min_length=1, max_length=256)
    project_id: str | None = Field(default=None, min_length=1, max_length=256)
    memory_type: str | None = Field(default=None, min_length=1, max_length=64)
    status: MemoryStatus = MemoryStatus.ACTIVE
    valid_at: datetime | None = None
    include_expired: bool = True
    created_after: datetime | None = None
    created_before: datetime | None = None
    updated_after: datetime | None = None
    updated_before: datetime | None = None
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=500)

    @field_validator(
        "valid_at", "created_after", "created_before", "updated_after", "updated_before"
    )
    @classmethod
    def normalize_timestamps(cls, value: datetime | None) -> datetime | None:
        return utc_timestamp(value) if value is not None else None

    @model_validator(mode="after")
    def validate_date_ranges(self) -> "MemoryFilter":
        if self.created_after and self.created_before and self.created_before < self.created_after:
            raise ValueError("created_before must not precede created_after")
        if self.updated_after and self.updated_before and self.updated_before < self.updated_after:
            raise ValueError("updated_before must not precede updated_after")
        return self


class Memory(BaseModel):
    id: UUID
    content: str
    memory_type: str
    scope: Scope
    scope_id: str
    project_id: str | None
    source_agent_id: UUID | None
    source_type: SourceType
    confidence: float
    status: MemoryStatus
    sensitivity: str
    valid_from: datetime | None
    valid_until: datetime | None
    expires_at: datetime | None
    created_at: datetime
    updated_at: datetime
    metadata: dict[str, JsonValue]
    subject: str | None
    predicate: str | None
    object: str | None
    idempotency_key: str | None
    superseded_by_memory_id: UUID | None = None

    @field_validator("valid_from", "valid_until", "expires_at", "created_at", "updated_at")
    @classmethod
    def normalize_timestamps(cls, value: datetime | None) -> datetime | None:
        return utc_timestamp(value) if value is not None else None

    @model_validator(mode="after")
    def validate_temporal_range(self) -> "Memory":
        if self.valid_from and self.valid_until and self.valid_until <= self.valid_from:
            raise ValueError("valid_until must be later than valid_from")
        return self


class MemoryVersion(BaseModel):
    id: UUID
    memory_id: UUID
    version: int
    snapshot: Memory
    changed_by_agent_id: UUID | None
    changed_at: datetime
    changed_fields: list[str]
    change_reason: str | None

    @field_validator("changed_at")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        return utc_timestamp(value)


class MemoryPage(BaseModel):
    items: list[Memory]
    total: int
    offset: int
    limit: int


class MemorySearchResult(BaseModel):
    memory: Memory
    rank: float
    method: str = "keyword"


class MemorySource(BaseModel):
    id: UUID
    memory_id: UUID
    source_type: str
    source_name: str | None
    source_reference: str | None
    imported_at: datetime | None
    metadata: dict[str, JsonValue]
    created_at: datetime

    @field_validator("imported_at", "created_at")
    @classmethod
    def normalize_timestamps(cls, value: datetime | None) -> datetime | None:
        return utc_timestamp(value) if value is not None else None


class Agent(BaseModel):
    id: UUID
    name: str
    description: str | None
    identity_type: str
    is_active: bool
    created_at: datetime
    updated_at: datetime

    @field_validator("created_at", "updated_at")
    @classmethod
    def normalize_timestamps(cls, value: datetime) -> datetime:
        return utc_timestamp(value)


class AgentPermission(BaseModel):
    id: UUID
    agent_id: UUID
    scope: Scope
    scope_id: str | None
    operation: PermissionOperation
    granted: bool
    created_at: datetime

    @field_validator("created_at")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        return utc_timestamp(value)


class AuditEvent(BaseModel):
    id: UUID
    event_type: str
    actor_agent_id: UUID | None
    memory_id: UUID | None
    entity_id: UUID | None = None
    relationship_id: UUID | None = None
    details: dict[str, Any]
    created_at: datetime

    @field_validator("created_at")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        return utc_timestamp(value)


class FeedbackCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    memory_id: UUID
    useful: bool
    reason: str | None = Field(default=None, max_length=1024)

    @field_validator("reason")
    @classmethod
    def strip_optional_reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class Feedback(BaseModel):
    id: UUID
    memory_id: UUID
    agent_id: UUID | None
    useful: bool
    reason: str | None
    created_at: datetime

    @field_validator("created_at")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        return utc_timestamp(value)
