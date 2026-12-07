"""The PostgreSQL graph store: entities and relationships as tables."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from albert.classifier import ExtractedEntity, ExtractedRelationship
from albert.graph_store import GraphEntity, StoredRelationship, canonical_name
from albert.models import Entity, Relationship
from albert.schemas import RelationshipRead
from albert.scope import in_workspace


def upsert_entity(
    session: Session,
    *,
    organization_id: UUID,
    workspace_id: UUID | None,
    entity: ExtractedEntity,
) -> Entity:
    canonical = canonical_name(entity.name)
    existing = session.scalar(
        select(Entity).where(
            Entity.organization_id == organization_id,
            Entity.workspace_id == workspace_id,
            Entity.canonical_name == canonical,
        )
    )
    if existing is not None:
        _refine_entity(existing, entity)
        return existing
    record = Entity(
        organization_id=organization_id,
        workspace_id=workspace_id,
        canonical_name=canonical,
        display_name=entity.name,
        entity_type=entity.entity_type,
        description=entity.description,
        confidence=entity.confidence,
    )
    try:
        with session.begin_nested():
            session.add(record)
            session.flush()
        return record
    except IntegrityError:
        existing = session.scalar(
            select(Entity).where(
                Entity.organization_id == organization_id,
                Entity.workspace_id == workspace_id,
                Entity.canonical_name == canonical,
            )
        )
        if existing is None:
            raise
        _refine_entity(existing, entity)
        return existing


def _refine_entity(existing: Entity, entity: ExtractedEntity) -> None:
    """Fold a repeat sighting into the entity it names.

    The name is the identity; the type is an attribute. A specific type replaces
    the placeholder "concept", otherwise the first sighting's type stands so the
    graph does not flip between "system" and "product" with the model's mood.
    """
    if existing.entity_type == "concept" and entity.entity_type != "concept":
        existing.entity_type = entity.entity_type
    if entity.description and not existing.description:
        existing.description = entity.description
    existing.confidence = max(existing.confidence, entity.confidence)


def add_relationship(
    session: Session,
    *,
    organization_id: UUID,
    workspace_id: UUID | None,
    extracted: ExtractedRelationship,
    source_memory_id: UUID | None,
    sensitivity: str,
    valid_from: datetime,
    valid_until: datetime | None = None,
    metadata: dict | None = None,
) -> tuple[Relationship, bool]:
    """Create or reuse an open edge; returns (relationship, created)."""
    source = upsert_entity(
        session,
        organization_id=organization_id,
        workspace_id=workspace_id,
        entity=extracted.source,
    )
    target = upsert_entity(
        session,
        organization_id=organization_id,
        workspace_id=workspace_id,
        entity=extracted.target,
    )
    existing = session.scalar(
        select(Relationship).where(
            Relationship.organization_id == organization_id,
            Relationship.workspace_id == workspace_id,
            Relationship.source_entity_id == source.id,
            Relationship.target_entity_id == target.id,
            Relationship.relation_type == extracted.relation_type,
            Relationship.sensitivity == sensitivity,
            Relationship.source_memory_id == source_memory_id,
            Relationship.valid_until.is_(None),
        )
    )
    if existing is not None:
        existing.confidence = max(existing.confidence, extracted.confidence)
        return existing, False
    relationship = Relationship(
        organization_id=organization_id,
        workspace_id=workspace_id,
        source_entity_id=source.id,
        target_entity_id=target.id,
        relation_type=extracted.relation_type,
        sensitivity=sensitivity,
        source_memory_id=source_memory_id,
        confidence=extracted.confidence,
        valid_from=valid_from,
        valid_until=valid_until,
        metadata_=metadata or {},
    )
    session.add(relationship)
    session.flush()
    return relationship, True


def query_relationships(
    session: Session,
    *,
    organization_id: UUID,
    workspace_id: UUID | None,
    query: str,
    temporal_as_of: datetime | None,
    limit: int,
    sensitivities: list[str],
) -> list[RelationshipRead]:
    source = aliased(Entity)
    target = aliased(Entity)
    when = temporal_as_of or datetime.now(UTC)
    conditions = [
        Relationship.organization_id == organization_id,
        Relationship.sensitivity.in_(sensitivities),
        Relationship.valid_from <= when,
        or_(Relationship.valid_until.is_(None), Relationship.valid_until > when),
    ]
    conditions.append(in_workspace(Relationship.workspace_id, workspace_id))
    statement = (
        select(Relationship, source, target)
        .join(source, Relationship.source_entity_id == source.id)
        .join(target, Relationship.target_entity_id == target.id)
        .where(*conditions)
    )
    terms = [term for term in re.findall(r"[\w.-]+", query.casefold()) if len(term) > 1]
    if not terms:
        return []
    clauses = []
    for term in terms[:10]:
        pattern = f"%{term}%"
        clauses.extend(
            [
                source.canonical_name.ilike(pattern),
                target.canonical_name.ilike(pattern),
                Relationship.relation_type.ilike(pattern),
            ]
        )
    statement = statement.where(or_(*clauses))
    rows = session.execute(statement.order_by(Relationship.confidence.desc()).limit(limit)).all()
    return [
        RelationshipRead(
            id=relationship.id,
            source_entity_id=source_entity.id,
            source_name=source_entity.display_name,
            source_type=source_entity.entity_type,
            relation_type=relationship.relation_type,
            sensitivity=relationship.sensitivity,
            target_entity_id=target_entity.id,
            target_name=target_entity.display_name,
            target_type=target_entity.entity_type,
            source_memory_id=relationship.source_memory_id,
            confidence=relationship.confidence,
            valid_from=relationship.valid_from,
            valid_until=relationship.valid_until,
        )
        for relationship, source_entity, target_entity in rows
    ]


def subgraph(
    session: Session,
    *,
    organization_id: UUID,
    workspace_id: UUID | None,
    entity_id: UUID,
    hops: int,
    temporal_as_of: datetime | None,
    limit: int,
    sensitivities: list[str],
) -> list[RelationshipRead]:
    frontier = {entity_id}
    seen_entities = {entity_id}
    seen_relationships: set[UUID] = set()
    results: list[RelationshipRead] = []
    when = temporal_as_of or datetime.now(UTC)
    source = aliased(Entity)
    target = aliased(Entity)
    for _ in range(hops):
        if not frontier or len(results) >= limit:
            break
        rows = session.execute(
            select(Relationship, source, target)
            .join(source, Relationship.source_entity_id == source.id)
            .join(target, Relationship.target_entity_id == target.id)
            .where(
                Relationship.organization_id == organization_id,
                in_workspace(Relationship.workspace_id, workspace_id),
                Relationship.sensitivity.in_(sensitivities),
                Relationship.valid_from <= when,
                or_(Relationship.valid_until.is_(None), Relationship.valid_until > when),
                or_(
                    Relationship.source_entity_id.in_(frontier),
                    Relationship.target_entity_id.in_(frontier),
                ),
            )
            .limit(limit - len(results))
        ).all()
        next_frontier: set[UUID] = set()
        for relationship, source_entity, target_entity in rows:
            if relationship.id in seen_relationships:
                continue
            seen_relationships.add(relationship.id)
            results.append(
                RelationshipRead(
                    id=relationship.id,
                    source_entity_id=source_entity.id,
                    source_name=source_entity.display_name,
                    source_type=source_entity.entity_type,
                    relation_type=relationship.relation_type,
                    sensitivity=relationship.sensitivity,
                    target_entity_id=target_entity.id,
                    target_name=target_entity.display_name,
                    target_type=target_entity.entity_type,
                    source_memory_id=relationship.source_memory_id,
                    confidence=relationship.confidence,
                    valid_from=relationship.valid_from,
                    valid_until=relationship.valid_until,
                )
            )
            next_frontier.update((source_entity.id, target_entity.id))
        frontier = next_frontier - seen_entities
        seen_entities.update(next_frontier)
    return results


def _entity(entity: Entity) -> GraphEntity:
    return GraphEntity(
        id=entity.id,
        organization_id=entity.organization_id,
        workspace_id=entity.workspace_id,
        name=entity.display_name,
        entity_type=entity.entity_type,
        description=entity.description or "",
        confidence=entity.confidence,
    )


def _stored(relationship: Relationship) -> StoredRelationship:
    return StoredRelationship(
        id=relationship.id,
        organization_id=relationship.organization_id,
        workspace_id=relationship.workspace_id,
        source=_entity(relationship.source),
        target=_entity(relationship.target),
        relation_type=relationship.relation_type,
        sensitivity=relationship.sensitivity,
        source_memory_id=relationship.source_memory_id,
        confidence=relationship.confidence,
        valid_from=relationship.valid_from,
        valid_until=relationship.valid_until,
        metadata=dict(relationship.metadata_ or {}),
    )


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


class PostgresGraphStore:
    """`GraphStore` over Albert's own tables; writes join the caller's transaction."""

    name = "postgres"

    def add_relationship(
        self,
        session: Session,
        *,
        organization_id: UUID,
        workspace_id: UUID | None,
        extracted: ExtractedRelationship,
        source_memory_id: UUID | None,
        sensitivity: str,
        valid_from: datetime,
        valid_until: datetime | None = None,
        metadata: dict | None = None,
    ) -> tuple[StoredRelationship, bool]:
        relationship, created = add_relationship(
            session,
            organization_id=organization_id,
            workspace_id=workspace_id,
            extracted=extracted,
            source_memory_id=source_memory_id,
            sensitivity=sensitivity,
            valid_from=valid_from,
            valid_until=valid_until,
            metadata=metadata,
        )
        return _stored(relationship), created

    def _memory_edges(
        self, session: Session, organization_id: UUID, memory_id: UUID, extracted_only: bool
    ) -> list[Relationship]:
        edges = session.scalars(
            select(Relationship).where(
                Relationship.organization_id == organization_id,
                Relationship.source_memory_id == memory_id,
            )
        )
        return [
            edge for edge in edges if not extracted_only or (edge.metadata_ or {}).get("extracted")
        ]

    def close_memory_edges(
        self,
        session: Session,
        *,
        organization_id: UUID,
        memory_id: UUID,
        at: datetime,
        extracted_only: bool,
    ) -> int:
        closed = 0
        for edge in self._memory_edges(session, organization_id, memory_id, extracted_only):
            if edge.valid_until is None or _aware(edge.valid_until) > _aware(at):
                edge.valid_until = at
                closed += 1
        session.flush()
        return closed

    def close_external_edges(
        self,
        session: Session,
        *,
        organization_id: UUID,
        workspace_id: UUID | None,
        builder: str,
        external_ids: list[str],
        at: datetime,
    ) -> int:
        if not external_ids:
            return 0
        statement = select(Relationship).where(
            Relationship.organization_id == organization_id,
            Relationship.workspace_id.is_(None)
            if workspace_id is None
            else Relationship.workspace_id == workspace_id,
            Relationship.valid_until.is_(None),
            Relationship.metadata_["builder"].as_string() == builder,
            Relationship.metadata_["graphiti_edge_id"].as_string().in_(external_ids),
        )
        closed = 0
        for edge in session.scalars(statement):
            edge.valid_until = at
            closed += 1
        session.flush()
        return closed

    def retarget_memory_edges(
        self,
        session: Session,
        *,
        organization_id: UUID,
        memory_id: UUID,
        sensitivity: str,
        valid_until: datetime | None,
    ) -> int:
        edges = self._memory_edges(session, organization_id, memory_id, extracted_only=True)
        for edge in edges:
            edge.sensitivity = sensitivity
            edge.valid_until = valid_until
        session.flush()
        return len(edges)

    def memory_edge_metadata(
        self, session: Session, *, organization_id: UUID, memory_id: UUID
    ) -> list[dict]:
        return [
            dict(metadata or {})
            for metadata in session.scalars(
                select(Relationship.metadata_).where(
                    Relationship.organization_id == organization_id,
                    Relationship.source_memory_id == memory_id,
                )
            )
        ]

    def move_workspace(
        self,
        session: Session,
        *,
        organization_id: UUID,
        workspace_id: UUID,
        to_workspace_id: UUID | None,
    ) -> int:
        target = aliased(Entity)
        pairs = session.execute(
            select(Entity.id, target.id)
            .join(
                target,
                (target.organization_id == organization_id)
                & (
                    target.workspace_id.is_(None)
                    if to_workspace_id is None
                    else target.workspace_id == to_workspace_id
                )
                & (target.canonical_name == Entity.canonical_name),
            )
            .where(Entity.organization_id == organization_id, Entity.workspace_id == workspace_id)
        ).all()
        for moving, existing in pairs:
            for column in (Relationship.source_entity_id, Relationship.target_entity_id):
                session.query(Relationship).filter(column == moving).update(
                    {column: existing}, synchronize_session=False
                )
            session.query(Entity).filter(Entity.id == moving).delete(synchronize_session=False)
        session.query(Entity).filter(
            Entity.organization_id == organization_id, Entity.workspace_id == workspace_id
        ).update({Entity.workspace_id: to_workspace_id}, synchronize_session=False)
        moved = (
            session.query(Relationship)
            .filter(
                Relationship.organization_id == organization_id,
                Relationship.workspace_id == workspace_id,
            )
            .update({Relationship.workspace_id: to_workspace_id}, synchronize_session=False)
        )
        session.flush()
        return moved

    def delete_workspace(
        self, session: Session, *, organization_id: UUID, workspace_id: UUID
    ) -> int:
        removed = (
            session.query(Relationship)
            .filter(
                Relationship.organization_id == organization_id,
                Relationship.workspace_id == workspace_id,
            )
            .delete(synchronize_session=False)
        )
        # Edges from other scopes never point at a workspace's entities: an edge
        # and both its entities always share one scope.
        session.query(Entity).filter(
            Entity.organization_id == organization_id, Entity.workspace_id == workspace_id
        ).delete(synchronize_session=False)
        session.flush()
        return removed

    def query(
        self,
        session: Session,
        *,
        organization_id: UUID,
        workspace_id: UUID | None,
        query: str,
        temporal_as_of: datetime | None,
        limit: int,
        sensitivities: list[str],
    ) -> list[RelationshipRead]:
        return query_relationships(
            session,
            organization_id=organization_id,
            workspace_id=workspace_id,
            query=query,
            temporal_as_of=temporal_as_of,
            limit=limit,
            sensitivities=sensitivities,
        )

    def get_entity(
        self, session: Session, *, entity_id: UUID, organization_id: UUID | None = None
    ) -> GraphEntity | None:
        entity = session.get(Entity, entity_id)
        if entity is None or (
            organization_id is not None and entity.organization_id != organization_id
        ):
            return None
        return _entity(entity)

    def subgraph(
        self,
        session: Session,
        *,
        organization_id: UUID,
        workspace_id: UUID | None,
        entity_id: UUID,
        hops: int,
        temporal_as_of: datetime | None,
        limit: int,
        sensitivities: list[str],
    ) -> list[RelationshipRead]:
        return subgraph(
            session,
            organization_id=organization_id,
            workspace_id=workspace_id,
            entity_id=entity_id,
            hops=hops,
            temporal_as_of=temporal_as_of,
            limit=limit,
            sensitivities=sensitivities,
        )

    def export_relationships(
        self,
        session: Session,
        *,
        organization_id: UUID,
        workspace_id: UUID | None,
        sensitivities: list[str],
    ) -> list[StoredRelationship]:
        conditions = [
            Relationship.organization_id == organization_id,
            Relationship.sensitivity.in_(sensitivities),
        ]
        conditions.append(in_workspace(Relationship.workspace_id, workspace_id))
        return [
            _stored(relationship)
            for relationship in session.scalars(select(Relationship).where(*conditions))
            if not (relationship.metadata_ or {}).get("extracted")
        ]

    def snapshot(
        self,
        session: Session,
        *,
        organization_id: UUID,
        workspace_id: UUID | None,
        when: datetime,
        limit: int,
    ) -> tuple[list[GraphEntity], list[StoredRelationship], bool]:
        scope = [
            Entity.organization_id == organization_id,
            in_workspace(Entity.workspace_id, workspace_id),
        ]
        entities = session.scalars(
            select(Entity).where(*scope).order_by(Entity.created_at.desc()).limit(limit + 1)
        ).all()
        truncated = len(entities) > limit
        entities = entities[:limit]
        ids = {entity.id for entity in entities}
        relationships = (
            session.scalars(
                select(Relationship).where(
                    Relationship.organization_id == organization_id,
                    Relationship.source_entity_id.in_(ids),
                    Relationship.target_entity_id.in_(ids),
                    Relationship.valid_from <= when,
                    or_(Relationship.valid_until.is_(None), Relationship.valid_until > when),
                )
            ).all()
            if ids
            else []
        )
        return (
            [_entity(entity) for entity in entities],
            [_stored(relationship) for relationship in relationships],
            truncated,
        )

    def counts(self, session: Session, *, when: datetime) -> dict[UUID, tuple[int, int]]:
        entities = dict(
            session.execute(
                select(Entity.organization_id, func.count(Entity.id)).group_by(
                    Entity.organization_id
                )
            ).all()
        )
        relationships = dict(
            session.execute(
                select(Relationship.organization_id, func.count(Relationship.id))
                .where(
                    Relationship.valid_from <= when,
                    or_(Relationship.valid_until.is_(None), Relationship.valid_until > when),
                )
                .group_by(Relationship.organization_id)
            ).all()
        )
        return {
            organization_id: (
                int(entities.get(organization_id, 0)),
                int(relationships.get(organization_id, 0)),
            )
            for organization_id in {*entities, *relationships}
        }

    def fingerprint(self, session: Session, *, organization_id: UUID) -> str:
        parts = []
        for model in (Entity, Relationship):
            count, latest = session.execute(
                select(func.count(model.id), func.max(model.updated_at)).where(
                    model.organization_id == organization_id
                )
            ).one()
            parts.append(f"{count}:{latest}")
        return "|".join(parts)

    def ping(self, session: Session) -> str:
        if session.bind is not None and session.bind.dialect.name == "postgresql":
            return str(session.scalar(text("SHOW server_version")))
        return f"SQLite {session.scalar(text('SELECT sqlite_version()'))}"
