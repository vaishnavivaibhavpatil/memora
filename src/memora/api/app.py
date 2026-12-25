"""FastAPI application factory for Memora's loopback-first management API."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from memora.api.dependencies import ApiServices
from memora.api.routes import (
    activity,
    agents,
    conflicts,
    entities,
    graph,
    health,
    import_export,
    memories,
    settings,
)
from memora.config import Settings
from memora.database.connection import Database
from memora.repositories.agents import AgentRepository
from memora.search.base import EmbeddingProvider, VectorBackend
from memora.security.auth import validate_transport_security
from memora.security.identity import IdentityResolver
from memora.services.conflict_service import ConflictService
from memora.services.context_service import ContextService
from memora.services.graph_service import GraphService
from memora.services.import_export import ExportService, ImportService
from memora.services.lifecycle_service import LifecycleService
from memora.services.memory_service import MemoryService
from memora.services.retrieval_service import RetrievalService

logger = logging.getLogger("memora.api")

_STATUS_CODES = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    409: "conflict",
    422: "validation_error",
    500: "internal_error",
}


def create_app(
    database: Database,
    cfg: Settings | None = None,
    *,
    agent_token: str | None = None,
    http_auth_token: str | None = None,
    allow_agent_tokens_only: bool = False,
    vector_backend: VectorBackend | None = None,
    embedding_provider: EmbeddingProvider | None = None,
    dashboard_dist_dir: Path | None = None,
) -> FastAPI:
    """Create a configured FastAPI management API bound to shared Memora domain services."""
    resolved_settings = cfg or Settings()
    resolved_agent_token = agent_token if agent_token is not None else resolved_settings.agent_token
    resolved_http_token = (
        http_auth_token if http_auth_token is not None else resolved_settings.http_auth_token
    )

    validate_transport_security(
        transport="http",
        http_auth_token=resolved_http_token,
        agent_token=resolved_agent_token,
        allow_agent_tokens_only=allow_agent_tokens_only,
    )

    origins = [
        origin.strip() for origin in resolved_settings.cors_allowed_origins if origin.strip()
    ]
    if any(origin == "*" for origin in origins):
        raise ValueError(
            "Wildcard CORS origin '*' is forbidden for the Memora management API. "
            "Configure explicit local dashboard origins in MEMORA_CORS_ALLOWED_ORIGINS."
        )

    identity = IdentityResolver(
        database,
        transport="http",
        local_agent_token=resolved_agent_token,
        http_auth_token=resolved_http_token,
    )
    graph_service = GraphService(database)
    conflict_service = ConflictService(database)
    retrieval_service = RetrievalService(
        database,
        resolved_settings,
        vector_backend=vector_backend,
        embedding_provider=embedding_provider,
    )
    context_service = ContextService(
        database,
        retrieval_service=retrieval_service,
        graph_service=graph_service,
        conflict_service=conflict_service,
    )
    services = ApiServices(
        database=database,
        settings=resolved_settings,
        identity=identity,
        agents=AgentRepository(database),
        memories=MemoryService(database),
        retrieval=retrieval_service,
        context=context_service,
        graph=graph_service,
        lifecycle=LifecycleService(database),
        conflicts=conflict_service,
        exporter=ExportService(database),
        importer=ImportService(database),
    )

    app = FastAPI(
        title="Memora Management API",
        version="0.1.0",
        description="Local-first management API for Memora.",
    )
    app.state.services = services

    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

    @app.exception_handler(HTTPException)
    async def http_exception_handler(_request: Request, exc: HTTPException) -> JSONResponse:
        code = _STATUS_CODES.get(exc.status_code, "http_error")
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": code, "message": str(exc.detail)}},
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        details: list[dict[str, Any]] = [
            {
                "loc": [str(part) for part in err.get("loc", ())],
                "msg": str(err.get("msg", "Invalid value")),
                "type": str(err.get("type", "validation_error")),
            }
            for err in exc.errors()
        ]
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={
                "error": {
                    "code": "validation_error",
                    "message": "Request validation failed",
                    "details": details,
                }
            },
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(_request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error in management API: %s", type(exc).__name__)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "error": {
                    "code": "internal_error",
                    "message": "Operation failed due to an unexpected internal error",
                }
            },
        )

    for router in (
        health.router,
        memories.router,
        entities.router,
        graph.router,
        agents.router,
        activity.router,
        conflicts.router,
        settings.router,
        import_export.router,
    ):
        app.include_router(router, prefix="/api")

    resolved_dist = _resolve_dashboard_dist(dashboard_dist_dir)
    if resolved_dist is not None:
        _mount_dashboard_spa(app, resolved_dist)

    return app


def _resolve_dashboard_dist(explicit_dir: Path | None) -> Path | None:
    if explicit_dir is not None:
        candidate = explicit_dir.expanduser().resolve()
        return candidate if (candidate / "index.html").is_file() else None
    repo_default = Path(__file__).resolve().parents[3] / "dashboard" / "dist"
    return repo_default if (repo_default / "index.html").is_file() else None


def _mount_dashboard_spa(app: FastAPI, dist_dir: Path) -> None:
    """Serve the built React dashboard bundle alongside /api/* safely."""
    assets_dir = dist_dir / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=assets_dir), name="dashboard-assets")

    index_file = dist_dir / "index.html"
    dist_root = dist_dir.resolve()

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa(full_path: str) -> FileResponse:
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
        if full_path:
            candidate = (dist_root / full_path).resolve()
            if candidate.is_relative_to(dist_root) and candidate.is_file():
                return FileResponse(candidate)
        return FileResponse(index_file)
