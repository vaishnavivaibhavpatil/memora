from pathlib import Path

import pytest

from memora.database.connection import Database
from memora.database.migrations import migrate_database
from memora.models.memory import PermissionOperation, Scope
from memora.repositories.agents import AgentCredential, AgentRepository
from memora.services.memory_service import MemoryService


@pytest.fixture
def tmp_database(tmp_path: Path) -> Database:
    return Database(tmp_path / "test.db")


@pytest.fixture
def authorized_memora(
    tmp_database: Database,
) -> tuple[MemoryService, AgentRepository, AgentCredential]:
    migrate_database(tmp_database)
    agents = AgentRepository(tmp_database)
    credential = agents.register("test-agent", "Isolated test identity")
    for scope in Scope:
        for operation in PermissionOperation:
            agents.set_permission(credential.agent.id, scope, operation)
    return MemoryService(tmp_database), agents, credential
