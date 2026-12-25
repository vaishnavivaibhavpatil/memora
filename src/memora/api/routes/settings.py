"""Safe runtime configuration endpoint (never exposes tokens or secrets)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status

from memora.api.dependencies import get_services, require_caller
from memora.database.migrations import LATEST_SCHEMA_VERSION, get_schema_version
from memora.security.audit import record_access_denied, record_audit_event
from memora.security.identity import CallerIdentity

router = APIRouter(tags=["settings"])


@router.get("/settings")
def get_safe_settings(
    request: Request,
    caller: CallerIdentity = Depends(require_caller),  # noqa: B008
) -> dict[str, Any]:
    """Return non-secret configuration and active search capabilities."""
    services = get_services(request)
    cfg = services.settings
    connection = services.database.connect()
    try:
        schema_version = get_schema_version(connection)
    finally:
        connection.close()

    return {
        "data_dir": str(cfg.data_dir.expanduser().resolve()),
        "database_path": str(services.database.path),
        "schema_version": schema_version,
        "latest_schema_version": LATEST_SCHEMA_VERSION,
        "log_level": cfg.log_level,
        "mcp_transport": cfg.mcp_transport,
        "http_host": cfg.http_host,
        "http_port": cfg.http_port,
        "cors_allowed_origins": list(cfg.cors_allowed_origins),
        "http_auth_configured": bool(cfg.http_auth_token and cfg.http_auth_token.strip()),
        "agent_token_configured": bool(cfg.agent_token and cfg.agent_token.strip()),
        "vector_backend": cfg.vector_backend,
        "vector_provider": cfg.vector_provider,
        "embedding_model": cfg.embedding_model,
        "vector_index_version": cfg.vector_index_version,
        "context_default_max_chars": cfg.context_default_max_chars,
        "context_default_max_tokens": cfg.context_default_max_tokens,
        "retention_days": cfg.retention_days,
        "caller_agent_id": str(caller.agent.id),
        "capabilities": services.retrieval.capabilities(),
    }


@router.post("/maintenance/reindex")
def rebuild_search_index(
    request: Request,
    caller: CallerIdentity = Depends(require_caller),  # noqa: B008
) -> dict[str, Any]:
    """Rebuild the derived SQLite FTS5 keyword index (admin callers only)."""
    services = get_services(request)
    if not services.agents.is_admin_agent(caller.agent.id):
        record_access_denied(
            services.database,
            caller.agent.id,
            transport="http",
            operation="api.POST./api/maintenance/reindex",
            resource_type="search_index",
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only unrestricted admin agents may rebuild the search index.",
        )
    reindexed_count = services.memories.rebuild_search_index()
    record_audit_event(
        services.database,
        "search_index.rebuilt",
        caller.agent.id,
        {"reindexed_count": reindexed_count},
    )
    return {"reindexed_count": reindexed_count}
