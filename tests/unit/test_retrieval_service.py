from datetime import UTC, datetime, timedelta

from memora.config import Settings
from memora.database.connection import Database
from memora.database.migrations import migrate_database
from memora.models.entity import EntityCreate
from memora.models.memory import (
    FeedbackCreate,
    MemoryCreate,
    MemoryStatus,
    PermissionOperation,
    Scope,
)
from memora.models.relationship import NodeType, RelationshipCreate
from memora.repositories.agents import AgentRepository
from memora.search.base import RetrievalMode, RetrievalQuery
from memora.search.vector import SQLiteVectorBackend
from memora.services.graph_service import GraphService
from memora.services.lifecycle_service import LifecycleService
from memora.services.memory_service import MemoryService
from memora.services.retrieval_service import RetrievalService


class KeywordAxisProvider:
    provider_name = "local-test"
    model_name = "axis-v1"
    dimensions = 2

    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for text in texts:
            low = text.casefold()
            # "persistence" and "datastore" map to same semantic axis despite different keywords!
            axis_0 = 1.0 if any(w in low for w in ("persistence", "datastore", "sqlite")) else 0.0
            axis_1 = 1.0 if any(w in low for w in ("frontend", "react", "dashboard")) else 0.0
            out.append([axis_0, axis_1])
        return out


def _setup(tmp_database: Database):
    migrate_database(tmp_database)
    agents = AgentRepository(tmp_database)
    owner = agents.register("owner")
    peer = agents.register("peer-alpha")
    for scope in Scope:
        for op in PermissionOperation:
            agents.set_permission(owner.agent.id, scope, op)
    agents.set_permission(peer.agent.id, Scope.PROJECT, PermissionOperation.READ, scope_id="alpha")
    return (
        owner,
        peer,
        MemoryService(tmp_database),
        GraphService(tmp_database),
        LifecycleService(tmp_database),
    )


def test_retrieval_modes_explanations_feedback_and_disabled_vector(
    tmp_database: Database,
) -> None:
    owner, peer, memories, graph, lifecycle = _setup(tmp_database)
    retrieval = RetrievalService(tmp_database, Settings(vector_backend="disabled"))

    now = datetime.now(UTC)
    mem_primary = memories.create_memory(
        owner.token,
        MemoryCreate(
            content="Memora stores primary persistence in SQLite with FTS5.",
            memory_type="decision",
            scope=Scope.PROJECT,
            scope_id="alpha",
            project_id="alpha",
            source_name="design-spec",
            confidence=0.95,
        ),
    )
    mem_secondary = memories.create_memory(
        owner.token,
        MemoryCreate(
            content="Memora persistence backup runs cleanly with SQLite.",
            memory_type="fact",
            scope=Scope.PROJECT,
            scope_id="alpha",
            project_id="alpha",
            confidence=0.5,
        ),
    )
    mem_graph_only = memories.create_memory(
        owner.token,
        MemoryCreate(
            content="WAL mode improves concurrent local reads.",
            memory_type="fact",
            scope=Scope.PROJECT,
            scope_id="alpha",
            project_id="alpha",
        ),
    )
    mem_archived = memories.create_memory(
        owner.token,
        MemoryCreate(
            content="Old archived SQLite note.",
            memory_type="fact",
            scope=Scope.PROJECT,
            scope_id="alpha",
            project_id="alpha",
        ),
    )
    lifecycle.archive_memory(owner.token, mem_archived.id, reason="obsolete")

    mem_private = memories.create_memory(
        owner.token,
        MemoryCreate(
            content="Owner private SQLite credential note.",
            memory_type="fact",
            scope=Scope.PERSONAL,
            scope_id="owner",
        ),
    )

    sqlite_ent = graph.create_entity(
        owner.token,
        EntityCreate(
            name="SQLite",
            entity_type="tool",
            scope=Scope.PROJECT,
            scope_id="alpha",
            project_id="alpha",
        ),
    )
    graph.link_nodes(
        owner.token,
        RelationshipCreate(
            source_type=NodeType.ENTITY,
            source_id=sqlite_ent.id,
            target_type=NodeType.MEMORY,
            target_id=mem_primary.id,
            relationship_type="evidenced_by",
        ),
    )
    graph.link_nodes(
        owner.token,
        RelationshipCreate(
            source_type=NodeType.MEMORY,
            source_id=mem_primary.id,
            target_type=NodeType.MEMORY,
            target_id=mem_graph_only.id,
            relationship_type="related_to",
        ),
    )

    # Record positive feedback on mem_primary and negative on mem_secondary
    memories.record_feedback(owner.token, FeedbackCreate(memory_id=mem_primary.id, useful=True))
    memories.record_feedback(owner.token, FeedbackCreate(memory_id=mem_secondary.id, useful=False))

    # 1. Keyword mode returns matched terms, provenance, feedback, and score breakdown.
    kw = retrieval.retrieve(
        owner.token,
        RetrievalQuery(
            query="SQLite persistence",
            mode=RetrievalMode.KEYWORD,
            scope=Scope.PROJECT,
            scope_id="alpha",
            project_id="alpha",
            reference_time=now,
        ),
    )
    assert kw.vector_search_used is False
    assert kw.capabilities_used == ["keyword"]
    assert [r.memory.id for r in kw.results] == [mem_primary.id, mem_secondary.id]
    assert set(kw.results[0].matched_terms) == {"sqlite", "persistence"}
    assert kw.results[0].sources[0].source_name == "design-spec"
    assert kw.results[0].feedback_summary.useful_count == 1
    assert kw.results[0].score_breakdown.feedback_adjustment > 0
    assert kw.results[1].feedback_summary.not_useful_count == 1
    assert kw.results[1].score_breakdown.feedback_adjustment < 0

    # 2. Archived memories are excluded by default, retrievable when status=ARCHIVED.
    arch = retrieval.retrieve(
        owner.token,
        RetrievalQuery(
            query="SQLite",
            mode=RetrievalMode.KEYWORD,
            status=MemoryStatus.ARCHIVED,
            scope=Scope.PROJECT,
            scope_id="alpha",
        ),
    )
    assert [r.memory.id for r in arch.results] == [mem_archived.id]
    assert arch.results[0].search_source == "sqlite_status_filter"

    # 3. Graph mode traverses entities and multi-hop links with exact hop distance.
    gr = retrieval.retrieve(
        owner.token,
        RetrievalQuery(
            query="SQLite",
            mode=RetrievalMode.GRAPH,
            max_depth=2,
            scope=Scope.PROJECT,
            scope_id="alpha",
        ),
    )
    assert gr.capabilities_used == ["graph"]
    by_id = {r.memory.id: r for r in gr.results}
    assert mem_primary.id in by_id and by_id[mem_primary.id].graph_distance == 1
    assert mem_graph_only.id in by_id and by_id[mem_graph_only.id].graph_distance == 2
    assert by_id[mem_primary.id].score > by_id[mem_graph_only.id].score

    # 4. Hybrid mode fuses keyword + graph signals and reports semantic disabled honestly.
    hy = retrieval.retrieve(
        owner.token,
        RetrievalQuery(
            query="SQLite",
            mode=RetrievalMode.HYBRID,
            max_depth=2,
            scope=Scope.PROJECT,
            scope_id="alpha",
        ),
    )
    assert hy.vector_search_used is False
    assert set(hy.capabilities_used) == {"keyword", "graph"}
    hy_by_id = {r.memory.id: r for r in hy.results}
    assert hy_by_id[mem_primary.id].method == "hybrid"
    assert set(hy_by_id[mem_primary.id].retrieval_methods) == {"graph", "keyword"}
    assert mem_graph_only.id in hy_by_id

    # 5. Semantic mode reports honest unavailability when vector is disabled.
    sem = retrieval.retrieve(
        owner.token,
        RetrievalQuery(query="datastore", mode=RetrievalMode.SEMANTIC),
    )
    assert sem.vector_search_used is False
    assert sem.results == []
    assert sem.warnings and sem.warnings[0]["type"] == "vector_unavailable"

    # 6. Peer scope isolation holds across keyword, graph, and hybrid.
    for mode in (RetrievalMode.KEYWORD, RetrievalMode.GRAPH, RetrievalMode.HYBRID):
        res = retrieval.retrieve(
            peer.token,
            RetrievalQuery(query="SQLite", mode=mode, max_depth=3),
        )
        assert mem_private.id not in {r.memory.id for r in res.results}


def test_retrieval_hybrid_with_local_vector_provider_and_temporal_filters(
    tmp_database: Database,
) -> None:
    owner, peer, memories, _graph, _lifecycle = _setup(tmp_database)
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)

    mem_synonym = memories.create_memory(
        owner.token,
        MemoryCreate(
            content="Primary datastore runs embedded locally.",
            memory_type="fact",
            scope=Scope.PROJECT,
            scope_id="alpha",
            valid_from=now - timedelta(days=5),
            valid_until=now + timedelta(days=5),
        ),
    )
    mem_expired = memories.create_memory(
        owner.token,
        MemoryCreate(
            content="Expired persistence note.",
            memory_type="fact",
            scope=Scope.PROJECT,
            scope_id="alpha",
            expires_at=now - timedelta(hours=1),
        ),
    )
    memories.create_memory(
        owner.token,
        MemoryCreate(
            content="Private datastore secret.",
            memory_type="fact",
            scope=Scope.PERSONAL,
            scope_id="owner",
        ),
    )

    backend = SQLiteVectorBackend(tmp_database, KeywordAxisProvider(), index_version="1")
    backend.rebuild_from_sqlite()
    retrieval = RetrievalService(tmp_database, vector_backend=backend)

    # Semantic query "persistence" finds "datastore" even without lexical overlap.
    sem_owner = retrieval.retrieve(
        owner.token,
        RetrievalQuery(
            query="persistence",
            mode=RetrievalMode.SEMANTIC,
            valid_at=now,
            include_expired=False,
            reference_time=now,
        ),
    )
    assert sem_owner.vector_search_used is True
    assert "semantic" in sem_owner.capabilities_used
    assert mem_synonym.id in {r.memory.id for r in sem_owner.results}
    assert mem_expired.id not in {r.memory.id for r in sem_owner.results}

    # Peer sees only alpha synonym, never private datastore secret.
    sem_peer = retrieval.retrieve(
        peer.token,
        RetrievalQuery(
            query="persistence",
            mode=RetrievalMode.HYBRID,
            valid_at=now,
            include_expired=False,
            reference_time=now,
        ),
    )
    assert sem_peer.vector_search_used is True
    assert [r.memory.id for r in sem_peer.results] == [mem_synonym.id]
