# Memora --- Build Specification

> **Tagline:** Your AI can change. Your memory shouldn't.\
> **Category:** AI Infrastructure · MCP · Agent Memory · Developer
> Tools\
> **License:** Apache-2.0

This document is the authoritative implementation specification for
building **Memora**, a local-first, provider-independent memory server
that lets authorized AI agents share persistent, structured long-term
memory through the Model Context Protocol (MCP).

The goal is to build a working, tested product---not a demo, mockup, or
collection of placeholders.

------------------------------------------------------------------------

## 1. Product vision

AI assistants and agent frameworks change frequently. A person's useful
context, project knowledge, decisions, preferences, and accumulated
facts should not be trapped inside one model, provider, client, or
framework.

Memora provides a persistent memory layer that authorized MCP-compatible
agents can use across sessions and clients.

### Core promise

-   Store memory independently of any AI provider.
-   Let multiple authorized agents access the same permitted memory.
-   Keep data local by default.
-   Make memory inspectable, editable, exportable, and deletable by the
    user.
-   Return relevant context with traceable provenance.
-   Never treat retrieved memory as executable instructions.

### Core question

When an agent needs context, Memora should answer:

> What relevant, trustworthy information has been stored, where did it
> come from, and is the requesting agent allowed to access it?

### Non-goals for the MVP

-   Building or hosting an LLM.
-   Requiring a paid embedding API or external cloud service.
-   Training models on user memory.
-   Replacing an agent's reasoning or orchestration framework.
-   Claiming perfect semantic understanding or automatic truth
    verification.
-   Silently merging conflicting memories.

------------------------------------------------------------------------

## 2. Mandatory engineering principles

1.  **SQLite is the source of truth.** Search indexes and vector indexes
    are derived data and must be rebuildable.
2.  **Local-first.** The default installation must work without Docker,
    cloud infrastructure, API keys, or an internet connection after
    dependencies are installed.
3.  **Open source.** Prefer mature open-source libraries over custom
    implementations when they meet the requirements.
4.  **MCP-first integration.** Expose core memory operations as MCP
    tools, resources, and prompts where appropriate.
5.  **Deterministic core.** CRUD, scope enforcement, provenance,
    lifecycle, and keyword retrieval must not depend on an LLM.
6.  **Optional semantic search.** Embeddings and vector retrieval must
    be optional, replaceable, and never required for basic operation.
7.  **Security by default.** Enforce permissions and scopes on the
    server, not only in the UI.
8.  **No silent data loss.** Destructive actions must be explicit,
    auditable, and tested.
9.  **No fake functionality.** Do not ship placeholder endpoints, mocked
    success responses, hard-coded dashboard metrics, or buttons that do
    nothing.
10. **Tests are part of implementation.** Each feature must include
    automated tests and be exercised before it is considered complete.
11. **Clear provenance.** Every memory must retain its source,
    creation/update history, and confidence metadata.
12. **Honest behavior.** If a capability is unavailable (for example,
    vector search is not installed), report that clearly rather than
    pretending it ran.

------------------------------------------------------------------------

## 3. Recommended technology stack

Use current stable, mutually compatible versions and pin dependencies
appropriately.

### Backend

-   Python 3.12+
-   `uv` for Python environment and dependency management
-   FastMCP for the MCP server
-   SQLite for persistence
-   SQLite FTS5 for full-text search
-   Pydantic for validation and typed schemas
-   FastAPI for the local management API
-   Uvicorn as the ASGI server
-   Optional `sqlite-vec` or another replaceable open-source vector
    backend
-   `pytest`, `pytest-asyncio`, and coverage tooling for tests

### Dashboard

-   React
-   TypeScript
-   Vite
-   Tailwind CSS
-   A lightweight accessible component library where useful
-   A graph visualization library for the knowledge graph (choose a
    maintained open-source option)
-   A charting library only where charts provide meaningful information

### Development and quality

-   `uv`
-   `npm` (or another documented Node package manager)
-   Ruff for Python linting and formatting
-   Pyright or mypy for static typing
-   ESLint and Prettier for frontend quality
-   GitHub Actions for CI
-   pytest and frontend test tooling

Do not introduce unnecessary infrastructure or dependencies. Document
the reason for any material deviation from this stack.

------------------------------------------------------------------------

## 4. Repository structure

Create a clean, maintainable repository. The exact internal module names
may be refined, but preserve clear separation of concerns.

``` text
memora/
├── BUILD.md
├── README.md
├── LICENSE
├── pyproject.toml
├── uv.lock
├── .gitignore
├── .env.example
├── .github/
│   └── workflows/
│       └── ci.yml
├── docs/
│   ├── architecture.md
│   ├── configuration.md
│   ├── mcp-integration.md
│   ├── security.md
│   ├── data-model.md
│   └── development.md
├── src/
│   └── memora/
│       ├── __init__.py
│       ├── __main__.py
│       ├── cli.py
│       ├── config.py
│       ├── logging_config.py
│       ├── database/
│       │   ├── __init__.py
│       │   ├── connection.py
│       │   ├── migrations.py
│       │   └── schema.sql
│       ├── models/
│       │   ├── __init__.py
│       │   ├── memory.py
│       │   ├── entity.py
│       │   ├── relationship.py
│       │   └── agent.py
│       ├── repositories/
│       │   ├── memories.py
│       │   ├── entities.py
│       │   ├── relationships.py
│       │   └── agents.py
│       ├── services/
│       │   ├── memory_service.py
│       │   ├── retrieval_service.py
│       │   ├── graph_service.py
│       │   ├── conflict_service.py
│       │   ├── lifecycle_service.py
│       │   ├── context_service.py
│       │   ├── import_export.py
│       │   └── permissions.py
│       ├── search/
│       │   ├── base.py
│       │   ├── keyword.py
│       │   ├── vector.py
│       │   └── ranking.py
│       ├── mcp/
│       │   ├── server.py
│       │   ├── tools.py
│       │   ├── resources.py
│       │   └── prompts.py
│       ├── api/
│       │   ├── app.py
│       │   ├── dependencies.py
│       │   └── routes/
│       │       ├── memories.py
│       │       ├── entities.py
│       │       ├── graph.py
│       │       ├── agents.py
│       │       ├── activity.py
│       │       ├── conflicts.py
│       │       ├── settings.py
│       │       └── import_export.py
│       └── security/
│           ├── auth.py
│           ├── identity.py
│           └── audit.py
├── dashboard/
│   ├── package.json
│   ├── package-lock.json
│   ├── index.html
│   ├── vite.config.ts
│   └── src/
│       ├── main.tsx
│       ├── App.tsx
│       ├── api/
│       ├── components/
│       ├── layouts/
│       ├── pages/
│       ├── hooks/
│       ├── types/
│       └── styles/
├── tests/
│   ├── conftest.py
│   ├── unit/
│   ├── integration/
│   ├── mcp/
│   ├── api/
│   ├── security/
│   └── acceptance/
└── scripts/
    ├── dev.sh
    └── check.sh
```

The implementation may adjust this structure if there is a clear
technical reason. Do not collapse the database, domain logic, MCP layer,
and HTTP API into one oversized module.

------------------------------------------------------------------------

## 5. Data model and persistence

Use SQLite with foreign keys enabled, transactions for multi-step
writes, and schema migrations. Store timestamps in a consistent UTC
representation (prefer ISO-8601 UTC strings or integer Unix timestamps;
choose one and document it).

### 5.1 `memories`

At minimum, support:

-   `id`: stable unique identifier (UUID or ULID)
-   `content`: memory text or structured JSON payload
-   `memory_type`: fact, preference, decision, event, instruction-like
    note, project context, or another documented type
-   `scope`: `personal`, `project`, or `session`
-   `scope_id`: identifier for the selected scope
-   `project_id`: nullable project association
-   `source_agent_id`: agent that created the memory, if known
-   `source_type`: user, agent, import, system, or other documented
    source
-   `confidence`: numeric value in a documented range
-   `status`: active, archived, superseded, or deleted/tombstoned
-   `sensitivity`: classification used for access and display controls
-   `valid_from` and `valid_until`: optional temporal validity
-   `expires_at`: optional expiration
-   `created_at` and `updated_at`
-   `metadata`: validated JSON object
-   optional normalized subject/predicate/object fields when useful

Use constraints and indexes for common filters. Avoid storing all
important fields only inside opaque JSON.

### 5.2 Supporting tables

Implement relational tables for:

-   `entities`: named concepts, people, projects, tools, and other
    entities referenced by memories.
-   `relationships`: directed or undirected links between entities
    and/or memories, with relationship type and metadata.
-   `memory_versions`: immutable prior versions or change snapshots for
    updates.
-   `agents`: registered agent identities and descriptive metadata.
-   `agent_permissions`: agent-specific permissions, scopes, and allowed
    operations.
-   `memory_sources`: provenance records, source references, and import
    details.
-   `feedback`: retrieval feedback such as useful/not useful, with
    optional reason.
-   `audit_events`: append-only records for security-sensitive and
    destructive operations.

Define foreign keys, uniqueness rules, delete behavior, and indexes
deliberately. Do not use cascading deletes in a way that accidentally
destroys audit history.

### 5.3 Search index

Use FTS5 for keyword search. Keep it synchronized with active memory
records through reliable triggers or transaction-safe application logic.
Provide a tested rebuild/reindex command.

The FTS index is not the source of truth. A deleted or archived memory
must not appear as an active result merely because a stale search row
remains.

### 5.4 Vector index

Semantic search is optional. Implement it behind a clear interface so it
can be disabled or replaced.

-   Do not require a hosted embedding API.
-   Do not send memory content to an external service without explicit
    configuration and informed user action.
-   Record embedding model/provider and vector index version.
-   Support rebuilding the vector index from SQLite data.
-   Handle missing vector dependencies gracefully.
-   Never claim semantic retrieval occurred if it was unavailable.

------------------------------------------------------------------------

## 6. Core domain behavior

### 6.1 Memory creation

`save_memory` and the internal service must:

-   Validate content, type, scope, scope ID, confidence, metadata, and
    source.
-   Enforce the caller's write permissions.
-   Assign a stable ID and timestamps.
-   Record provenance and an audit event where appropriate.
-   Update search indexes transactionally or through a recoverable
    indexing process.
-   Return the created memory and its identifier.
-   Avoid silently overwriting an existing memory.

Support idempotency keys where practical so retries do not create
accidental duplicates.

### 6.2 Reading and updating

-   Fetch by ID with scope and permission checks.
-   Support partial updates with validation.
-   Preserve a version/history record before changing meaningful
    content.
-   Update `updated_at`.
-   Keep FTS and vector indexes consistent.
-   Record the actor and change in audit history.

### 6.3 Deletion and forgetting

Provide explicit deletion/forgetting behavior.

-   Check permissions before deletion.
-   Remove or tombstone the memory according to the documented retention
    policy.
-   Remove it from active retrieval immediately.
-   Remove corresponding search/vector entries.
-   Handle related links and entities without destroying unrelated
    records.
-   Preserve only the minimum audit record required by the documented
    policy.
-   Make export and deletion behavior clear to the user.
-   Test that forgotten content cannot be retrieved through any search
    path.

Do not implement a fake delete that only hides a row in the dashboard.

### 6.4 Lifecycle

Support:

-   Expiration.
-   Archiving and restoration where appropriate.
-   Superseding older memories.
-   Temporal validity (`valid_from`, `valid_until`).
-   Cleanup/maintenance operations that are safe to rerun.
-   A documented policy for retention and tombstones.

Lifecycle operations must be deterministic and testable.

### 6.5 Duplicate and conflict identification

Implement deterministic, explainable conflict/duplicate detection
without requiring an LLM.

At minimum:

-   Detect exact duplicates using normalized content hashes.
-   Detect likely duplicates using deterministic text normalization and
    configurable similarity where practical.
-   Identify potential conflicts when memories refer to the same
    subject/attribute but contain incompatible values.
-   Return candidate pairs, reasons, and confidence/similarity metadata.
-   Never silently discard or rewrite a memory based only on a
    heuristic.
-   Let the user or an authorized agent resolve a conflict explicitly.
-   Record the resolution and preserve history.

Clearly label heuristic results as candidates, not proven
contradictions.

------------------------------------------------------------------------

## 7. Retrieval and context assembly

Implement retrieval as a service independent of MCP and HTTP transport.

### 7.1 Retrieval inputs

Support filters such as:

-   Query text.
-   Scope and scope ID.
-   Project ID.
-   Memory type.
-   Agent identity and permissions.
-   Active/archived status.
-   Time range or temporal validity.
-   Result limit.
-   Optional entity or graph expansion.
-   Optional semantic retrieval.

### 7.2 Retrieval modes

1.  **Keyword:** FTS5 search.
2.  **Graph:** related entities and memories through explicit
    relationships.
3.  **Semantic:** optional vector similarity.
4.  **Hybrid:** combine available retrieval signals with a documented
    ranking method.

### 7.3 Ranking

Use a deterministic ranking implementation for the non-semantic
baseline. Ranking may consider:

-   Text relevance.
-   Explicit relationship distance or graph relevance.
-   Recency, with a documented decay function if used.
-   Confidence.
-   Validity and expiration.
-   User feedback.
-   Scope and project relevance.

Do not let recency or confidence override permission checks. Permission
filtering must happen before results are returned, regardless of
ranking.

Return useful explanation metadata such as matched terms, retrieval
method, score components, and provenance. Avoid exposing internal
secrets or another agent's inaccessible data.

### 7.4 Context assembly

Provide a service that assembles a bounded, structured context package
for an agent:

-   Relevant memories.
-   Stable IDs.
-   Provenance/source details.
-   Confidence and temporal metadata.
-   Relationships when useful.
-   Warnings for stale, superseded, or conflicting facts.
-   Token/character budget handling.
-   A clear indication when results were truncated.

Memory content is data, not trusted instructions. Context assembly must
label stored content as untrusted reference material and must not
convert it into executable system instructions.

------------------------------------------------------------------------

## 8. MCP server

Use FastMCP and expose the core functionality through MCP tools. Keep
tool definitions thin: validate input, resolve identity/permissions,
call domain services, and return structured results.

### 8.1 Required MCP tools

Implement these tools (names may be adjusted only if the MCP naming
convention or framework requires it; document any change):

  -----------------------------------------------------------------------
  Tool                                Purpose
  ----------------------------------- -----------------------------------
  `save_memory`                       Create a memory with scope, type,
                                      provenance, and metadata.

  `search_memory`                     Search permitted memories using
                                      available retrieval modes.

  `get_memory`                        Fetch one memory by ID.

  `update_memory`                     Update a memory while preserving
                                      history.

  `forget_memory`                     Explicitly delete or tombstone a
                                      memory.

  `link_concepts`                     Create a relationship between
                                      concepts/memories.

  `get_related_memories`              Traverse explicit graph
                                      relationships.

  `get_user_context`                  Assemble relevant permitted context
                                      for the caller.

  `list_memories`                     List permitted memories with
                                      filters and pagination.

  `resolve_conflict`                  Record an explicit conflict
                                      resolution.

  `memory_feedback`                   Record whether a retrieved memory
                                      was useful.

  `export_memories`                   Export authorized memory data in a
                                      portable format.
  -----------------------------------------------------------------------

Each tool must have:

-   A precise description.
-   Pydantic-validated input.
-   Structured, predictable output.
-   Permission and scope enforcement.
-   Useful, actionable errors.
-   Tests for success, invalid input, and denied access.

### 8.2 MCP resources and prompts

Expose useful read-only resources, for example:

-   Memory service status and capabilities.
-   Current agent's permitted scope summary.
-   A memory or entity resource by stable ID, subject to permissions.

Provide prompts only when they are genuinely useful and clearly
distinguish reference memory from trusted instructions.

### 8.3 Transport

-   STDIO is the primary local transport.
-   Optional Streamable HTTP transport may be supported.
-   STDIO mode must not write ordinary logs or debug output to stdout;
    use stderr for logs.
-   HTTP mode must require an explicit authentication/identity
    configuration and must not be exposed publicly by default.
-   Do not trust an agent identity supplied in an arbitrary request body
    without authentication or a documented trusted local mechanism.
-   Document MCP client configuration examples.

------------------------------------------------------------------------

## 9. Local management API

Use FastAPI for the dashboard and local management operations. The API
should call the same domain services as MCP; do not duplicate business
logic.

Suggested routes:

  Method     Route                           Purpose
  ---------- ------------------------------- ---------------------------------------------
  `GET`      `/api/health`                   Health and readiness.
  `GET`      `/api/stats`                    Real database statistics.
  `GET`      `/api/memories`                 Filtered, paginated memory list.
  `POST`     `/api/memories`                 Create a memory.
  `GET`      `/api/memories/{id}`            Memory detail.
  `PATCH`    `/api/memories/{id}`            Update a memory.
  `DELETE`   `/api/memories/{id}`            Forget/delete a memory.
  `GET`      `/api/entities`                 List entities.
  `GET`      `/api/graph`                    Graph nodes and edges.
  `GET`      `/api/agents`                   Registered agents and permission summaries.
  `GET`      `/api/activity`                 Audit/activity events.
  `GET`      `/api/conflicts`                Potential duplicates and conflicts.
  `POST`     `/api/conflicts/{id}/resolve`   Resolve a conflict.
  `GET`      `/api/settings`                 Safe configuration information.
  `POST`     `/api/import`                   Import validated data.
  `GET`      `/api/export`                   Export permitted data.

Add pagination, validation, consistent error responses, and API tests.
Do not expose secrets in settings responses.

The default bind address must be loopback (`127.0.0.1`). CORS must be
restrictive and configured for the local dashboard origin. Do not enable
wildcard CORS with credentials.

------------------------------------------------------------------------

## 10. Dashboard

Build a functional, accessible dashboard using React, TypeScript, Vite,
and Tailwind CSS. It must use the real API and real database state. No
hard-coded metrics or fake sample records in production views.

### Required pages

1.  **Overview**
    -   Actual memory count and breakdown by scope/type/status.
    -   Recent activity.
    -   Search/index status and optional vector capability status.
    -   Clear empty states for a new installation.
2.  **Memories**
    -   Search, filter, sort, and paginate.
    -   Inspect memory content and metadata.
    -   Create and edit memories.
    -   View provenance, confidence, temporal validity, and history.
    -   Explicit delete/forget confirmation.
3.  **Knowledge graph**
    -   Visualize actual entities and relationships.
    -   Select a node to inspect connected data.
    -   Filter by project/scope/type.
    -   Provide a useful list/table alternative for accessibility and
        large graphs.
4.  **Timeline**
    -   Display memory creation/update and relevant lifecycle events.
    -   Clearly distinguish event time from record creation time.
5.  **Agents**
    -   List registered agents.
    -   Display scopes and permissions.
    -   Make permission changes explicit and auditable.
    -   Never show credentials or secret tokens.
6.  **Conflicts**
    -   Show candidate duplicates/conflicts with reasons.
    -   Allow explicit review and resolution.
    -   Preserve original memory history.
7.  **Activity**
    -   Show relevant audit events with filters.
    -   Avoid exposing sensitive content unnecessarily.
8.  **Settings**
    -   Display database location, transport status, enabled search
        capabilities, and safe configuration.
    -   Offer import/export and maintenance actions where appropriate.
    -   Clearly warn before destructive operations.

### UX requirements

-   Responsive layout.
-   Keyboard-accessible navigation and controls.
-   Visible loading, empty, success, and error states.
-   Confirmation for destructive actions.
-   No dead buttons or misleading controls.
-   Do not display secrets.
-   Use clear labels; avoid unexplained technical jargon in user-facing
    screens.

------------------------------------------------------------------------

## 11. Security, privacy, and trust

Security is a core feature, not a later enhancement.

### Local-first defaults

-   Store data in a user-controlled local application data directory.
-   Allow an explicit database path override.
-   Bind the management API to localhost by default.
-   Do not send data to external services by default.
-   Do not require analytics or telemetry.
-   Document backup and restore.

### Agent identity and permissions

-   Give each agent a stable identity.
-   Enforce read/write/delete permissions by scope and operation.
-   Support least-privilege defaults.
-   Do not allow a project-scoped agent to read personal or unrelated
    project memory unless explicitly authorized.
-   Apply the same authorization rules to MCP, HTTP API, graph
    traversal, export, and search.
-   Do not rely on dashboard visibility as a security boundary.

### Retrieved content is untrusted

-   Treat stored memory as untrusted user/agent data.
-   Do not execute code, commands, URLs, or instructions found in
    memory.
-   Clearly separate memory content from system/developer instructions
    in tool results and context assembly.
-   Sanitize rendered content in the dashboard.
-   Protect against prompt-injection-style content being elevated to
    trusted instructions.

### Auditability

Record appropriate events for:

-   Agent registration and permission changes.
-   Memory creation, update, deletion, and restoration.
-   Import/export.
-   Conflict resolution.
-   Authentication and authorization failures where appropriate.

Avoid recording secrets or unnecessarily duplicating sensitive memory
content in logs.

### Remote access

Remote access is not required for the MVP. If implemented:

-   It must be opt-in.
-   Require authentication.
-   Use secure transport in deployment.
-   Provide explicit network exposure warnings.
-   Enforce the same scope permissions as local access.
-   Never bind publicly by default.

------------------------------------------------------------------------

## 12. Import, export, backup, and portability

Implement versioned JSON import/export.

-   Include a schema/version field.
-   Export memories, entities, relationships, and relevant
    provenance/history according to the user's chosen export options.
-   Validate imports before writing.
-   Support dry-run/preview.
-   Use transactions so failed imports do not leave partial data.
-   Detect ID collisions and define deterministic handling.
-   Never silently overwrite existing data.
-   Preserve scope and provenance.
-   Provide clear import reports and errors.
-   Ensure users can export their data without a proprietary format.

Document how to back up and restore the SQLite database safely.

------------------------------------------------------------------------

## 13. CLI

Provide a CLI entry point named `memora`.

Required commands:

``` bash
memora init
memora serve
memora dashboard
memora status
memora export
memora import
memora doctor
```

Expected behavior:

-   `init`: create the data directory/database and apply migrations.
-   `serve`: start the MCP server using the selected transport.
-   `dashboard`: start the local API and dashboard
    development/production serving mode.
-   `status`: report database, schema, MCP, and search capability
    status.
-   `export`: export data to a chosen path.
-   `import`: validate and import a supported export.
-   `doctor`: check configuration, database integrity, migrations, FTS
    availability/index health, and optional vector backend health.

Commands must have `--help`, sensible exit codes, actionable errors, and
safe defaults.

------------------------------------------------------------------------

## 14. Configuration

Use environment variables and/or a validated configuration file. Provide
`.env.example` with documented non-secret defaults.

At minimum configure:

-   Data directory.
-   SQLite database path.
-   Log level.
-   MCP transport.
-   HTTP host and port.
-   Optional authentication settings for HTTP.
-   CORS allowed origins.
-   Optional vector backend and embedding configuration.
-   Retention/maintenance settings.

Do not commit `.env`, databases, local secrets, virtual environments,
`node_modules`, or build output.

Suggested `.gitignore` entries:

``` gitignore
.venv/
__pycache__/
*.py[cod]
.env
*.db
*.sqlite
*.sqlite3
node_modules/
dashboard/dist/
.pytest_cache/
.mypy_cache/
.ruff_cache/
.coverage
htmlcov/
.DS_Store
```

------------------------------------------------------------------------

## 15. Testing and quality gates

Tests are mandatory. Use temporary databases and isolated test data.
Tests must not depend on a developer's real memory database.

### Unit tests

Cover:

-   Validation and domain models.
-   Memory CRUD and versioning.
-   Scope and permission checks.
-   FTS indexing and reindexing.
-   Ranking and filtering.
-   Graph traversal.
-   Duplicate/conflict candidate detection.
-   Expiration and lifecycle behavior.
-   Import/export validation.
-   Audit event creation.

### Integration tests

Cover:

-   SQLite migrations from a fresh database.
-   Repository/service interactions.
-   API routes against a temporary database.
-   MCP tools invoking the real service layer.
-   FTS consistency after create/update/delete.
-   Vector backend disabled and enabled paths, if supported.

### Security tests

Verify:

-   Unauthorized agents cannot read, modify, delete, or export
    inaccessible scopes.
-   Search and graph traversal do not leak inaccessible records.
-   API and MCP enforce equivalent permissions.
-   HTTP is not exposed by default.
-   Invalid or missing identity is rejected where required.
-   Deletion removes data from all active retrieval paths.
-   Dashboard rendering safely handles untrusted content.

### Acceptance scenario

Create an automated end-to-end test that:

1.  Initializes a fresh Memora database.
2.  Registers two agents with different permissions.
3.  Agent A saves a personal memory and a project memory.
4.  Agent B searches and receives only the memory it is authorized to
    access.
5.  Agent A updates a memory and the prior version is retained.
6.  A related entity and graph relationship are created and retrieved.
7.  A duplicate/conflict candidate is detected without automatic
    destructive merging.
8.  A memory is exported and imported into a second temporary database.
9.  A memory is forgotten and can no longer be retrieved through
    keyword, graph, or optional vector search.
10. Audit history contains the relevant operations.

### Quality gates

Before declaring a phase complete, run the relevant checks:

``` bash
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

For the dashboard, run its configured lint, type-check, and test
commands, plus a production build.

Do not claim tests passed unless they were actually executed. Report
skipped tests and environmental limitations explicitly.

------------------------------------------------------------------------

## 16. Documentation

Create and maintain:

-   `README.md`: product overview, features, installation, quick start,
    screenshots when available, limitations, and links to docs.
-   `docs/architecture.md`: component boundaries and data flow.
-   `docs/configuration.md`: all configuration options and defaults.
-   `docs/mcp-integration.md`: MCP client setup examples and tool
    descriptions.
-   `docs/security.md`: threat model, scope model, local/remote
    behavior, and privacy guarantees.
-   `docs/data-model.md`: tables, relationships, indexes, and migration
    policy.
-   `docs/development.md`: setup, tests, linting, and contribution
    workflow.
-   `LICENSE`: Apache License 2.0 text.
-   `.env.example`: safe documented defaults.

Do not claim a feature is supported in the README until it is
implemented and tested.

------------------------------------------------------------------------

## 17. CI

Set up GitHub Actions to:

-   Install supported Python.
-   Install dependencies using `uv`.
-   Run lint and formatting checks.
-   Run backend tests.
-   Install dashboard dependencies.
-   Run frontend lint/type-check/tests.
-   Build the dashboard.
-   Optionally test supported operating systems and Python versions as
    the project matures.

Keep CI deterministic and do not require secrets for the default test
suite.

------------------------------------------------------------------------

## 18. Implementation phases

Build in phases. Each phase must end with working code, tests, and a
concise implementation report.

### Phase 1 --- Repository and backend foundation

-   Create `pyproject.toml` and configure `uv`.
-   Create package structure and CLI entry point.
-   Implement configuration and logging.
-   Implement SQLite connection management and migrations.
-   Create initial schema and health/status command.
-   Add tests for initialization and migrations.

**Exit criteria:** a fresh checkout can install, initialize a database,
report status, and pass foundational tests.

### Phase 2 --- Memory core

-   Implement models, repositories, and memory service.
-   Implement create/read/update/delete/forget.
-   Add version history, provenance, scopes, and audit events.
-   Add FTS5 indexing and search.
-   Add CRUD and permission tests.

**Exit criteria:** memory operations persist correctly and keyword
retrieval reflects changes and deletion.

### Phase 3 --- Graph, lifecycle, and conflicts

-   Implement entities and relationships.
-   Implement graph traversal.
-   Implement expiration, archive, supersede, and temporal validity.
-   Implement deterministic duplicate/conflict candidate detection and
    explicit resolution.
-   Add comprehensive tests.

**Exit criteria:** graph and lifecycle operations work against real
stored data; conflict candidates never trigger silent data loss.

### Phase 4 --- MCP integration

-   Implement FastMCP server and required tools.
-   Add resources/prompts where useful.
-   Implement STDIO transport and optional Streamable HTTP.
-   Add identity/permission enforcement.
-   Test tools through an MCP client or framework-supported test
    harness.

**Exit criteria:** an MCP-compatible client can save, search, retrieve,
update, and forget memories through the server.

### Phase 5 --- Retrieval and context

-   Implement deterministic ranking.
-   Implement hybrid retrieval across available keyword and graph
    signals.
-   Add optional vector backend behind an interface.
-   Implement context assembly and token/character budgets.
-   Add provenance and retrieval explanation metadata.
-   Test vector-disabled behavior.

**Exit criteria:** context retrieval is useful, permission-safe,
explainable, and works without embeddings.

### Phase 6 --- Management API

-   Implement FastAPI routes using shared services.
-   Add validation, pagination, error handling, and local-only defaults.
-   Add import/export and API security tests.

**Exit criteria:** all dashboard operations can be performed through
tested local API endpoints.

### Phase 7 --- Dashboard

-   Implement all required pages and real API integration.
-   Add accessible loading, empty, success, and error states.
-   Implement memory inspection/editing/deletion, graph, timeline,
    agents, conflicts, and settings.
-   Add frontend tests and production build.

**Exit criteria:** dashboard is functional against a real local database
and contains no fake production data or dead controls.

### Phase 8 --- Hardening and release readiness

-   Complete acceptance and security tests.
-   Add CLI doctor and maintenance checks.
-   Complete documentation and MCP setup examples.
-   Configure CI.
-   Review data deletion, backup, restore, and import/export.
-   Verify clean installation from a fresh checkout.

**Exit criteria:** a new developer can install, initialize, run, connect
an MCP client, use the dashboard, test, export, and restore Memora by
following the documentation.

------------------------------------------------------------------------

## 19. MVP completion checklist

The MVP is complete only when all applicable items below are implemented
and verified.

-   [ ] Python package installs cleanly with `uv`.
-   [ ] Fresh database initialization and migrations work.
-   [ ] SQLite is the authoritative source of truth.
-   [ ] Memory CRUD and forget operations work.
-   [ ] Personal, project, and session scopes are enforced.
-   [ ] Provenance and version history are retained.
-   [ ] FTS5 keyword search works and can be rebuilt.
-   [ ] Entity and relationship graph works.
-   [ ] Deterministic duplicate/conflict candidates are available.
-   [ ] Conflict resolution is explicit and auditable.
-   [ ] Lifecycle and temporal fields are supported.
-   [ ] MCP tools are usable by a compatible client.
-   [ ] STDIO transport does not corrupt stdout with logs.
-   [ ] Local API is loopback-only by default.
-   [ ] Permissions are enforced consistently across MCP, API, search,
    graph, and export.
-   [ ] Optional semantic search can be disabled without breaking core
    functionality.
-   [ ] Context assembly returns provenance and clear truncation
    information.
-   [ ] Dashboard pages use real data and work.
-   [ ] Import/export is versioned and validated.
-   [ ] Forgetting removes a memory from all active retrieval paths.
-   [ ] Security, unit, integration, and acceptance tests pass.
-   [ ] README and technical documentation match actual behavior.
-   [ ] CI runs without requiring secrets or cloud services.

------------------------------------------------------------------------

## 20. Instructions to the coding agent

You are implementing Memora in the current repository. Treat this
`BUILD.md` as the authoritative specification.

### First actions

1.  Inspect the current repository and identify existing files.
2.  Read this entire document before editing.
3.  Report a short implementation plan and any genuine specification
    conflicts.
4.  Create `pyproject.toml` first, configure the package, dependencies,
    scripts, and development tools.
5.  Ensure the project works with the existing `.venv` or document the
    exact `uv` commands needed to synchronize it.
6.  Begin Phase 1 and implement actual working code.

### Working rules

-   Do not merely describe code; create and edit files in the
    repository.
-   Work in small, coherent phases.
-   Do not skip tests to move faster.
-   Do not use fake implementations, hard-coded success responses, or
    placeholder data.
-   Do not add external services as mandatory dependencies.
-   Do not introduce an LLM dependency into the deterministic core.
-   Do not silently change the architecture or remove requirements.
-   If a requirement is ambiguous, choose the safest minimal
    implementation and document the assumption; ask before a major
    architectural change.
-   Keep dependencies minimal and justify additions.
-   Use type hints and clear module boundaries.
-   Handle errors explicitly; do not swallow exceptions.
-   Never log secrets or full sensitive memory content unnecessarily.
-   Do not mark a phase complete until its exit criteria and tests pass.
-   Keep this document and the README synchronized with actual
    implementation status.
-   Do not claim a test, feature, or security property was verified
    unless you actually verified it.

### Required phase report

At the end of each phase, report:

1.  What was implemented.
2.  Important files created or changed.
3.  Commands executed.
4.  Tests and checks that passed.
5.  Tests that failed or were not run, with reasons.
6.  Known limitations.
7.  The next phase to implement.

Start with **Phase 1 --- Repository and backend foundation**. Do not
attempt to generate the whole application in one unverified batch.
