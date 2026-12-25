from __future__ import annotations

import uuid
from typing import Literal

from memora.database.connection import Database
from memora.models.entity import Entity, EntityCreate, EntityFilter, EntityPage, EntityUpdate
from memora.models.memory import Memory, Scope
from memora.models.relationship import (
    GraphNodeRef,
    GraphTraversalOptions,
    GraphTraversalResult,
    NodeType,
    Relationship,
    RelationshipCreate,
)
from memora.repositories.agents import AgentRepository
from memora.repositories.entities import EntityRepository
from memora.repositories.relationships import RelationshipRepository


class GraphService:
    """Credential-validated entity CRUD, relationship linking, and scope-safe graph traversal."""

    def __init__(self, database: Database) -> None:
        self.agents = AgentRepository(database)
        self.entities = EntityRepository(database)
        self.relationships = RelationshipRepository(database)

    def create_entity(self, credential: str, data: EntityCreate) -> Entity:
        agent = self.agents.resolve_identity(credential)
        return self.entities.create(data, agent.id)

    def get_or_create_entity(self, credential: str, data: EntityCreate) -> tuple[Entity, bool]:
        agent = self.agents.resolve_identity(credential)
        return self.entities.get_or_create(data, agent.id)

    def get_entity(self, credential: str, entity_id: uuid.UUID) -> Entity:
        agent = self.agents.resolve_identity(credential)
        return self.entities.get(entity_id, agent.id)

    def update_entity(
        self,
        credential: str,
        entity_id: uuid.UUID,
        update: EntityUpdate,
    ) -> Entity:
        agent = self.agents.resolve_identity(credential)
        changes = update.model_dump(exclude_unset=True)
        return self.entities.update(entity_id, changes, agent.id)

    def delete_entity(self, credential: str, entity_id: uuid.UUID) -> None:
        agent = self.agents.resolve_identity(credential)
        self.entities.delete(entity_id, agent.id)

    def list_entities(self, credential: str, filters: EntityFilter | None = None) -> EntityPage:
        agent = self.agents.resolve_identity(credential)
        selected = filters or EntityFilter()
        items, total = self.entities.list_entities(selected, agent.id)
        return EntityPage(items=items, total=total, offset=selected.offset, limit=selected.limit)

    def link_nodes(self, credential: str, data: RelationshipCreate) -> tuple[Relationship, bool]:
        agent = self.agents.resolve_identity(credential)
        return self.relationships.create(data, agent.id)

    def get_relationship(self, credential: str, relationship_id: uuid.UUID) -> Relationship:
        agent = self.agents.resolve_identity(credential)
        return self.relationships.get(relationship_id, agent.id)

    def unlink_nodes(self, credential: str, relationship_id: uuid.UUID) -> None:
        agent = self.agents.resolve_identity(credential)
        self.relationships.delete(relationship_id, agent.id)

    def list_relationships(
        self,
        credential: str,
        node_type: NodeType,
        node_id: uuid.UUID,
        *,
        relationship_types: list[str] | None = None,
        entity_types: list[str] | None = None,
        scope: Scope | None = None,
        scope_id: str | None = None,
        project_id: str | None = None,
        direction: Literal["outgoing", "incoming", "both"] = "both",
    ) -> list[Relationship]:
        agent = self.agents.resolve_identity(credential)
        return self.relationships.list_for_node(
            node_type,
            node_id,
            agent.id,
            relationship_types=relationship_types,
            entity_types=entity_types,
            scope=scope,
            scope_id=scope_id,
            project_id=project_id,
            direction=direction,
        )

    def traverse(
        self,
        credential: str,
        root: GraphNodeRef,
        options: GraphTraversalOptions | None = None,
    ) -> GraphTraversalResult:
        agent = self.agents.resolve_identity(credential)
        selected = options or GraphTraversalOptions()
        return self.relationships.traverse(root, agent.id, selected)

    def get_related_memories(
        self,
        credential: str,
        root: GraphNodeRef,
        options: GraphTraversalOptions | None = None,
    ) -> list[Memory]:
        result = self.traverse(credential, root, options)
        return [node.memory for node in result.nodes if node.memory is not None and node.depth > 0]
