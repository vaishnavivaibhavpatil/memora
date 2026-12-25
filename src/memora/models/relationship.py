from datetime import datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator

from memora.models.entity import Entity
from memora.models.memory import Memory, Scope, utc_timestamp


class NodeType(StrEnum):
    ENTITY = "entity"
    MEMORY = "memory"


class GraphNodeRef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    node_type: NodeType
    node_id: UUID


class RelationshipCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_type: NodeType
    source_id: UUID
    target_type: NodeType
    target_id: UUID
    relationship_type: str = Field(min_length=1, max_length=64)
    directed: bool = True
    metadata: dict[str, JsonValue] = Field(default_factory=dict)

    @field_validator("relationship_type")
    @classmethod
    def strip_relationship_type(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("relationship_type must not be blank")
        return stripped

    @model_validator(mode="after")
    def disallow_self_loop(self) -> "RelationshipCreate":
        if self.source_type == self.target_type and self.source_id == self.target_id:
            raise ValueError("self-referential relationships are not allowed")
        return self


class Relationship(BaseModel):
    id: UUID
    source_type: NodeType
    source_id: UUID
    target_type: NodeType
    target_id: UUID
    relationship_type: str
    directed: bool = True
    metadata: dict[str, JsonValue]
    created_by_agent_id: UUID | None
    created_at: datetime
    updated_at: datetime

    @field_validator("created_at", "updated_at")
    @classmethod
    def normalize_timestamps(cls, value: datetime) -> datetime:
        return utc_timestamp(value)


class GraphTraversalOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_depth: int = Field(default=2, ge=1, le=5)
    relationship_types: list[str] | None = None
    entity_types: list[str] | None = None
    scope: Scope | None = None
    scope_id: str | None = Field(default=None, min_length=1, max_length=256)
    project_id: str | None = Field(default=None, min_length=1, max_length=256)
    include_inactive_memories: bool = False
    max_nodes: int = Field(default=100, ge=1, le=500)
    direction: Literal["outgoing", "incoming", "both"] = "both"

    @field_validator("relationship_types", "entity_types")
    @classmethod
    def normalize_types(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned = [item.strip() for item in value if item.strip()]
        return cleaned or None

    @field_validator("scope_id", "project_id")
    @classmethod
    def strip_optional_filter(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("filter value must not be blank")
        return stripped


class GraphNode(BaseModel):
    node_type: NodeType
    node_id: UUID
    label: str
    depth: int
    entity: Entity | None = None
    memory: Memory | None = None


class GraphEdge(BaseModel):
    relationship: Relationship


class GraphTraversalResult(BaseModel):
    root: GraphNodeRef
    max_depth: int
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    truncated: bool = False
