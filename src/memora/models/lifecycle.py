from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, field_validator

from memora.models.memory import Memory, utc_timestamp
from memora.models.relationship import Relationship


class CleanupResult(BaseModel):
    expired_count: int
    expired_memory_ids: list[UUID]
    tombstoned_purged_count: int = 0
    reference_time: datetime
    reindexed_count: int | None = None

    @field_validator("reference_time")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        return utc_timestamp(value)


class SupersedeResult(BaseModel):
    superseded_memory: Memory
    replacement_memory: Memory
    relationship: Relationship | None = None
