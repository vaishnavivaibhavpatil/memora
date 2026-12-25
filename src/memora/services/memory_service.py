import uuid

from memora.database.connection import Database
from memora.models.memory import (
    Feedback,
    FeedbackCreate,
    Memory,
    MemoryCreate,
    MemoryFilter,
    MemoryPage,
    MemorySearchResult,
    MemorySource,
    MemoryUpdate,
    MemoryVersion,
)
from memora.repositories.agents import AgentRepository
from memora.repositories.memories import MemoryRepository


class MemoryService:
    """Validate identities and inputs, then delegate authorized operations to SQLite."""

    def __init__(self, database: Database) -> None:
        self.agents = AgentRepository(database)
        self.memories = MemoryRepository(database)

    def create_memory(self, credential: str, data: MemoryCreate) -> Memory:
        agent = self.agents.resolve_identity(credential)
        memory, _created = self.memories.create(data, agent.id)
        return memory

    def get_memory(self, credential: str, memory_id: uuid.UUID) -> Memory:
        agent = self.agents.resolve_identity(credential)
        return self.memories.get(memory_id, agent.id)

    def update_memory(
        self,
        credential: str,
        memory_id: uuid.UUID,
        update: MemoryUpdate,
    ) -> Memory:
        agent = self.agents.resolve_identity(credential)
        current = self.memories.get(memory_id, agent.id)
        changes = update.model_dump(exclude_unset=True, exclude={"change_reason"})
        nullable_fields = {
            "project_id",
            "valid_from",
            "valid_until",
            "expires_at",
            "subject",
            "predicate",
            "object",
        }
        for field, value in changes.items():
            if value is None and field not in nullable_fields:
                raise ValueError(f"{field} cannot be null")
        next_values = current.model_dump(mode="python")
        next_values.update(changes)
        Memory.model_validate(next_values)
        reason = update.change_reason.strip() if update.change_reason else None
        return self.memories.update(
            memory_id,
            changes,
            agent.id,
            change_reason=reason,
        )

    def forget_memory(self, credential: str, memory_id: uuid.UUID) -> None:
        agent = self.agents.resolve_identity(credential)
        self.memories.forget(memory_id, agent.id)

    def list_memories(self, credential: str, filters: MemoryFilter) -> MemoryPage:
        agent = self.agents.resolve_identity(credential)
        items, total = self.memories.list_memories(filters, agent.id)
        return MemoryPage(items=items, total=total, offset=filters.offset, limit=filters.limit)

    def search_memories(
        self,
        credential: str,
        query: str,
        filters: MemoryFilter | None = None,
    ) -> list[MemorySearchResult]:
        agent = self.agents.resolve_identity(credential)
        selected_filters = filters or MemoryFilter()
        return [
            MemorySearchResult(memory=memory, rank=rank)
            for memory, rank in self.memories.search(query, selected_filters, agent.id)
        ]

    def get_versions(self, credential: str, memory_id: uuid.UUID) -> list[MemoryVersion]:
        agent = self.agents.resolve_identity(credential)
        return self.memories.versions(memory_id, agent.id)

    def get_sources(self, credential: str, memory_id: uuid.UUID) -> list[MemorySource]:
        agent = self.agents.resolve_identity(credential)
        return self.memories.sources(memory_id, agent.id)

    def record_feedback(self, credential: str, data: FeedbackCreate) -> Feedback:
        agent = self.agents.resolve_identity(credential)
        return self.memories.record_feedback(data, agent.id)

    def list_feedback(self, credential: str, memory_id: uuid.UUID) -> list[Feedback]:
        agent = self.agents.resolve_identity(credential)
        return self.memories.list_feedback(memory_id, agent.id)

    def rebuild_search_index(self) -> int:
        return self.memories.rebuild_search_index()
