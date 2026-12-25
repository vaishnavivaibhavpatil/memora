import json
from pathlib import Path
from typing import Annotated, Literal

import typer
import uvicorn

from memora.api.app import create_app
from memora.config import Settings
from memora.database.connection import Database
from memora.database.migrations import LATEST_SCHEMA_VERSION, get_schema_version, migrate_database
from memora.logging_config import configure_logging
from memora.mcp.server import create_mcp_server
from memora.models.memory import Scope
from memora.search.keyword import FTS5KeywordRetriever
from memora.search.vector import create_vector_backend
from memora.security.auth import is_loopback_host
from memora.services.import_export import (
    CollisionStrategy,
    ExportOptions,
    ExportService,
    ImportCollisionError,
    ImportOptions,
    ImportService,
)
from memora.services.memory_service import MemoryService

app = typer.Typer(help="Memora local-first memory server", no_args_is_help=True)


@app.command()
def init(
    data_dir: Annotated[
        Path | None,
        typer.Option(help="Directory for the Memora database"),
    ] = None,
) -> None:
    """Initialize the Memora database and apply migrations."""
    settings = Settings()
    if data_dir is not None:
        settings.data_dir = data_dir.expanduser().resolve()
    configure_logging(settings.log_level)
    database = Database(settings.resolved_database_path())
    result = migrate_database(database)
    typer.echo(
        f"Initialized database at {database.path} "
        f"(schema {result.from_version} -> {result.to_version})."
    )


@app.command()
def status(
    data_dir: Annotated[
        Path | None,
        typer.Option(help="Directory for the Memora database"),
    ] = None,
) -> None:
    """Report database and schema status."""
    settings = Settings()
    if data_dir is not None:
        settings.data_dir = data_dir.expanduser().resolve()
    configure_logging(settings.log_level)
    database = Database(settings.resolved_database_path())
    if not database.path.exists():
        typer.echo(f"Database: not initialized ({database.path})")
        raise typer.Exit(code=1)

    connection = database.connect()
    try:
        version = get_schema_version(connection)
        memory_count = connection.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
    finally:
        connection.close()

    kw_health = FTS5KeywordRetriever(database).health_check()
    vec_status = create_vector_backend(database, settings).status()

    typer.echo(f"Database: {database.path}")
    typer.echo(f"Schema version: {version}")
    typer.echo(f"Memory rows: {memory_count}")
    if kw_health.available:
        sync_label = "in sync" if kw_health.in_sync else "out of sync (run 'memora reindex')"
        typer.echo(
            f"FTS5: available ({kw_health.indexed_count} indexed / "
            f"{kw_health.active_memory_count} active, {sync_label})"
        )
    else:
        typer.echo(f"FTS5: unavailable ({kw_health.error or 'unknown error'})")

    if not vec_status.enabled:
        typer.echo(f"Vector backend: disabled ({vec_status.backend})")
    elif vec_status.available:
        typer.echo(
            f"Vector backend: available ({vec_status.backend}, "
            f"provider={vec_status.provider}, model={vec_status.model}, "
            f"version={vec_status.index_version}, indexed={vec_status.indexed_count})"
        )
    else:
        typer.echo(f"Vector backend: unavailable ({vec_status.backend}: {vec_status.reason})")


@app.command()
def doctor(
    data_dir: Annotated[
        Path | None,
        typer.Option(help="Directory for the Memora database"),
    ] = None,
) -> None:
    """Check database integrity, migrations, and FTS health."""
    settings = Settings()
    if data_dir is not None:
        settings.data_dir = data_dir.expanduser().resolve()
    configure_logging(settings.log_level)
    database = Database(settings.resolved_database_path())
    if not database.path.exists():
        typer.echo("FAIL: database is not initialized")
        raise typer.Exit(code=1)

    connection = database.connect()
    problems: list[str] = []
    warnings: list[str] = []

    try:
        settings.normalized_transport()
    except ValueError as exc:
        problems.append(f"invalid configuration: {exc}")
    if any(origin.strip() == "*" for origin in settings.cors_allowed_origins):
        problems.append("invalid configuration: wildcard '*' CORS origin is forbidden")
    if not is_loopback_host(settings.http_host):
        warnings.append(
            f"HTTP bind host '{settings.http_host}' is non-loopback; "
            "ensure TLS and network controls are in place"
        )

    try:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            problems.append(f"integrity_check returned {integrity}")
        if get_schema_version(connection) != LATEST_SCHEMA_VERSION:
            problems.append("unexpected schema version")
    finally:
        connection.close()

    kw_health = FTS5KeywordRetriever(database).health_check()
    if not kw_health.available:
        problems.append(f"FTS5 unavailable: {kw_health.error}")
    elif not kw_health.in_sync:
        warnings.append(
            f"FTS5 index out of sync ({kw_health.indexed_count} indexed vs "
            f"{kw_health.active_memory_count} active); run 'memora reindex'"
        )

    vec_status = create_vector_backend(database, settings).status()
    if vec_status.enabled and not vec_status.available:
        warnings.append(f"Vector backend '{vec_status.backend}' unavailable: {vec_status.reason}")

    if problems:
        for problem in problems:
            typer.echo(f"FAIL: {problem}")
        raise typer.Exit(code=1)
    typer.echo("Configuration: OK")
    typer.echo("Database integrity: OK")
    typer.echo("Migrations: OK")
    if kw_health.in_sync:
        typer.echo("FTS5: OK")
    else:
        typer.echo(
            f"FTS5: WARN ({kw_health.indexed_count} indexed / "
            f"{kw_health.active_memory_count} active)"
        )
    if not vec_status.enabled:
        typer.echo("Vector backend: DISABLED")
    elif vec_status.available:
        typer.echo(
            f"Vector backend: OK ({vec_status.backend}, model={vec_status.model}, "
            f"version={vec_status.index_version}, indexed={vec_status.indexed_count})"
        )
    else:
        typer.echo(f"Vector backend: WARN ({vec_status.backend} unavailable)")
    for warning in warnings:
        typer.echo(f"WARN: {warning}")


@app.command()
def reindex(
    data_dir: Annotated[
        Path | None,
        typer.Option(help="Directory for the Memora database"),
    ] = None,
) -> None:
    """Rebuild the FTS5 search index from active SQLite memories."""
    settings = Settings()
    if data_dir is not None:
        settings.data_dir = data_dir.expanduser().resolve()
    configure_logging(settings.log_level)
    database = Database(settings.resolved_database_path())
    if not database.path.exists():
        typer.echo(f"Database is not initialized: {database.path}")
        raise typer.Exit(code=1)
    rebuilt = MemoryService(database).rebuild_search_index()
    typer.echo(f"Rebuilt FTS5 index with {rebuilt} active memories.")


@app.command()
def serve(
    data_dir: Annotated[
        Path | None,
        typer.Option(help="Directory for the Memora database"),
    ] = None,
    transport: Annotated[
        str | None,
        typer.Option(help="MCP transport: 'stdio' (default) or 'http' (Streamable HTTP)"),
    ] = None,
    host: Annotated[
        str | None,
        typer.Option(help="Bind host for HTTP transport (defaults to loopback 127.0.0.1)"),
    ] = None,
    port: Annotated[
        int | None,
        typer.Option(help="Bind port for HTTP transport"),
    ] = None,
    agent_token: Annotated[
        str | None,
        typer.Option(
            envvar="MEMORA_AGENT_TOKEN",
            help="Registered local agent credential token",
        ),
    ] = None,
    http_auth_token: Annotated[
        str | None,
        typer.Option(
            envvar="MEMORA_HTTP_AUTH_TOKEN",
            help="Required bearer token for HTTP transport authentication",
        ),
    ] = None,
    agent_tokens_only: Annotated[
        bool,
        typer.Option(
            "--agent-tokens-only",
            help="Allow HTTP mode to authenticate per-agent registered bearer tokens directly",
        ),
    ] = False,
) -> None:
    """Start the Memora FastMCP server over STDIO or authenticated Streamable HTTP."""
    settings = Settings()
    if data_dir is not None:
        settings.data_dir = data_dir.expanduser().resolve()
    if transport is not None:
        settings.mcp_transport = transport
    if host is not None:
        settings.http_host = host
    if port is not None:
        settings.http_port = port

    logger = configure_logging(settings.log_level)

    try:
        selected_transport = settings.normalized_transport()
    except ValueError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    database = Database(settings.resolved_database_path())
    if not database.path.exists():
        typer.echo(
            f"Error: database is not initialized ({database.path}). Run 'memora init' first.",
            err=True,
        )
        raise typer.Exit(code=1)

    resolved_transport: Literal["stdio", "http"] = (
        "http" if selected_transport == "http" else "stdio"
    )
    try:
        server = create_mcp_server(
            database,
            settings,
            transport=resolved_transport,
            agent_token=agent_token,
            http_auth_token=http_auth_token,
            allow_agent_tokens_only=agent_tokens_only,
        )
    except ValueError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    if resolved_transport == "stdio":
        logger.info("Starting Memora MCP server (transport=stdio, db=%s)", database.path)
        server.run(transport="stdio", show_banner=False)
        return

    if not is_loopback_host(settings.http_host):
        logger.warning(
            "Binding Memora HTTP MCP server to non-loopback host '%s'. "
            "Ensure TLS and strict network controls are in place.",
            settings.http_host,
        )
    logger.info(
        "Starting Memora MCP server (transport=streamable-http, host=%s, port=%s)",
        settings.http_host,
        settings.http_port,
    )
    server.run(
        transport="streamable-http",
        host=settings.http_host,
        port=settings.http_port,
        show_banner=False,
    )


@app.command()
def dashboard(
    data_dir: Annotated[
        Path | None,
        typer.Option(help="Directory for the Memora database"),
    ] = None,
    host: Annotated[
        str | None,
        typer.Option(help="Bind host for the management API (defaults to loopback 127.0.0.1)"),
    ] = None,
    port: Annotated[
        int | None,
        typer.Option(help="Bind port for the management API"),
    ] = None,
    agent_token: Annotated[
        str | None,
        typer.Option(
            envvar="MEMORA_AGENT_TOKEN",
            help="Registered local agent credential token",
        ),
    ] = None,
    http_auth_token: Annotated[
        str | None,
        typer.Option(
            envvar="MEMORA_HTTP_AUTH_TOKEN",
            help="Required bearer token for management API authentication",
        ),
    ] = None,
    agent_tokens_only: Annotated[
        bool,
        typer.Option(
            "--agent-tokens-only",
            help="Authenticate per-agent registered bearer tokens directly",
        ),
    ] = False,
) -> None:
    """Start the local-first Memora FastAPI management API server."""
    settings = Settings()
    if data_dir is not None:
        settings.data_dir = data_dir.expanduser().resolve()
    if host is not None:
        settings.http_host = host
    if port is not None:
        settings.http_port = port

    logger = configure_logging(settings.log_level)
    database = Database(settings.resolved_database_path())
    if not database.path.exists():
        typer.echo(
            f"Error: database is not initialized ({database.path}). Run 'memora init' first.",
            err=True,
        )
        raise typer.Exit(code=1)

    try:
        api_app = create_app(
            database,
            settings,
            agent_token=agent_token,
            http_auth_token=http_auth_token,
            allow_agent_tokens_only=agent_tokens_only,
        )
    except ValueError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    if not is_loopback_host(settings.http_host):
        logger.warning(
            "Binding Memora management API to non-loopback host '%s'. "
            "Ensure TLS and strict network controls are in place.",
            settings.http_host,
        )
    logger.info(
        "Starting Memora management API (host=%s, port=%s, db=%s)",
        settings.http_host,
        settings.http_port,
        database.path,
    )
    uvicorn.run(api_app, host=settings.http_host, port=settings.http_port)


@app.command(name="export")
def export_cmd(
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Output JSON file path (defaults to stdout)"),
    ] = None,
    data_dir: Annotated[
        Path | None,
        typer.Option(help="Directory for the Memora database"),
    ] = None,
    agent_token: Annotated[
        str | None,
        typer.Option(
            envvar="MEMORA_AGENT_TOKEN",
            help="Registered agent credential with READ and EXPORT permissions",
        ),
    ] = None,
    scope: Annotated[
        Scope | None,
        typer.Option(help="Optional scope filter (personal, project, session)"),
    ] = None,
    scope_id: Annotated[
        str | None,
        typer.Option(help="Optional scope ID filter"),
    ] = None,
    project_id: Annotated[
        str | None,
        typer.Option(help="Optional project ID filter"),
    ] = None,
    include_archived: Annotated[bool, typer.Option(help="Include archived memories")] = False,
    include_superseded: Annotated[bool, typer.Option(help="Include superseded memories")] = False,
    include_history: Annotated[
        bool, typer.Option(help="Include provenance sources and version history")
    ] = False,
    include_entities: Annotated[bool, typer.Option(help="Include entities")] = True,
    include_relationships: Annotated[bool, typer.Option(help="Include relationships")] = True,
) -> None:
    """Export authorized Memora data as versioned JSON."""
    settings = Settings()
    if data_dir is not None:
        settings.data_dir = data_dir.expanduser().resolve()
    configure_logging(settings.log_level)
    token = agent_token or settings.agent_token
    if not token:
        typer.echo("Error: MEMORA_AGENT_TOKEN or --agent-token is required.", err=True)
        raise typer.Exit(code=1)

    database = Database(settings.resolved_database_path())
    if not database.path.exists():
        typer.echo(f"Error: database is not initialized ({database.path}).", err=True)
        raise typer.Exit(code=1)

    try:
        bundle = ExportService(database).export_authorized(
            token,
            ExportOptions(
                scope=scope,
                scope_id=scope_id,
                project_id=project_id,
                include_archived=include_archived,
                include_superseded=include_superseded,
                include_entities=include_entities,
                include_relationships=include_relationships,
                include_history=include_history,
            ),
        )
    except Exception as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    serialized = json.dumps(bundle.model_dump(mode="json"), ensure_ascii=False, indent=2)
    if output is not None:
        out_path = output.expanduser().resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(serialized + "\n", encoding="utf-8")
        typer.echo(
            f"Exported {len(bundle.memories)} memories, {len(bundle.entities)} entities, "
            f"and {len(bundle.relationships)} relationships to {out_path}."
        )
    else:
        typer.echo(serialized)


@app.command(name="import")
def import_cmd(
    input_path: Annotated[
        Path,
        typer.Option("--input", "-i", help="Path to a versioned Memora JSON export file"),
    ],
    data_dir: Annotated[
        Path | None,
        typer.Option(help="Directory for the Memora database"),
    ] = None,
    agent_token: Annotated[
        str | None,
        typer.Option(
            envvar="MEMORA_AGENT_TOKEN",
            help="Registered agent credential with WRITE permissions for imported scopes",
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Validate and preview import without modifying SQLite"),
    ] = False,
    collision_strategy: Annotated[
        CollisionStrategy,
        typer.Option(help="Collision handling: 'skip' (default) or 'fail'"),
    ] = CollisionStrategy.SKIP,
) -> None:
    """Validate, preview, or atomically import a versioned Memora JSON export."""
    settings = Settings()
    if data_dir is not None:
        settings.data_dir = data_dir.expanduser().resolve()
    configure_logging(settings.log_level)
    token = agent_token or settings.agent_token
    if not token:
        typer.echo("Error: MEMORA_AGENT_TOKEN or --agent-token is required.", err=True)
        raise typer.Exit(code=1)

    resolved_input = input_path.expanduser().resolve()
    if not resolved_input.exists():
        typer.echo(f"Error: import file not found ({resolved_input}).", err=True)
        raise typer.Exit(code=1)

    database = Database(settings.resolved_database_path())
    if not database.path.exists():
        typer.echo(f"Error: database is not initialized ({database.path}).", err=True)
        raise typer.Exit(code=1)

    try:
        raw_text = resolved_input.read_text(encoding="utf-8")
        report = ImportService(database).import_bundle(
            token,
            raw_text,
            ImportOptions(dry_run=dry_run, collision_strategy=collision_strategy),
        )
    except (ImportCollisionError, PermissionError, ValueError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    mode_label = "Dry-run preview" if report.dry_run else "Imported"
    typer.echo(
        f"{mode_label} (schema {report.schema_version}): "
        f"{report.memories_created} memories created / {report.memories_skipped} skipped, "
        f"{report.entities_created} entities created / {report.entities_skipped} skipped, "
        f"{report.relationships_created} relationships created / "
        f"{report.relationships_skipped} skipped, "
        f"{len(report.collisions)} collision(s)."
    )
