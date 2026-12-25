"""SQLite FTS5 keyword retriever with provenance metadata and index health checks."""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from collections import defaultdict
from typing import Any

from memora.database.connection import Database
from memora.models.memory import Memory, MemoryFilter, MemorySource, MemoryStatus
from memora.repositories.memories import _filter_sql, _memory_from_row
from memora.repositories.permissions import permission_params, permission_predicate
from memora.search.base import KeywordHit, KeywordIndexHealth

_WORD_RE = re.compile(r"[^\W_]+", flags=re.UNICODE)


def extract_query_terms(query: str) -> list[str]:
    """Extract unique normalized search terms preserving original query order."""
    seen: set[str] = set()
    terms: list[str] = []
    for raw in _WORD_RE.findall(query):
        lowered = raw.casefold()
        if lowered not in seen:
            seen.add(lowered)
            terms.append(lowered)
    return terms


def build_fts_match_expression(terms: list[str]) -> str:
    """Build a safe, quoted FTS5 AND query expression from normalized terms."""
    if not terms:
        raise ValueError("Search query must contain at least one word")
    return " AND ".join(f'"{term.replace(chr(34), chr(34) * 2)}"' for term in terms)


def normalize_bm25_score(raw_bm25: float) -> float:
    """Convert SQLite FTS5 bm25() output into a monotonic relevance score in [0.0, 1.0].

    SQLite's bm25() returns negative numbers where more negative values indicate
    stronger lexical relevance. Using ``m / (1 + m)`` for ``m = max(0.0, -raw_bm25)``
    yields a strictly increasing score bounded in ``[0.0, 1.0)``.
    """
    magnitude = max(0.0, -raw_bm25)
    return round(magnitude / (1.0 + magnitude), 6)


def matched_terms_for_memory(query_terms: list[str], memory: Memory) -> list[str]:
    """Return the query terms present in a memory's searchable text fields."""
    searchable_parts = [memory.content]
    for field_val in (memory.subject, memory.predicate, memory.object):
        if field_val:
            searchable_parts.append(field_val)
    tokens = {tok.casefold() for tok in _WORD_RE.findall(" ".join(searchable_parts))}
    return [term for term in query_terms if term in tokens]


def fetch_sources_for_memories(
    connection: sqlite3.Connection,
    memory_ids: list[uuid.UUID],
) -> dict[uuid.UUID, list[MemorySource]]:
    """Batch-load provenance sources for already-authorized memory IDs."""
    if not memory_ids:
        return {}
    placeholders = ", ".join("?" for _ in memory_ids)
    rows = connection.execute(
        f"SELECT * FROM memory_sources WHERE memory_id IN ({placeholders}) "
        "ORDER BY created_at ASC, id ASC",
        [str(mid) for mid in memory_ids],
    ).fetchall()
    grouped: dict[uuid.UUID, list[MemorySource]] = defaultdict(list)
    for row in rows:
        source = MemorySource.model_validate(
            {
                "id": row["id"],
                "memory_id": row["memory_id"],
                "source_type": row["source_type"],
                "source_name": row["source_name"],
                "source_reference": row["source_reference"],
                "imported_at": row["imported_at"],
                "metadata": json.loads(row["metadata"]),
                "created_at": row["created_at"],
            }
        )
        grouped[source.memory_id].append(source)
    return grouped


class FTS5KeywordRetriever:
    """Permission-first SQLite FTS5 keyword retriever."""

    def __init__(self, database: Database) -> None:
        self.database = database

    def search(
        self,
        query: str,
        filters: MemoryFilter,
        agent_id: uuid.UUID,
    ) -> list[KeywordHit]:
        terms = extract_query_terms(query)
        if not terms:
            raise ValueError("Search query must contain at least one word")

        if filters.status == MemoryStatus.ACTIVE:
            return self._search_fts5(terms, filters, agent_id)
        return self._search_non_active(terms, filters, agent_id)

    def _search_fts5(
        self,
        terms: list[str],
        filters: MemoryFilter,
        agent_id: uuid.UUID,
    ) -> list[KeywordHit]:
        match_expr = build_fts_match_expression(terms)
        where, values = _filter_sql(filters)
        where.append("m.status = 'active'")
        where.append("memory_fts MATCH ?")
        where.append(permission_predicate("m", "read"))
        parameters: list[Any] = [*values, match_expr, *permission_params(agent_id), filters.limit]

        connection = self.database.connect()
        try:
            rows = connection.execute(
                "SELECT m.*, bm25(memory_fts) AS rank FROM memory_fts "
                "JOIN memories AS m ON m.id = memory_fts.memory_id "
                f"WHERE {' AND '.join(where)} "
                "ORDER BY rank ASC, m.updated_at DESC, m.id ASC LIMIT ?",
                parameters,
            ).fetchall()
            memories = [_memory_from_row(row) for row in rows]
            sources_map = fetch_sources_for_memories(connection, [m.id for m in memories])
        finally:
            connection.close()

        hits: list[KeywordHit] = []
        for row, memory in zip(rows, memories, strict=True):
            raw_score = float(row["rank"])
            hits.append(
                KeywordHit(
                    memory=memory,
                    raw_score=raw_score,
                    normalized_score=normalize_bm25_score(raw_score),
                    matched_terms=matched_terms_for_memory(terms, memory),
                    search_source="fts5",
                    sources=sources_map.get(memory.id, []),
                )
            )
        return hits

    def _search_non_active(
        self,
        terms: list[str],
        filters: MemoryFilter,
        agent_id: uuid.UUID,
    ) -> list[KeywordHit]:
        """Search archived/superseded/deleted memories not stored in memory_fts."""
        where, values = _filter_sql(filters)
        for term in terms:
            escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where.append("LOWER(m.content) LIKE ? ESCAPE '\\'")
            values.append(f"%{escaped}%")
        where.append(permission_predicate("m", "read"))
        parameters: list[Any] = [*values, *permission_params(agent_id), filters.limit]

        connection = self.database.connect()
        try:
            rows = connection.execute(
                f"SELECT m.* FROM memories AS m WHERE {' AND '.join(where)} "
                "ORDER BY m.updated_at DESC, m.id ASC LIMIT ?",
                parameters,
            ).fetchall()
            memories = [_memory_from_row(row) for row in rows]
            sources_map = fetch_sources_for_memories(connection, [m.id for m in memories])
        finally:
            connection.close()

        hits: list[KeywordHit] = []
        for memory in memories:
            matched = matched_terms_for_memory(terms, memory)
            # Compute deterministic lexical coverage score in [0, 1].
            coverage = len(matched) / len(terms) if terms else 0.0
            hits.append(
                KeywordHit(
                    memory=memory,
                    raw_score=-coverage,
                    normalized_score=round(coverage, 6),
                    matched_terms=matched,
                    search_source="sqlite_status_filter",
                    sources=sources_map.get(memory.id, []),
                )
            )
        return hits

    def health_check(self) -> KeywordIndexHealth:
        """Inspect FTS5 table availability and active-memory parity."""
        connection = self.database.connect()
        try:
            active_count = int(
                connection.execute(
                    "SELECT COUNT(*) FROM memories WHERE status = 'active'"
                ).fetchone()[0]
            )
            try:
                indexed_count = int(
                    connection.execute("SELECT COUNT(*) FROM memory_fts").fetchone()[0]
                )
                mismatches = int(
                    connection.execute(
                        "SELECT ("
                        "  SELECT COUNT(*) FROM memories AS m "
                        "  WHERE m.status = 'active' AND NOT EXISTS ("
                        "    SELECT 1 FROM memory_fts AS f WHERE f.memory_id = m.id"
                        "  )"
                        ") + ("
                        "  SELECT COUNT(*) FROM memory_fts AS f "
                        "  WHERE NOT EXISTS ("
                        "    SELECT 1 FROM memories AS m "
                        "    WHERE m.id = f.memory_id AND m.status = 'active'"
                        "  )"
                        ")"
                    ).fetchone()[0]
                )
            except sqlite3.Error as exc:
                return KeywordIndexHealth(
                    available=False,
                    indexed_count=0,
                    active_memory_count=active_count,
                    in_sync=False,
                    error=str(exc),
                )
        finally:
            connection.close()
        return KeywordIndexHealth(
            available=True,
            indexed_count=indexed_count,
            active_memory_count=active_count,
            in_sync=mismatches == 0,
        )
