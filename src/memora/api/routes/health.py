"""Health readiness and caller-scoped real database statistics endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from memora.api.dependencies import get_services, require_caller
from memora.database.migrations import LATEST_SCHEMA_VERSION, get_schema_version
from memora.models.memory import PermissionOperation
from memora.repositories.permissions import permission_params, permission_predicate
from memora.security.identity import CallerIdentity

router = APIRouter(tags=["health"])


@router.get("/health")
def get_health(request: Request) -> dict[str, Any]:
    """Unauthenticated readiness probe exposing no memory data, paths, or secrets."""
    services = get_services(request)
    connection = services.database.connect()
    try:
        schema_version = get_schema_version(connection)
        connection.execute("SELECT 1").fetchone()
        db_ready = True
    except Exception:
        schema_version = 0
        db_ready = False
    finally:
        connection.close()

    kw_health = services.retrieval.keyword_health()
    vec_status = services.retrieval.vector_status()
    return {
        "status": "ok" if db_ready and schema_version == LATEST_SCHEMA_VERSION else "degraded",
        "database_ready": db_ready,
        "schema_version": schema_version,
        "latest_schema_version": LATEST_SCHEMA_VERSION,
        "fts5_available": kw_health.available,
        "vector_available": vec_status.available,
    }


@router.get("/stats")
def get_stats(
    request: Request,
    caller: CallerIdentity = Depends(require_caller),  # noqa: B008
) -> dict[str, Any]:
    """Return real, caller-scoped database statistics and search index health."""
    services = get_services(request)
    aid = caller.agent.id
    p_mem = permission_predicate("m", PermissionOperation.READ)
    p_ent = permission_predicate("e", PermissionOperation.READ)
    p_ma = permission_predicate("ma", PermissionOperation.READ)
    p_mb = permission_predicate("mb", PermissionOperation.READ)
    params_1 = permission_params(aid)

    connection = services.database.connect()
    try:
        total_memories = int(
            connection.execute(
                f"SELECT COUNT(*) FROM memories AS m WHERE {p_mem}", params_1
            ).fetchone()[0]
        )
        by_scope = {
            str(row["scope"]): int(row["cnt"])
            for row in connection.execute(
                f"SELECT m.scope, COUNT(*) AS cnt FROM memories AS m WHERE {p_mem} "
                "GROUP BY m.scope ORDER BY m.scope ASC",
                params_1,
            ).fetchall()
        }
        by_status = {
            str(row["status"]): int(row["cnt"])
            for row in connection.execute(
                f"SELECT m.status, COUNT(*) AS cnt FROM memories AS m WHERE {p_mem} "
                "GROUP BY m.status ORDER BY m.status ASC",
                params_1,
            ).fetchall()
        }
        by_type = {
            str(row["memory_type"]): int(row["cnt"])
            for row in connection.execute(
                f"SELECT m.memory_type, COUNT(*) AS cnt FROM memories AS m WHERE {p_mem} "
                "GROUP BY m.memory_type ORDER BY cnt DESC, m.memory_type ASC",
                params_1,
            ).fetchall()
        }
        total_entities = int(
            connection.execute(
                f"SELECT COUNT(*) FROM entities AS e WHERE {p_ent}", params_1
            ).fetchone()[0]
        )
        # Count relationships only when caller holds READ permission on both endpoints.
        total_relationships = int(
            connection.execute(
                "SELECT COUNT(*) FROM relationships AS r WHERE "
                f"((r.source_type = 'memory' AND EXISTS ("
                f"    SELECT 1 FROM memories AS m WHERE m.id = r.source_id AND {p_mem}))"
                f" OR (r.source_type = 'entity' AND EXISTS ("
                f"    SELECT 1 FROM entities AS e WHERE e.id = r.source_id AND {p_ent}))) "
                "AND "
                f"((r.target_type = 'memory' AND EXISTS ("
                f"    SELECT 1 FROM memories AS m WHERE m.id = r.target_id AND {p_mem}))"
                f" OR (r.target_type = 'entity' AND EXISTS ("
                f"    SELECT 1 FROM entities AS e WHERE e.id = r.target_id AND {p_ent})))",
                (*params_1, *params_1, *params_1, *params_1),
            ).fetchone()[0]
        )
        conflicts_by_status = {
            str(row["status"]): int(row["cnt"])
            for row in connection.execute(
                "SELECT c.status, COUNT(*) AS cnt FROM conflict_candidates AS c "
                "JOIN memories AS ma ON ma.id = c.memory_a_id "
                "JOIN memories AS mb ON mb.id = c.memory_b_id "
                f"WHERE {p_ma} AND {p_mb} GROUP BY c.status",
                (*params_1, *params_1),
            ).fetchall()
        }
        schema_version = get_schema_version(connection)
    finally:
        connection.close()

    capabilities = services.retrieval.capabilities()
    return {
        "schema_version": schema_version,
        "memories": {
            "total": total_memories,
            "by_scope": by_scope,
            "by_status": by_status,
            "by_type": by_type,
        },
        "entities": {"total": total_entities},
        "relationships": {"total": total_relationships},
        "conflicts": {
            "total": sum(conflicts_by_status.values()),
            "open": conflicts_by_status.get("open", 0),
            "resolved": conflicts_by_status.get("resolved", 0),
            "dismissed": conflicts_by_status.get("dismissed", 0),
        },
        "search": capabilities,
    }
