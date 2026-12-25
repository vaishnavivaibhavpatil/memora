import pytest

from memora.config import Settings
from memora.database.connection import Database
from memora.database.migrations import migrate_database
from memora.models.memory import MemoryCreate, MemoryFilter, PermissionOperation, Scope
from memora.repositories.agents import AgentRepository
from memora.search.base import VectorBackendUnavailable
from memora.search.vector import (
    DisabledVectorBackend,
    SQLiteVectorBackend,
    UnavailableVectorBackend,
    cosine_similarity,
    create_vector_backend,
    pack_vector,
    unpack_vector,
)
from memora.services.memory_service import MemoryService


class DeterministicTestEmbeddingProvider:
    """Simple local test embedding provider mapping domain keywords to 3 orthogonal axes."""

    provider_name = "test-local"
    model_name = "toy-axis-v1"
    dimensions = 3

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            lowered = text.casefold()
            vec = [
                1.0 if any(w in lowered for w in ("sqlite", "database", "storage")) else 0.0,
                1.0 if any(w in lowered for w in ("python", "uv", "packaging")) else 0.0,
                1.0 if any(w in lowered for w in ("security", "token", "auth")) else 0.0,
            ]
            if vec == [0.0, 0.0, 0.0]:
                vec = [0.1, 0.1, 0.1]
            vectors.append(vec)
        return vectors


def test_pack_unpack_and_cosine_similarity() -> None:
    original = [0.25, -0.5, 1.0]
    blob = pack_vector(original)
    restored = unpack_vector(blob, 3)
    assert restored == pytest.approx(original)
    assert cosine_similarity([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert cosine_similarity([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)
    assert cosine_similarity([0.0, 0.0], [1.0, 0.0]) == 0.0


def test_disabled_and_unavailable_vector_backends_are_honest(tmp_database: Database) -> None:
    migrate_database(tmp_database)
    agents = AgentRepository(tmp_database)
    owner = agents.register("owner")

    disabled = create_vector_backend(tmp_database, Settings(vector_backend="disabled"))
    assert isinstance(disabled, DisabledVectorBackend)
    status = disabled.status()
    assert status.enabled is False
    assert status.available is False
    assert "disabled" in (status.reason or "").lower()
    with pytest.raises(VectorBackendUnavailable, match="disabled"):
        disabled.search("sqlite", MemoryFilter(), owner.agent.id)
    with pytest.raises(VectorBackendUnavailable, match="disabled"):
        disabled.rebuild_from_sqlite()

    no_provider = create_vector_backend(tmp_database, Settings(vector_backend="sqlite"))
    assert isinstance(no_provider, UnavailableVectorBackend)
    assert no_provider.status().enabled is True
    assert no_provider.status().available is False
    assert "provider" in (no_provider.status().reason or "").lower()

    unknown = create_vector_backend(tmp_database, Settings(vector_backend="nonexistent-backend"))
    assert isinstance(unknown, UnavailableVectorBackend)
    assert unknown.status().enabled is True
    assert unknown.status().available is False
    assert "not supported" in (unknown.status().reason or "").lower()


def test_sqlite_vector_backend_rebuilds_tracks_metadata_and_enforces_scopes(
    tmp_database: Database,
) -> None:
    migrate_database(tmp_database)
    agents = AgentRepository(tmp_database)
    owner = agents.register("owner")
    peer = agents.register("peer")
    for scope in Scope:
        for op in PermissionOperation:
            agents.set_permission(owner.agent.id, scope, op)
    agents.set_permission(peer.agent.id, Scope.PROJECT, PermissionOperation.READ, scope_id="alpha")

    memories = MemoryService(tmp_database)
    alpha_db = memories.create_memory(
        owner.token,
        MemoryCreate(
            content="Embedded SQLite database storage engine.",
            memory_type="fact",
            scope=Scope.PROJECT,
            scope_id="alpha",
        ),
    )
    private_db = memories.create_memory(
        owner.token,
        MemoryCreate(
            content="Private personal SQLite encryption key note.",
            memory_type="fact",
            scope=Scope.PERSONAL,
            scope_id="owner",
        ),
    )
    alpha_pkg = memories.create_memory(
        owner.token,
        MemoryCreate(
            content="Python packaging uses uv.",
            memory_type="fact",
            scope=Scope.PROJECT,
            scope_id="alpha",
        ),
    )

    provider = DeterministicTestEmbeddingProvider()
    backend = SQLiteVectorBackend(tmp_database, provider, index_version="v2")
    rebuilt = backend.rebuild_from_sqlite()
    assert rebuilt == 3

    status = backend.status()
    assert status.enabled is True
    assert status.available is True
    assert status.provider == "test-local"
    assert status.model == "toy-axis-v1"
    assert status.index_version == "v2"
    assert status.dimensions == 3
    assert status.indexed_count == 3
    assert status.rebuilt_at is not None

    meta = backend.metadata()
    assert meta is not None
    assert meta.model == "toy-axis-v1"
    assert meta.index_version == "v2"

    # Owner sees both SQLite hits ranked above Python hit.
    owner_hits = backend.search("database storage", MemoryFilter(limit=10), owner.agent.id)
    assert {h.memory.id for h in owner_hits[:2]} == {alpha_db.id, private_db.id}
    assert owner_hits[0].similarity == pytest.approx(1.0)
    assert owner_hits[2].memory.id == alpha_pkg.id
    assert owner_hits[2].similarity == pytest.approx(0.0)

    # Peer MUST NOT see private_db even though similarity == 1.0!
    peer_hits = backend.search("database storage", MemoryFilter(limit=10), peer.agent.id)
    assert [h.memory.id for h in peer_hits] == [alpha_db.id, alpha_pkg.id]
    assert private_db.id not in {h.memory.id for h in peer_hits}

    # Forgetting a memory cascades removal from memory_embeddings immediately.
    memories.forget_memory(owner.token, private_db.id)
    assert backend.status().indexed_count == 2
    after_forget = backend.search("database storage", MemoryFilter(limit=10), owner.agent.id)
    assert private_db.id not in {h.memory.id for h in after_forget}
