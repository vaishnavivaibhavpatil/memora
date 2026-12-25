"""Optional, replaceable local vector retrieval backends.

Memora never requires a paid API, hosted embedding service, or optional vector package.
When disabled or missing a provider/dependency, backends report unavailability honestly
and never pretend semantic search executed.
"""

from __future__ import annotations

import importlib.util
import math
import sqlite3
import struct
import uuid
from datetime import datetime
from typing import Any

from memora.config import Settings
from memora.database.connection import Database
from memora.models.memory import MemoryFilter, PermissionOperation
from memora.repositories.memories import _filter_sql, _memory_from_row
from memora.repositories.permissions import permission_params, permission_predicate, utc_now_str
from memora.search.base import (
    EmbeddingProvider,
    SemanticHit,
    VectorBackend,
    VectorBackendStatus,
    VectorBackendUnavailable,
    VectorIndexMetadata,
)


def pack_vector(vector: list[float]) -> bytes:
    """Serialize a float vector into compact little-endian float32 bytes."""
    if not vector:
        raise ValueError("Embedding vector must not be empty")
    return struct.pack(f"<{len(vector)}f", *vector)


def unpack_vector(blob: bytes, dimensions: int) -> list[float]:
    """Deserialize little-endian float32 bytes back into floats."""
    expected_size = dimensions * 4
    if len(blob) != expected_size:
        raise ValueError(
            f"Vector blob size mismatch: expected {expected_size} bytes, got {len(blob)}"
        )
    return list(struct.unpack(f"<{dimensions}f", blob))


def cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    """Compute exact cosine similarity between two equal-length vectors."""
    if len(vec_a) != len(vec_b):
        raise ValueError(f"Vector dimension mismatch: {len(vec_a)} != {len(vec_b)}")
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for a, b in zip(vec_a, vec_b, strict=True):
        dot += a * b
        norm_a += a * a
        norm_b += b * b
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    score = dot / (math.sqrt(norm_a) * math.sqrt(norm_b))
    return max(-1.0, min(1.0, score))


class DisabledVectorBackend:
    """Default honest no-op backend when vector search is disabled."""

    def __init__(self, index_version: str = "1") -> None:
        self.index_version = index_version

    def status(self) -> VectorBackendStatus:
        return VectorBackendStatus(
            backend="disabled",
            enabled=False,
            available=False,
            index_version=self.index_version,
            reason="Vector search is disabled (MEMORA_VECTOR_BACKEND=disabled).",
        )

    def metadata(self) -> VectorIndexMetadata | None:
        return None

    def rebuild_from_sqlite(self) -> int:
        raise VectorBackendUnavailable(
            "Cannot rebuild vector index because vector_backend is disabled."
        )

    def upsert_memory(self, memory_id: uuid.UUID, content: str, content_hash: str) -> None:
        raise VectorBackendUnavailable(
            "Cannot index memory embedding because vector_backend is disabled."
        )

    def delete_memory(self, memory_id: uuid.UUID) -> None:
        return None

    def search(
        self,
        query: str,
        filters: MemoryFilter,
        agent_id: uuid.UUID,
    ) -> list[SemanticHit]:
        raise VectorBackendUnavailable(
            "Semantic/vector retrieval is unavailable (vector_backend is disabled). "
            "Use mode='keyword', 'graph', or 'hybrid'."
        )


class UnavailableVectorBackend:
    """Honest fallback when a vector backend is configured but missing provider/dependency."""

    def __init__(
        self,
        backend: str,
        reason: str,
        *,
        provider: str | None = None,
        model: str | None = None,
        index_version: str = "1",
    ) -> None:
        self.backend = backend
        self.reason = reason
        self.provider = provider
        self.model = model
        self.index_version = index_version

    def status(self) -> VectorBackendStatus:
        return VectorBackendStatus(
            backend=self.backend,
            enabled=True,
            available=False,
            provider=self.provider,
            model=self.model,
            index_version=self.index_version,
            reason=self.reason,
        )

    def metadata(self) -> VectorIndexMetadata | None:
        return None

    def rebuild_from_sqlite(self) -> int:
        raise VectorBackendUnavailable(self.reason)

    def upsert_memory(self, memory_id: uuid.UUID, content: str, content_hash: str) -> None:
        raise VectorBackendUnavailable(self.reason)

    def delete_memory(self, memory_id: uuid.UUID) -> None:
        return None

    def search(
        self,
        query: str,
        filters: MemoryFilter,
        agent_id: uuid.UUID,
    ) -> list[SemanticHit]:
        raise VectorBackendUnavailable(self.reason)


class SQLiteVectorBackend:
    """Local SQLite-backed vector index using an injected replaceable EmbeddingProvider.

    SQLite ``memories`` remains the source of truth; ``memory_embeddings`` and
    ``vector_index_meta`` are derived and can be completely rebuilt at any time.
    """

    backend_name = "sqlite"

    def __init__(
        self,
        database: Database,
        provider: EmbeddingProvider,
        *,
        index_version: str = "1",
    ) -> None:
        self.database = database
        self.provider = provider
        self.index_version = index_version.strip() or "1"

    def _has_tables(self, connection: sqlite3.Connection) -> bool:
        rows = connection.execute(
            "SELECT name FROM sqlite_schema WHERE type = 'table' "
            "AND name IN ('vector_index_meta', 'memory_embeddings')"
        ).fetchall()
        return len(rows) == 2

    def metadata(self) -> VectorIndexMetadata | None:
        connection = self.database.connect()
        try:
            if not self._has_tables(connection):
                return None
            row = connection.execute("SELECT * FROM vector_index_meta WHERE id = 1").fetchone()
            indexed_count = int(
                connection.execute(
                    "SELECT COUNT(*) FROM memory_embeddings "
                    "WHERE backend = ? AND provider = ? AND model = ? AND index_version = ?",
                    (
                        self.backend_name,
                        self.provider.provider_name,
                        self.provider.model_name,
                        self.index_version,
                    ),
                ).fetchone()[0]
            )
            if row is None:
                return VectorIndexMetadata(
                    backend=self.backend_name,
                    provider=self.provider.provider_name,
                    model=self.provider.model_name,
                    index_version=self.index_version,
                    dimensions=self.provider.dimensions,
                    indexed_count=indexed_count,
                )
            return VectorIndexMetadata(
                backend=str(row["backend"]),
                provider=row["provider"],
                model=row["model"],
                index_version=str(row["index_version"]),
                dimensions=row["dimensions"],
                indexed_count=indexed_count,
                rebuilt_at=_parse_opt_dt(row["rebuilt_at"]),
                updated_at=_parse_opt_dt(row["updated_at"]),
            )
        finally:
            connection.close()

    def status(self) -> VectorBackendStatus:
        connection = self.database.connect()
        try:
            has_tables = self._has_tables(connection)
        finally:
            connection.close()
        if not has_tables:
            return VectorBackendStatus(
                backend=self.backend_name,
                enabled=True,
                available=False,
                provider=self.provider.provider_name,
                model=self.provider.model_name,
                index_version=self.index_version,
                dimensions=self.provider.dimensions,
                reason="Vector index tables missing; run 'memora init' to apply schema v6.",
            )
        meta = self.metadata()
        return VectorBackendStatus(
            backend=self.backend_name,
            enabled=True,
            available=True,
            provider=self.provider.provider_name,
            model=self.provider.model_name,
            index_version=self.index_version,
            dimensions=self.provider.dimensions,
            indexed_count=meta.indexed_count if meta else 0,
            rebuilt_at=meta.rebuilt_at if meta else None,
        )

    def _validate_vector(self, vector: list[float]) -> None:
        if len(vector) != self.provider.dimensions:
            raise ValueError(
                f"Embedding provider '{self.provider.provider_name}' returned "
                f"{len(vector)} dimensions, expected {self.provider.dimensions}"
            )

    def rebuild_from_sqlite(self) -> int:
        """Delete derived vector entries and re-embed all active memories from SQLite."""
        now = utc_now_str()
        connection = self.database.connect()
        try:
            if not self._has_tables(connection):
                raise VectorBackendUnavailable(
                    "Vector index tables missing; run 'memora init' to apply schema v6."
                )
            rows = connection.execute(
                "SELECT id, content, normalized_content_hash FROM memories "
                "WHERE status = 'active' ORDER BY id ASC"
            ).fetchall()
        finally:
            connection.close()

        vectors: list[list[float]] = []
        if rows:
            texts = [str(row["content"]) for row in rows]
            vectors = self.provider.embed(texts)
            if len(vectors) != len(rows):
                raise ValueError(
                    f"Embedding provider returned {len(vectors)} vectors for {len(rows)} memories"
                )
            for vec in vectors:
                self._validate_vector(vec)

        with self.database.transaction() as tx:
            tx.execute("DELETE FROM memory_embeddings")
            for row, vec in zip(rows, vectors, strict=True):
                tx.execute(
                    "INSERT INTO memory_embeddings "
                    "(memory_id, content_hash, backend, provider, model, index_version, "
                    "dimensions, vector_blob, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        str(row["id"]),
                        str(row["normalized_content_hash"]),
                        self.backend_name,
                        self.provider.provider_name,
                        self.provider.model_name,
                        self.index_version,
                        self.provider.dimensions,
                        pack_vector(vec),
                        now,
                        now,
                    ),
                )
            tx.execute(
                "INSERT INTO vector_index_meta "
                "(id, backend, provider, model, index_version, dimensions, rebuilt_at, updated_at) "
                "VALUES (1, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET "
                "backend = excluded.backend, "
                "provider = excluded.provider, "
                "model = excluded.model, "
                "index_version = excluded.index_version, "
                "dimensions = excluded.dimensions, "
                "rebuilt_at = excluded.rebuilt_at, "
                "updated_at = excluded.updated_at",
                (
                    self.backend_name,
                    self.provider.provider_name,
                    self.provider.model_name,
                    self.index_version,
                    self.provider.dimensions,
                    now,
                    now,
                ),
            )
        return len(rows)

    def upsert_memory(self, memory_id: uuid.UUID, content: str, content_hash: str) -> None:
        vectors = self.provider.embed([content])
        if len(vectors) != 1:
            raise ValueError(f"Expected 1 embedding vector, got {len(vectors)}")
        vec = vectors[0]
        self._validate_vector(vec)
        now = utc_now_str()
        with self.database.transaction() as tx:
            if not self._has_tables(tx):
                raise VectorBackendUnavailable(
                    "Vector index tables missing; run 'memora init' to apply schema v6."
                )
            tx.execute(
                "INSERT INTO memory_embeddings "
                "(memory_id, content_hash, backend, provider, model, index_version, "
                "dimensions, vector_blob, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(memory_id) DO UPDATE SET "
                "content_hash = excluded.content_hash, "
                "backend = excluded.backend, "
                "provider = excluded.provider, "
                "model = excluded.model, "
                "index_version = excluded.index_version, "
                "dimensions = excluded.dimensions, "
                "vector_blob = excluded.vector_blob, "
                "updated_at = excluded.updated_at",
                (
                    str(memory_id),
                    content_hash,
                    self.backend_name,
                    self.provider.provider_name,
                    self.provider.model_name,
                    self.index_version,
                    self.provider.dimensions,
                    pack_vector(vec),
                    now,
                    now,
                ),
            )
            tx.execute(
                "INSERT INTO vector_index_meta "
                "(id, backend, provider, model, index_version, dimensions, rebuilt_at, updated_at) "
                "VALUES (1, ?, ?, ?, ?, ?, NULL, ?) "
                "ON CONFLICT(id) DO UPDATE SET "
                "backend = excluded.backend, "
                "provider = excluded.provider, "
                "model = excluded.model, "
                "index_version = excluded.index_version, "
                "dimensions = excluded.dimensions, "
                "updated_at = excluded.updated_at",
                (
                    self.backend_name,
                    self.provider.provider_name,
                    self.provider.model_name,
                    self.index_version,
                    self.provider.dimensions,
                    now,
                ),
            )

    def delete_memory(self, memory_id: uuid.UUID) -> None:
        with self.database.transaction() as tx:
            if not self._has_tables(tx):
                return
            tx.execute("DELETE FROM memory_embeddings WHERE memory_id = ?", (str(memory_id),))

    def search(
        self,
        query: str,
        filters: MemoryFilter,
        agent_id: uuid.UUID,
    ) -> list[SemanticHit]:
        query_vectors = self.provider.embed([query])
        if len(query_vectors) != 1:
            raise ValueError(f"Expected 1 query embedding vector, got {len(query_vectors)}")
        query_vec = query_vectors[0]
        self._validate_vector(query_vec)

        where, values = _filter_sql(filters)
        where.append("ve.backend = ?")
        where.append("ve.provider = ?")
        where.append("ve.model = ?")
        where.append("ve.index_version = ?")
        where.append("ve.dimensions = ?")
        where.append(permission_predicate("m", PermissionOperation.READ))
        parameters: list[Any] = [
            *values,
            self.backend_name,
            self.provider.provider_name,
            self.provider.model_name,
            self.index_version,
            self.provider.dimensions,
            *permission_params(agent_id),
        ]

        connection = self.database.connect()
        try:
            if not self._has_tables(connection):
                raise VectorBackendUnavailable(
                    "Vector index tables missing; run 'memora init' to apply schema v6."
                )
            rows = connection.execute(
                "SELECT m.*, ve.vector_blob, ve.dimensions, ve.model, ve.provider, "
                "ve.index_version FROM memory_embeddings AS ve "
                "JOIN memories AS m ON m.id = ve.memory_id "
                f"WHERE {' AND '.join(where)}",
                parameters,
            ).fetchall()
        finally:
            connection.close()

        scored: list[SemanticHit] = []
        for row in rows:
            memory = _memory_from_row(row)
            vec = unpack_vector(bytes(row["vector_blob"]), int(row["dimensions"]))
            similarity = cosine_similarity(query_vec, vec)
            normalized = max(0.0, min(1.0, (similarity + 1.0) / 2.0))
            scored.append(
                SemanticHit(
                    memory=memory,
                    similarity=round(similarity, 6),
                    normalized_score=round(normalized, 6),
                    model=str(row["model"]),
                    provider=str(row["provider"]),
                    index_version=str(row["index_version"]),
                )
            )
        scored.sort(
            key=lambda h: (-h.similarity, -h.memory.updated_at.timestamp(), str(h.memory.id))
        )
        return scored[: filters.limit]


def create_vector_backend(
    database: Database,
    settings: Settings,
    *,
    embedding_provider: EmbeddingProvider | None = None,
) -> VectorBackend:
    """Instantiate the configured vector backend honestly without mandatory dependencies."""
    name = settings.vector_backend.strip().lower()
    if name in {"", "disabled", "none"}:
        return DisabledVectorBackend(index_version=settings.vector_index_version)

    if name == "sqlite":
        if embedding_provider is None:
            return UnavailableVectorBackend(
                backend="sqlite",
                provider=settings.vector_provider,
                model=settings.embedding_model,
                index_version=settings.vector_index_version,
                reason=(
                    "SQLite vector backend is configured but no local embedding provider "
                    "is attached."
                ),
            )
        return SQLiteVectorBackend(
            database,
            embedding_provider,
            index_version=settings.vector_index_version,
        )

    if name == "sqlite-vec":
        if importlib.util.find_spec("sqlite_vec") is None:
            return UnavailableVectorBackend(
                backend="sqlite-vec",
                provider=settings.vector_provider,
                model=settings.embedding_model,
                index_version=settings.vector_index_version,
                reason=(
                    "Optional dependency 'sqlite-vec' is not installed. "
                    "Install it or set MEMORA_VECTOR_BACKEND=disabled."
                ),
            )
        return UnavailableVectorBackend(
            backend="sqlite-vec",
            provider=settings.vector_provider,
            model=settings.embedding_model,
            index_version=settings.vector_index_version,
            reason=(
                "sqlite-vec is installed, but no embedding provider adapter is configured "
                "for this Memora process."
            ),
        )

    return UnavailableVectorBackend(
        backend=name,
        provider=settings.vector_provider,
        model=settings.embedding_model,
        index_version=settings.vector_index_version,
        reason=(
            f"Vector backend '{settings.vector_backend}' is not supported. "
            "Supported values: 'disabled', 'sqlite' (with an attached EmbeddingProvider)."
        ),
    )


def _parse_opt_dt(raw: str | None) -> datetime | None:
    if raw is None:
        return None
    normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    return datetime.fromisoformat(normalized)
