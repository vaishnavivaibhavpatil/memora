"""Authorized versioned JSON export and atomic import services."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from memora.database.connection import Database
from memora.models.entity import Entity
from memora.models.memory import (
    Memory,
    MemorySource,
    MemoryStatus,
    MemoryVersion,
    PermissionOperation,
    Scope,
    utc_now,
    utc_timestamp,
)
from memora.models.relationship import NodeType, Relationship
from memora.repositories.agents import AgentRepository
from memora.repositories.entities import entity_from_row
from memora.repositories.memories import _memory_from_row
from memora.repositories.permissions import (
    canonicalize_name,
    content_hash,
    format_timestamp,
    has_permission,
    insert_audit_event,
    json_dumps,
    permission_params,
    permission_predicate,
    require_permission,
    utc_now_str,
)
from memora.repositories.relationships import _relationship_from_row

EXPORT_SCHEMA_VERSION = "1.0"
SUPPORTED_IMPORT_SCHEMA_VERSIONS = frozenset({EXPORT_SCHEMA_VERSION})


class CollisionStrategy(StrEnum):
    SKIP = "skip"
    FAIL = "fail"


class ImportCollisionError(ValueError):
    """Raised when import encounters a collision under collision_strategy='fail'."""


class ImportOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dry_run: bool = False
    collision_strategy: CollisionStrategy = CollisionStrategy.SKIP


class ImportItemOutcome(BaseModel):
    item_type: Literal["memory", "entity", "relationship"]
    item_id: UUID
    action: Literal["create", "skip", "collision"]
    reason: str | None = None


class ImportReport(BaseModel):
    schema_version: str
    dry_run: bool
    collision_strategy: CollisionStrategy
    memories_created: int = 0
    memories_skipped: int = 0
    entities_created: int = 0
    entities_skipped: int = 0
    relationships_created: int = 0
    relationships_skipped: int = 0
    collisions: list[ImportItemOutcome] = Field(default_factory=list)
    items: list[ImportItemOutcome] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ExportOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: Scope | None = None
    scope_id: str | None = Field(default=None, min_length=1, max_length=256)
    project_id: str | None = Field(default=None, min_length=1, max_length=256)
    include_archived: bool = False
    include_superseded: bool = False
    include_entities: bool = True
    include_relationships: bool = True
    include_history: bool = False

    @field_validator("scope_id", "project_id")
    @classmethod
    def strip_optional_filter(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("filter value must not be blank")
        return stripped


class ExportMemoryRecord(BaseModel):
    memory: Memory
    sources: list[MemorySource] = Field(default_factory=list)
    versions: list[MemoryVersion] = Field(default_factory=list)


class ExportBundle(BaseModel):
    schema_version: str = EXPORT_SCHEMA_VERSION
    exported_at: datetime
    exported_by_agent_id: UUID
    memories: list[ExportMemoryRecord]
    entities: list[Entity] = Field(default_factory=list)
    relationships: list[Relationship] = Field(default_factory=list)

    @field_validator("exported_at")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        return utc_timestamp(value)


class ExportService:
    """Export only records for which the caller holds both READ and EXPORT permissions."""

    def __init__(self, database: Database) -> None:
        self.database = database
        self.agents = AgentRepository(database)

    def export_authorized(
        self,
        credential: str,
        options: ExportOptions | None = None,
    ) -> ExportBundle:
        agent = self.agents.resolve_identity(credential)
        opts = options or ExportOptions()
        allowed_statuses = [MemoryStatus.ACTIVE.value]
        if opts.include_archived:
            allowed_statuses.append(MemoryStatus.ARCHIVED.value)
        if opts.include_superseded:
            allowed_statuses.append(MemoryStatus.SUPERSEDED.value)

        mem_where = [
            f"m.status IN ({', '.join('?' for _ in allowed_statuses)})",
            permission_predicate("m", PermissionOperation.READ),
            permission_predicate("m", PermissionOperation.EXPORT),
        ]
        mem_params: list[Any] = [
            *allowed_statuses,
            *permission_params(agent.id),
            *permission_params(agent.id),
        ]
        if opts.scope is not None:
            mem_where.append("m.scope = ?")
            mem_params.append(opts.scope.value)
        if opts.scope_id is not None:
            mem_where.append("m.scope_id = ?")
            mem_params.append(opts.scope_id)
        if opts.project_id is not None:
            mem_where.append("m.project_id = ?")
            mem_params.append(opts.project_id)

        exported_at = utc_now()
        now_str = utc_now_str()

        with self.database.transaction() as connection:
            mem_rows = connection.execute(
                f"SELECT m.* FROM memories AS m WHERE {' AND '.join(mem_where)} "
                "ORDER BY m.created_at ASC, m.id ASC",
                mem_params,
            ).fetchall()

            memory_records: list[ExportMemoryRecord] = []
            exported_memory_ids: set[str] = set()
            for row in mem_rows:
                memory = _memory_from_row(row)
                mid = str(memory.id)
                exported_memory_ids.add(mid)
                sources: list[MemorySource] = []
                versions: list[MemoryVersion] = []
                if opts.include_history:
                    src_rows = connection.execute(
                        "SELECT * FROM memory_sources WHERE memory_id = ? ORDER BY created_at ASC",
                        (mid,),
                    ).fetchall()
                    sources = [
                        MemorySource.model_validate(
                            {
                                "id": s["id"],
                                "memory_id": s["memory_id"],
                                "source_type": s["source_type"],
                                "source_name": s["source_name"],
                                "source_reference": s["source_reference"],
                                "imported_at": s["imported_at"],
                                "metadata": json.loads(s["metadata"]),
                                "created_at": s["created_at"],
                            }
                        )
                        for s in src_rows
                    ]
                    ver_rows = connection.execute(
                        "SELECT * FROM memory_versions WHERE memory_id = ? ORDER BY version ASC",
                        (mid,),
                    ).fetchall()
                    versions = [
                        MemoryVersion.model_validate(
                            {
                                "id": v["id"],
                                "memory_id": v["memory_id"],
                                "version": v["version"],
                                "snapshot": json.loads(v["snapshot_json"]),
                                "changed_by_agent_id": v["changed_by_agent_id"],
                                "changed_at": v["changed_at"],
                                "changed_fields": json.loads(v["changed_fields"]),
                                "change_reason": v["change_reason"],
                            }
                        )
                        for v in ver_rows
                    ]
                memory_records.append(
                    ExportMemoryRecord(memory=memory, sources=sources, versions=versions)
                )

            entities: list[Entity] = []
            exported_entity_ids: set[str] = set()
            if opts.include_entities:
                ent_where = [
                    permission_predicate("e", PermissionOperation.READ),
                    permission_predicate("e", PermissionOperation.EXPORT),
                ]
                ent_params: list[Any] = [
                    *permission_params(agent.id),
                    *permission_params(agent.id),
                ]
                if opts.scope is not None:
                    ent_where.append("e.scope = ?")
                    ent_params.append(opts.scope.value)
                if opts.scope_id is not None:
                    ent_where.append("e.scope_id = ?")
                    ent_params.append(opts.scope_id)
                if opts.project_id is not None:
                    ent_where.append("e.project_id = ?")
                    ent_params.append(opts.project_id)
                ent_rows = connection.execute(
                    f"SELECT e.* FROM entities AS e WHERE {' AND '.join(ent_where)} "
                    "ORDER BY e.canonical_name ASC, e.id ASC",
                    ent_params,
                ).fetchall()
                for row in ent_rows:
                    entity = entity_from_row(row)
                    entities.append(entity)
                    exported_entity_ids.add(str(entity.id))

            relationships: list[Relationship] = []
            if opts.include_relationships:
                rel_rows = connection.execute(
                    "SELECT * FROM relationships ORDER BY created_at ASC, id ASC"
                ).fetchall()
                for row in rel_rows:
                    rel = _relationship_from_row(row)
                    if not _endpoint_exported(
                        rel.source_type,
                        str(rel.source_id),
                        exported_memory_ids,
                        exported_entity_ids,
                    ) or not _endpoint_exported(
                        rel.target_type,
                        str(rel.target_id),
                        exported_memory_ids,
                        exported_entity_ids,
                    ):
                        continue
                    # Double-check READ+EXPORT on both endpoint scopes defensively.
                    src_scope = _node_scope(connection, rel.source_type, str(rel.source_id))
                    dst_scope = _node_scope(connection, rel.target_type, str(rel.target_id))
                    if (
                        src_scope is None
                        or dst_scope is None
                        or not has_permission(
                            connection, agent.id, PermissionOperation.READ, *src_scope
                        )
                        or not has_permission(
                            connection, agent.id, PermissionOperation.EXPORT, *src_scope
                        )
                        or not has_permission(
                            connection, agent.id, PermissionOperation.READ, *dst_scope
                        )
                        or not has_permission(
                            connection, agent.id, PermissionOperation.EXPORT, *dst_scope
                        )
                    ):
                        continue
                    relationships.append(rel)

            insert_audit_event(
                connection,
                "memory.exported",
                agent.id,
                {
                    "schema_version": EXPORT_SCHEMA_VERSION,
                    "scope": opts.scope.value if opts.scope else None,
                    "scope_id": opts.scope_id,
                    "project_id": opts.project_id,
                    "memory_count": len(memory_records),
                    "entity_count": len(entities),
                    "relationship_count": len(relationships),
                    "include_history": opts.include_history,
                },
                now_str,
            )

        return ExportBundle(
            exported_at=exported_at,
            exported_by_agent_id=agent.id,
            memories=memory_records,
            entities=entities,
            relationships=relationships,
        )


def _endpoint_exported(
    node_type: NodeType,
    node_id: str,
    memory_ids: set[str],
    entity_ids: set[str],
) -> bool:
    if node_type == NodeType.MEMORY:
        return node_id in memory_ids
    return node_id in entity_ids


def _node_scope(
    connection: Any,
    node_type: NodeType,
    node_id: str,
) -> tuple[Scope, str] | None:
    table = "entities" if node_type == NodeType.ENTITY else "memories"
    row = connection.execute(
        f"SELECT scope, scope_id FROM {table} WHERE id = ?", (node_id,)
    ).fetchone()
    if row is None:
        return None
    return Scope(row["scope"]), str(row["scope_id"])


def parse_import_bundle(payload: ExportBundle | dict[str, Any] | str) -> ExportBundle:
    """Parse and strictly validate a versioned JSON import payload before touching SQLite."""
    if isinstance(payload, ExportBundle):
        bundle = payload
    else:
        raw: Any = payload
        if isinstance(payload, str):
            try:
                raw = json.loads(payload)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid import JSON: {exc.msg}") from exc
        if not isinstance(raw, dict):
            raise ValueError("Import payload must be a JSON object")
        version = raw.get("schema_version")
        if version not in SUPPORTED_IMPORT_SCHEMA_VERSIONS:
            supported = ", ".join(sorted(SUPPORTED_IMPORT_SCHEMA_VERSIONS))
            raise ValueError(
                f"Unsupported import schema_version '{version}'. Supported versions: {supported}"
            )
        try:
            bundle = ExportBundle.model_validate(raw)
        except ValidationError as exc:
            raise ValueError(f"Import payload validation failed: {exc}") from exc

    if bundle.schema_version not in SUPPORTED_IMPORT_SCHEMA_VERSIONS:
        supported = ", ".join(sorted(SUPPORTED_IMPORT_SCHEMA_VERSIONS))
        raise ValueError(
            f"Unsupported import schema_version '{bundle.schema_version}'. "
            f"Supported versions: {supported}"
        )
    return bundle


class ImportService:
    """Validate, preview (dry-run), and atomically import versioned JSON bundles."""

    def __init__(self, database: Database) -> None:
        self.database = database
        self.agents = AgentRepository(database)

    def import_bundle(
        self,
        credential: str,
        payload: ExportBundle | dict[str, Any] | str,
        options: ImportOptions | None = None,
    ) -> ImportReport:
        agent = self.agents.resolve_identity(credential)
        opts = options or ImportOptions()
        bundle = parse_import_bundle(payload)
        now_str = utc_now_str()

        report = ImportReport(
            schema_version=bundle.schema_version,
            dry_run=opts.dry_run,
            collision_strategy=opts.collision_strategy,
        )

        # Track in-batch IDs and unique keys deterministically.
        seen_memory_ids: set[str] = set()
        seen_idempotency_keys: set[str] = set()
        seen_entity_ids: set[str] = set()
        seen_entity_keys: set[tuple[str, str, str, str]] = set()
        seen_rel_ids: set[str] = set()
        seen_rel_edges: set[tuple[str, str, str, str, str, int]] = set()

        known_memory_scopes: dict[str, tuple[Scope, str]] = {}
        known_entity_scopes: dict[str, tuple[Scope, str]] = {}
        memories_to_insert: list[ExportMemoryRecord] = []
        entities_to_insert: list[Entity] = []
        rels_to_insert: list[Relationship] = []

        with self.database.transaction() as connection:
            # 1. Validate permissions & detect collisions for memories.
            for record in bundle.memories:
                mem = record.memory
                mid = str(mem.id)
                require_permission(
                    connection, agent.id, PermissionOperation.WRITE, mem.scope, mem.scope_id
                )
                collision_reason = _detect_memory_collision(
                    connection, mem, seen_memory_ids, seen_idempotency_keys
                )
                if collision_reason is not None:
                    outcome = ImportItemOutcome(
                        item_type="memory",
                        item_id=mem.id,
                        action="collision"
                        if opts.collision_strategy == CollisionStrategy.FAIL
                        else "skip",
                        reason=collision_reason,
                    )
                    report.collisions.append(outcome)
                    report.items.append(outcome)
                    report.memories_skipped += 1
                    continue

                seen_memory_ids.add(mid)
                if mem.idempotency_key is not None:
                    seen_idempotency_keys.add(mem.idempotency_key)
                known_memory_scopes[mid] = (mem.scope, mem.scope_id)
                memories_to_insert.append(record)
                report.items.append(
                    ImportItemOutcome(item_type="memory", item_id=mem.id, action="create")
                )
                report.memories_created += 1

            # 2. Validate permissions & detect collisions for entities.
            for entity in bundle.entities:
                eid = str(entity.id)
                require_permission(
                    connection, agent.id, PermissionOperation.WRITE, entity.scope, entity.scope_id
                )
                canonical = canonicalize_name(entity.name)
                etype = canonicalize_name(entity.entity_type)
                unique_key = (entity.scope.value, entity.scope_id, etype, canonical)
                collision_reason = _detect_entity_collision(
                    connection, entity, unique_key, seen_entity_ids, seen_entity_keys
                )
                if collision_reason is not None:
                    outcome = ImportItemOutcome(
                        item_type="entity",
                        item_id=entity.id,
                        action="collision"
                        if opts.collision_strategy == CollisionStrategy.FAIL
                        else "skip",
                        reason=collision_reason,
                    )
                    report.collisions.append(outcome)
                    report.items.append(outcome)
                    report.entities_skipped += 1
                    continue

                seen_entity_ids.add(eid)
                seen_entity_keys.add(unique_key)
                known_entity_scopes[eid] = (entity.scope, entity.scope_id)
                entities_to_insert.append(entity)
                report.items.append(
                    ImportItemOutcome(item_type="entity", item_id=entity.id, action="create")
                )
                report.entities_created += 1

            # 3. Validate permissions, endpoints, & collisions for relationships.
            for rel in bundle.relationships:
                rid = str(rel.id)
                src_scope = (
                    known_memory_scopes.get(str(rel.source_id))
                    if rel.source_type == NodeType.MEMORY
                    else known_entity_scopes.get(str(rel.source_id))
                )
                if src_scope is None:
                    src_scope = _node_scope(connection, rel.source_type, str(rel.source_id))

                dst_scope = (
                    known_memory_scopes.get(str(rel.target_id))
                    if rel.target_type == NodeType.MEMORY
                    else known_entity_scopes.get(str(rel.target_id))
                )
                if dst_scope is None:
                    dst_scope = _node_scope(connection, rel.target_type, str(rel.target_id))

                if src_scope is None or dst_scope is None:
                    outcome = ImportItemOutcome(
                        item_type="relationship",
                        item_id=rel.id,
                        action="skip",
                        reason="One or both relationship endpoints do not exist.",
                    )
                    report.items.append(outcome)
                    report.relationships_skipped += 1
                    report.warnings.append(f"Skipped relationship {rel.id}: missing endpoint(s).")
                    continue

                require_permission(connection, agent.id, PermissionOperation.READ, *src_scope)
                require_permission(connection, agent.id, PermissionOperation.WRITE, *src_scope)
                require_permission(connection, agent.id, PermissionOperation.READ, *dst_scope)
                require_permission(connection, agent.id, PermissionOperation.WRITE, *dst_scope)

                edge_key = _canonical_edge_key(rel)
                collision_reason = _detect_relationship_collision(
                    connection, rid, edge_key, seen_rel_ids, seen_rel_edges
                )
                if collision_reason is not None:
                    outcome = ImportItemOutcome(
                        item_type="relationship",
                        item_id=rel.id,
                        action="collision"
                        if opts.collision_strategy == CollisionStrategy.FAIL
                        else "skip",
                        reason=collision_reason,
                    )
                    report.collisions.append(outcome)
                    report.items.append(outcome)
                    report.relationships_skipped += 1
                    continue

                seen_rel_ids.add(rid)
                seen_rel_edges.add(edge_key)
                rels_to_insert.append(rel)
                report.items.append(
                    ImportItemOutcome(item_type="relationship", item_id=rel.id, action="create")
                )
                report.relationships_created += 1

            if report.collisions and opts.collision_strategy == CollisionStrategy.FAIL:
                raise ImportCollisionError(
                    f"Import aborted due to {len(report.collisions)} collision(s) "
                    "(collision_strategy='fail')."
                )

            if opts.dry_run:
                return report

            # 4. Atomic insert (two-pass for memories so superseded_by pointers resolve cleanly).
            for record in memories_to_insert:
                mem = record.memory
                connection.execute(
                    "INSERT INTO memories "
                    "(id, content, normalized_content_hash, memory_type, scope, scope_id, "
                    "project_id, source_agent_id, source_type, confidence, status, sensitivity, "
                    "valid_from, valid_until, expires_at, created_at, updated_at, metadata, "
                    "subject, predicate, object, idempotency_key, superseded_by_memory_id) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                    "NULL)",
                    (
                        str(mem.id),
                        mem.content,
                        content_hash(mem.content),
                        mem.memory_type,
                        mem.scope.value,
                        mem.scope_id,
                        mem.project_id,
                        str(agent.id),
                        mem.source_type.value,
                        mem.confidence,
                        mem.status.value,
                        mem.sensitivity,
                        format_timestamp(mem.valid_from),
                        format_timestamp(mem.valid_until),
                        format_timestamp(mem.expires_at),
                        format_timestamp(mem.created_at) or now_str,
                        format_timestamp(mem.updated_at) or now_str,
                        json_dumps(mem.metadata),
                        mem.subject,
                        mem.predicate,
                        mem.object,
                        mem.idempotency_key,
                    ),
                )

            # Second pass: restore superseded_by_memory_id when target exists.
            for record in memories_to_insert:
                mem = record.memory
                if mem.superseded_by_memory_id is None:
                    continue
                target_id = str(mem.superseded_by_memory_id)
                exists = connection.execute(
                    "SELECT 1 FROM memories WHERE id = ?", (target_id,)
                ).fetchone()
                if exists is not None:
                    connection.execute(
                        "UPDATE memories SET superseded_by_memory_id = ? WHERE id = ?",
                        (target_id, str(mem.id)),
                    )
                else:
                    report.warnings.append(
                        f"Memory {mem.id}: superseded_by_memory_id {target_id} not present."
                    )

            # Insert provenance sources and version history.
            for record in memories_to_insert:
                mem_id = str(record.memory.id)
                for src in record.sources:
                    connection.execute(
                        "INSERT INTO memory_sources "
                        "(id, memory_id, source_type, source_name, source_reference, imported_at, "
                        "metadata, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            str(src.id),
                            mem_id,
                            src.source_type,
                            src.source_name,
                            src.source_reference,
                            format_timestamp(src.imported_at),
                            json_dumps(src.metadata),
                            format_timestamp(src.created_at) or now_str,
                        ),
                    )
                for ver in record.versions:
                    snap = ver.snapshot
                    connection.execute(
                        "INSERT INTO memory_versions "
                        "(id, memory_id, version, content, memory_type, scope, scope_id, "
                        "confidence, sensitivity, valid_from, valid_until, expires_at, metadata, "
                        "changed_by_agent_id, changed_at, change_reason, snapshot_json, "
                        "changed_fields) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            str(ver.id),
                            mem_id,
                            ver.version,
                            snap.content,
                            snap.memory_type,
                            snap.scope.value,
                            snap.scope_id,
                            snap.confidence,
                            snap.sensitivity,
                            format_timestamp(snap.valid_from),
                            format_timestamp(snap.valid_until),
                            format_timestamp(snap.expires_at),
                            json_dumps(snap.metadata),
                            str(agent.id),
                            format_timestamp(ver.changed_at) or now_str,
                            ver.change_reason,
                            json_dumps(snap.model_dump(mode="json")),
                            json_dumps(ver.changed_fields),
                        ),
                    )

            for entity in entities_to_insert:
                connection.execute(
                    "INSERT INTO entities "
                    "(id, name, entity_type, canonical_name, scope, scope_id, project_id, "
                    "metadata, created_by_agent_id, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        str(entity.id),
                        entity.name,
                        canonicalize_name(entity.entity_type),
                        canonicalize_name(entity.name),
                        entity.scope.value,
                        entity.scope_id,
                        entity.project_id,
                        json_dumps(entity.metadata),
                        str(agent.id),
                        format_timestamp(entity.created_at) or now_str,
                        format_timestamp(entity.updated_at) or now_str,
                    ),
                )

            for rel in rels_to_insert:
                src_type, src_id, dst_type, dst_id, rel_type, directed = _canonical_edge_key(rel)
                connection.execute(
                    "INSERT INTO relationships "
                    "(id, source_type, source_id, target_type, target_id, relationship_type, "
                    "directed, metadata, created_by_agent_id, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        str(rel.id),
                        src_type,
                        src_id,
                        dst_type,
                        dst_id,
                        rel_type,
                        directed,
                        json_dumps(rel.metadata),
                        str(agent.id),
                        format_timestamp(rel.created_at) or now_str,
                        format_timestamp(rel.updated_at) or now_str,
                    ),
                )

            # Audit event without logging any raw memory content.
            insert_audit_event(
                connection,
                "memory.imported",
                agent.id,
                {
                    "schema_version": bundle.schema_version,
                    "collision_strategy": opts.collision_strategy.value,
                    "memories_created": report.memories_created,
                    "memories_skipped": report.memories_skipped,
                    "entities_created": report.entities_created,
                    "entities_skipped": report.entities_skipped,
                    "relationships_created": report.relationships_created,
                    "relationships_skipped": report.relationships_skipped,
                    "collision_count": len(report.collisions),
                },
                now_str,
            )

        return report


def _canonical_edge_key(rel: Relationship) -> tuple[str, str, str, str, str, int]:
    src_type = rel.source_type.value
    src_id = str(rel.source_id)
    dst_type = rel.target_type.value
    dst_id = str(rel.target_id)
    rel_type = rel.relationship_type.strip()
    directed = int(rel.directed)
    if not rel.directed and (dst_type, dst_id) < (src_type, src_id):
        return (dst_type, dst_id, src_type, src_id, rel_type, directed)
    return (src_type, src_id, dst_type, dst_id, rel_type, directed)


def _detect_memory_collision(
    connection: sqlite3.Connection,
    memory: Memory,
    seen_ids: set[str],
    seen_idempotency_keys: set[str],
) -> str | None:
    mid = str(memory.id)
    if mid in seen_ids:
        return "Duplicate memory ID within import bundle."
    existing = connection.execute("SELECT 1 FROM memories WHERE id = ?", (mid,)).fetchone()
    if existing is not None:
        return "Memory ID already exists in database."
    if memory.idempotency_key is not None:
        if memory.idempotency_key in seen_idempotency_keys:
            return "Duplicate idempotency_key within import bundle."
        existing_key = connection.execute(
            "SELECT 1 FROM memories WHERE idempotency_key = ?", (memory.idempotency_key,)
        ).fetchone()
        if existing_key is not None:
            return "idempotency_key already exists in database."
    return None


def _detect_entity_collision(
    connection: sqlite3.Connection,
    entity: Entity,
    unique_key: tuple[str, str, str, str],
    seen_ids: set[str],
    seen_keys: set[tuple[str, str, str, str]],
) -> str | None:
    eid = str(entity.id)
    if eid in seen_ids:
        return "Duplicate entity ID within import bundle."
    existing = connection.execute("SELECT 1 FROM entities WHERE id = ?", (eid,)).fetchone()
    if existing is not None:
        return "Entity ID already exists in database."
    if unique_key in seen_keys:
        return "Duplicate canonical entity within import bundle."
    existing_key = connection.execute(
        "SELECT 1 FROM entities WHERE scope = ? AND scope_id = ? "
        "AND entity_type = ? AND canonical_name = ?",
        unique_key,
    ).fetchone()
    if existing_key is not None:
        return "Entity with same scope, type, and canonical name already exists."
    return None


def _detect_relationship_collision(
    connection: sqlite3.Connection,
    rel_id: str,
    edge_key: tuple[str, str, str, str, str, int],
    seen_ids: set[str],
    seen_edges: set[tuple[str, str, str, str, str, int]],
) -> str | None:
    if rel_id in seen_ids:
        return "Duplicate relationship ID within import bundle."
    existing = connection.execute("SELECT 1 FROM relationships WHERE id = ?", (rel_id,)).fetchone()
    if existing is not None:
        return "Relationship ID already exists in database."
    if edge_key in seen_edges:
        return "Duplicate relationship edge within import bundle."
    existing_edge = connection.execute(
        "SELECT 1 FROM relationships WHERE source_type = ? AND source_id = ? "
        "AND target_type = ? AND target_id = ? AND relationship_type = ? AND directed = ?",
        edge_key,
    ).fetchone()
    if existing_edge is not None:
        return "Relationship edge already exists in database."
    return None
