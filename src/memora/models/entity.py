from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator

from memora.models.memory import Scope, utc_timestamp


class EntityCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=256)
    entity_type: str = Field(min_length=1, max_length=64)
    scope: Scope
    scope_id: str = Field(min_length=1, max_length=256)
    project_id: str | None = Field(default=None, max_length=256)
    metadata: dict[str, JsonValue] = Field(default_factory=dict)

    @field_validator("name", "entity_type", "scope_id")
    @classmethod
    def strip_nonempty(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("value must not be blank")
        return stripped

    @field_validator("project_id")
    @classmethod
    def strip_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("project_id must not be blank when provided")
        return stripped


class EntityUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=256)
    entity_type: str | None = Field(default=None, min_length=1, max_length=64)
    scope: Scope | None = None
    scope_id: str | None = Field(default=None, min_length=1, max_length=256)
    project_id: str | None = Field(default=None, max_length=256)
    metadata: dict[str, JsonValue] | None = None

    @field_validator("name", "entity_type", "scope_id")
    @classmethod
    def strip_nonempty(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("value must not be blank")
        return stripped

    @field_validator("project_id")
    @classmethod
    def strip_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("project_id must not be blank when provided")
        return stripped

    @model_validator(mode="after")
    def validate_nonempty_update(self) -> "EntityUpdate":
        if not self.model_fields_set:
            raise ValueError("at least one entity field must be provided")
        nullable_fields = {"project_id"}
        for field in self.model_fields_set - nullable_fields:
            if getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class EntityFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: Scope | None = None
    scope_id: str | None = Field(default=None, min_length=1, max_length=256)
    project_id: str | None = Field(default=None, min_length=1, max_length=256)
    entity_type: str | None = Field(default=None, min_length=1, max_length=64)
    query: str | None = Field(default=None, min_length=1, max_length=256)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=500)

    @field_validator("scope_id", "project_id", "entity_type", "query")
    @classmethod
    def strip_optional_filter(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("filter value must not be blank")
        return stripped


class Entity(BaseModel):
    id: UUID
    name: str
    entity_type: str
    canonical_name: str
    scope: Scope
    scope_id: str
    project_id: str | None
    metadata: dict[str, JsonValue]
    created_by_agent_id: UUID | None
    created_at: datetime
    updated_at: datetime

    @field_validator("created_at", "updated_at")
    @classmethod
    def normalize_timestamps(cls, value: datetime) -> datetime:
        return utc_timestamp(value)


class EntityPage(BaseModel):
    items: list[Entity]
    total: int
    offset: int
    limit: int
