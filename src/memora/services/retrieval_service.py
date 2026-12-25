"""Transport-independent retrieval service combining keyword, graph, and optional vector search.

Security invariant: every retrieval path enforces agent identity verification and SQLite
scope/permission filtering BEFORE candidates are ranked, enriched, or returned.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import datetime
from typing import Any

from memora.config import Settings
from memora.database.connection import Database
from memora.models.entity import EntityFilter
from memora.models.memory import Memory, MemoryFilter, MemoryStatus, utc_now
from memora.models.relationship import GraphNodeRef, GraphTraversalOptions, NodeType
from memora.repositories.agents import AgentRepository
from memora.repositories.entities import EntityRepository
from memora.repositories.memories import MemoryRepository
from memora.repositories.relationships import RelationshipRepository
from memora.search.base import (
    EmbeddingProvider,
    GraphHit,
    KeywordIndexHealth,
    RankingConfig,
    RetrievalMode,
    RetrievalQuery,
    RetrievalResponse,
    SemanticHit,
    VectorBackend,
    VectorBackendStatus,
)
from memora.search.keyword import (
    FTS5KeywordRetriever,
    extract_query_terms,
    fetch_sources_for_memories,
)
from memora.search.ranking import CandidateSignals, rank_candidates
from memora.search.vector import create_vector_backend


def _matches_memory_filters(
    memory: Memory,
    filters: MemoryFilter,
    reference_time: datetime,
) -> bool:
    """Re-verify memory filters on graph-expanded candidates."""
    if memory.status != filters.status:
        return False
    if filters.scope is not None and memory.scope != filters.scope:
        return False
    if filters.scope_id is not None and memory.scope_id != filters.scope_id:
        return False
    if filters.project_id is not None and memory.project_id != filters.project_id:
        return False
    if filters.memory_type is not None and memory.memory_type != filters.memory_type:
        return False
    if filters.valid_at is not None:
        if memory.valid_from is not None and memory.valid_from > filters.valid_at:
            return False
        if memory.valid_until is not None and memory.valid_until <= filters.valid_at:
            return False
    if not filters.include_expired:
        exp_ref = filters.valid_at if filters.valid_at is not None else reference_time
        if memory.expires_at is not None and memory.expires_at <= exp_ref:
            return False
    if filters.created_after is not None and memory.created_at < filters.created_after:
        return False
    if filters.created_before is not None and memory.created_at > filters.created_before:
        return False
    if filters.updated_after is not None and memory.updated_at < filters.updated_after:
        return False
    return not (filters.updated_before is not None and memory.updated_at > filters.updated_before)


class GraphRetrieverAdapter:
    """Permission-filtered graph expansion retriever backed by Entity & Relationship repos."""

    def __init__(self, database: Database) -> None:
        self.entities = EntityRepository(database)
        self.relationships = RelationshipRepository(database)

    def search(
        self,
        query: str | None,
        seed_memory_ids: list[uuid.UUID],
        filters: MemoryFilter,
        agent_id: uuid.UUID,
        *,
        max_depth: int = 1,
        reference_time: datetime | None = None,
    ) -> list[GraphHit]:
        ref_time = reference_time or utc_now()
        include_inactive = filters.status != MemoryStatus.ACTIVE
        traversal_opts = GraphTraversalOptions(
            max_depth=max_depth,
            scope=filters.scope,
            scope_id=filters.scope_id,
            project_id=filters.project_id,
            include_inactive_memories=include_inactive,
            max_nodes=100,
        )

        hits_by_id: dict[uuid.UUID, GraphHit] = {}

        def _record_hit(
            memory: Memory,
            distance: int,
            *,
            entity_id: uuid.UUID | None = None,
            entity_name: str | None = None,
            seed_memory_id: uuid.UUID | None = None,
        ) -> None:
            if not _matches_memory_filters(memory, filters, ref_time):
                return
            existing = hits_by_id.get(memory.id)
            if existing is None:
                hits_by_id[memory.id] = GraphHit(
                    memory=memory,
                    distance=distance,
                    matched_entity_ids=[entity_id] if entity_id is not None else [],
                    matched_entity_names=[entity_name] if entity_name is not None else [],
                    seed_memory_ids=[seed_memory_id] if seed_memory_id is not None else [],
                )
                return
            if distance < existing.distance:
                existing.distance = distance
            if entity_id is not None and entity_id not in existing.matched_entity_ids:
                existing.matched_entity_ids.append(entity_id)
            if entity_name is not None and entity_name not in existing.matched_entity_names:
                existing.matched_entity_names.append(entity_name)
            if seed_memory_id is not None and seed_memory_id not in existing.seed_memory_ids:
                existing.seed_memory_ids.append(seed_memory_id)

        # 1. Discover accessible entities matching query text or individual query terms.
        if query:
            seen_entities: dict[uuid.UUID, str] = {}
            entity_queries: list[str] = [query]
            for term in extract_query_terms(query):
                if len(term) >= 2 and term not in entity_queries:
                    entity_queries.append(term)
                if len(entity_queries) >= 10:
                    break
            for eq in entity_queries:
                items, _total = self.entities.list_entities(
                    EntityFilter(
                        scope=filters.scope,
                        scope_id=filters.scope_id,
                        project_id=filters.project_id,
                        query=eq,
                        limit=10,
                    ),
                    agent_id,
                )
                for entity in items:
                    seen_entities.setdefault(entity.id, entity.name)

            for entity_id, entity_name in seen_entities.items():
                traversal = self.relationships.traverse(
                    GraphNodeRef(node_type=NodeType.ENTITY, node_id=entity_id),
                    agent_id,
                    traversal_opts,
                )
                for node in traversal.nodes:
                    if node.memory is not None and node.depth >= 1:
                        _record_hit(
                            node.memory,
                            node.depth,
                            entity_id=entity_id,
                            entity_name=entity_name,
                        )

        # 2. Expand outward from top seed memories (e.g. keyword hits in hybrid mode).
        for seed_id in seed_memory_ids[:10]:
            traversal = self.relationships.traverse(
                GraphNodeRef(node_type=NodeType.MEMORY, node_id=seed_id),
                agent_id,
                traversal_opts,
            )
            for node in traversal.nodes:
                if node.memory is not None and node.depth >= 1 and node.memory.id != seed_id:
                    _record_hit(node.memory, node.depth, seed_memory_id=seed_id)

        return list(hits_by_id.values())


class RetrievalService:
    """Credential-authenticated, deterministic retrieval across keyword, graph, and vector modes."""

    def __init__(
        self,
        database: Database,
        settings: Settings | None = None,
        *,
        vector_backend: VectorBackend | None = None,
        embedding_provider: EmbeddingProvider | None = None,
        ranking_config: RankingConfig | None = None,
    ) -> None:
        self.database = database
        self.settings = settings or Settings()
        self.agents = AgentRepository(database)
        self.memories = MemoryRepository(database)
        self.keyword = FTS5KeywordRetriever(database)
        self.graph = GraphRetrieverAdapter(database)
        self.vector: VectorBackend = (
            vector_backend
            if vector_backend is not None
            else create_vector_backend(
                database,
                self.settings,
                embedding_provider=embedding_provider,
            )
        )
        self.ranking_config = ranking_config or RankingConfig()

    def keyword_health(self) -> KeywordIndexHealth:
        return self.keyword.health_check()

    def vector_status(self) -> VectorBackendStatus:
        return self.vector.status()

    def capabilities(self) -> dict[str, Any]:
        kw_health = self.keyword.health_check()
        vec_status = self.vector.status()
        modes = ["keyword", "graph", "hybrid"]
        if vec_status.available:
            modes.append("semantic")
        return {
            "fts5_available": kw_health.available,
            "fts5_indexed_count": kw_health.indexed_count,
            "active_memory_count": kw_health.active_memory_count,
            "fts5_in_sync": kw_health.in_sync,
            "fts5_error": kw_health.error,
            "vector_backend": vec_status.backend,
            "vector_enabled": vec_status.enabled,
            "vector_available": vec_status.available,
            "vector_provider": vec_status.provider,
            "vector_model": vec_status.model,
            "vector_index_version": vec_status.index_version,
            "vector_indexed_count": vec_status.indexed_count,
            "vector_reason": vec_status.reason,
            "retrieval_modes": modes,
        }

    def rebuild_vector_index(self) -> int:
        """Rebuild the configured vector index from SQLite active memories."""
        return self.vector.rebuild_from_sqlite()

    def retrieve(
        self,
        credential: str,
        request: RetrievalQuery,
    ) -> RetrievalResponse:
        """Run permission-filtered retrieval and deterministic ranking with explanations."""
        agent = self.agents.resolve_identity(credential)
        ref_time = request.reference_time or utc_now()
        # Fetch a slightly wider candidate pool before final re-ranking so boosted memories
        # aren't prematurely cut off by raw BM25 order.
        candidate_limit = min(500, max(request.limit * 3, request.limit))
        filters = request.to_memory_filter(limit=candidate_limit)

        vec_status = self.vector.status()
        capabilities_used: list[str] = []
        warnings: list[dict[str, Any]] = []
        vector_search_used = False
        candidates: dict[uuid.UUID, CandidateSignals] = {}

        def _get_or_create(memory: Memory) -> CandidateSignals:
            existing = candidates.get(memory.id)
            if existing is not None:
                return existing
            created = CandidateSignals(memory=memory)
            candidates[memory.id] = created
            return created

        # Browse mode (no query text): list permitted memories matching filters deterministically.
        if request.query is None:
            items, _total = self.memories.list_memories(filters, agent.id)
            for memory in items:
                sig = _get_or_create(memory)
                sig.retrieval_methods.add("browse")
            capabilities_used.append("browse")
            self._enrich_sources_and_feedback(candidates)
            ranked = rank_candidates(
                list(candidates.values()),
                config=self.ranking_config,
                reference_time=ref_time,
                requested_scope=request.scope,
                requested_scope_id=request.scope_id,
                requested_project_id=request.project_id,
                include_text=False,
                include_graph=False,
                include_semantic=False,
            )
            return RetrievalResponse(
                query=None,
                mode=request.mode,
                capabilities_used=capabilities_used,
                vector_search_used=False,
                vector_status=vec_status,
                warnings=warnings,
                total_candidates=len(ranked),
                results=ranked[: request.limit],
            )

        query_text = request.query
        seed_memory_ids: list[uuid.UUID] = []

        # 1. Keyword retrieval (FTS5 for active memories; SQLite fallback for archived/superseded).
        if request.mode in {RetrievalMode.KEYWORD, RetrievalMode.HYBRID}:
            kw_hits = self.keyword.search(query_text, filters, agent.id)
            capabilities_used.append("keyword")
            for hit in kw_hits:
                sig = _get_or_create(hit.memory)
                sig.text_relevance = hit.normalized_score
                sig.raw_fts_score = hit.raw_score
                sig.matched_terms = hit.matched_terms
                sig.search_source = hit.search_source
                sig.sources = hit.sources
                sig.retrieval_methods.add("keyword")
                seed_memory_ids.append(hit.memory.id)

        # 2. Graph retrieval / expansion.
        run_graph = request.mode == RetrievalMode.GRAPH or (
            request.mode == RetrievalMode.HYBRID and request.expand_graph
        )
        if run_graph:
            graph_seeds = seed_memory_ids if request.mode == RetrievalMode.HYBRID else []
            graph_hits = self.graph.search(
                query_text,
                graph_seeds,
                filters,
                agent.id,
                max_depth=request.max_depth,
                reference_time=ref_time,
            )
            if graph_hits or request.mode == RetrievalMode.GRAPH:
                capabilities_used.append("graph")
            for ghit in graph_hits:
                sig = _get_or_create(ghit.memory)
                if sig.graph_distance is None or ghit.distance < sig.graph_distance:
                    sig.graph_distance = ghit.distance
                for eid in ghit.matched_entity_ids:
                    if eid not in sig.matched_entity_ids:
                        sig.matched_entity_ids.append(eid)
                for ename in ghit.matched_entity_names:
                    if ename not in sig.matched_entity_names:
                        sig.matched_entity_names.append(ename)
                sig.retrieval_methods.add("graph")

        # 3. Optional semantic/vector retrieval (honestly reports unavailability).
        run_semantic = request.mode == RetrievalMode.SEMANTIC or (
            request.mode == RetrievalMode.HYBRID and request.use_semantic
        )
        if run_semantic:
            if vec_status.available:
                sem_hits: list[SemanticHit] = self.vector.search(query_text, filters, agent.id)
                vector_search_used = True
                capabilities_used.append("semantic")
                for shit in sem_hits:
                    sig = _get_or_create(shit.memory)
                    sig.semantic_relevance = shit.normalized_score
                    sig.raw_semantic_similarity = shit.similarity
                    sig.retrieval_methods.add("semantic")
            elif request.mode == RetrievalMode.SEMANTIC or vec_status.enabled:
                warnings.append(
                    {
                        "type": "vector_unavailable",
                        "backend": vec_status.backend,
                        "message": vec_status.reason or "Semantic/vector retrieval is unavailable.",
                    }
                )

        # 4. Batch-enrich provenance sources and recorded retrieval feedback.
        self._enrich_sources_and_feedback(candidates)

        # 5. Deterministic ranking with full score breakdown.
        ranked = rank_candidates(
            list(candidates.values()),
            config=self.ranking_config,
            reference_time=ref_time,
            requested_scope=request.scope,
            requested_scope_id=request.scope_id,
            requested_project_id=request.project_id,
            include_text=request.mode in {RetrievalMode.KEYWORD, RetrievalMode.HYBRID},
            include_graph=run_graph,
            include_semantic=vector_search_used,
        )

        return RetrievalResponse(
            query=query_text,
            mode=request.mode,
            capabilities_used=capabilities_used,
            vector_search_used=vector_search_used,
            vector_status=vec_status,
            warnings=warnings,
            total_candidates=len(ranked),
            results=ranked[: request.limit],
        )

    def _enrich_sources_and_feedback(self, candidates: dict[uuid.UUID, CandidateSignals]) -> None:
        if not candidates:
            return
        ids = list(candidates.keys())
        connection = self.database.connect()
        try:
            missing_source_ids = [mid for mid, sig in candidates.items() if not sig.sources]
            if missing_source_ids:
                sources_map = fetch_sources_for_memories(connection, missing_source_ids)
                for mid, sources in sources_map.items():
                    candidates[mid].sources = sources

            placeholders = ", ".join("?" for _ in ids)
            rows = connection.execute(
                f"SELECT memory_id, useful, COUNT(*) AS cnt FROM feedback "
                f"WHERE memory_id IN ({placeholders}) GROUP BY memory_id, useful",
                [str(mid) for mid in ids],
            ).fetchall()
            counts: dict[uuid.UUID, list[int]] = defaultdict(lambda: [0, 0])
            for row in rows:
                mid = uuid.UUID(str(row["memory_id"]))
                if int(row["useful"]) == 1:
                    counts[mid][0] += int(row["cnt"])
                else:
                    counts[mid][1] += int(row["cnt"])
            for mid, (useful_cnt, not_useful_cnt) in counts.items():
                candidates[mid].useful_count = useful_cnt
                candidates[mid].not_useful_count = not_useful_cnt
        finally:
            connection.close()
