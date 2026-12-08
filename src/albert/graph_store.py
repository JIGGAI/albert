"""The knowledge-graph storage interface and the catalogue of stores.

Every graph read and write in Albert goes through a `GraphStore`. PostgreSQL is
the built-in store; others plug in by implementing the same interface. The
types here are store-neutral on purpose: nothing outside a store's own module
may assume the graph lives in SQL tables.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy.orm import Session

from albert.classifier import ExtractedRelationship
from albert.schemas import RelationshipRead

# A trailing dotted version ("Albert 0.4.4", "Neo4j v5.26") names a release of the
# same thing; the memory text keeps the version, the entity does not.
_VERSION_SUFFIX = re.compile(r"\s+v?\d+(?:\.\d+)+$")


def canonical_name(value: str) -> str:
    """The identity of an entity within a scope: whitespace-folded, case-folded,
    without a trailing version. Every store uses it, so the same name written by
    any builder lands on one entity."""
    folded = re.sub(r"\s+", " ", value).strip().casefold()
    return _VERSION_SUFFIX.sub("", folded) or folded


@dataclass(frozen=True)
class GraphEntity:
    id: UUID
    organization_id: UUID
    workspace_id: UUID | None
    name: str
    entity_type: str
    description: str = ""
    confidence: float = 1.0


@dataclass(frozen=True)
class StoredRelationship:
    """One edge with both endpoints, as any store can return it."""

    id: UUID
    organization_id: UUID
    workspace_id: UUID | None
    source: GraphEntity
    target: GraphEntity
    relation_type: str
    sensitivity: str
    source_memory_id: UUID | None
    confidence: float
    valid_from: datetime
    valid_until: datetime | None
    metadata: dict[str, Any] = field(default_factory=dict)

    def read(self) -> RelationshipRead:
        return RelationshipRead(
            id=self.id,
            source_entity_id=self.source.id,
            source_name=self.source.name,
            source_type=self.source.entity_type,
            relation_type=self.relation_type,
            sensitivity=self.sensitivity,
            target_entity_id=self.target.id,
            target_name=self.target.name,
            target_type=self.target.entity_type,
            source_memory_id=self.source_memory_id,
            confidence=self.confidence,
            valid_from=self.valid_from,
            valid_until=self.valid_until,
        )


class GraphStore(Protocol):
    """What Albert needs from a knowledge-graph backend.

    Every method receives the request's SQLAlchemy session. The PostgreSQL store
    writes through it, so graph changes commit or roll back with the memory they
    belong to. A store that keeps its data elsewhere cannot join that
    transaction: it must make each write idempotent (the worker retries failed
    jobs) and must enforce `organization_id`, `workspace_id`, sensitivity and
    validity filters itself.

    On reads (query, subgraph, export_relationships, snapshot) a `workspace_id`
    covers that workspace plus the organization-wide edges and entities every
    workspace shares, and None covers the whole organization (see albert.scope).
    """

    name: str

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
        """Create or reuse an open edge, upserting both entities; (edge, created)."""
        ...

    def close_memory_edges(
        self,
        session: Session,
        *,
        organization_id: UUID,
        memory_id: UUID,
        at: datetime,
        extracted_only: bool,
    ) -> int:
        """End the validity of a memory's still-open edges at `at`; returns how many."""
        ...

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
        """End edges superseded by a temporal builder's stable external ids."""
        ...

    def retarget_memory_edges(
        self,
        session: Session,
        *,
        organization_id: UUID,
        memory_id: UUID,
        sensitivity: str,
        valid_until: datetime | None,
    ) -> int:
        """Make a memory's extracted edges follow its new sensitivity and validity."""
        ...

    def memory_edge_metadata(
        self, session: Session, *, organization_id: UUID, memory_id: UUID
    ) -> list[dict]:
        """The metadata of every edge a memory produced, open or closed."""
        ...

    def move_workspace(
        self,
        session: Session,
        *,
        organization_id: UUID,
        workspace_id: UUID,
        to_workspace_id: UUID | None,
    ) -> int:
        """Move a workspace's entities and edges into another scope; returns edges moved.

        An entity that already exists in the target scope (same canonical name and
        type) absorbs the moving one's edges, so the target keeps one node per name.
        """
        ...

    def delete_workspace(
        self, session: Session, *, organization_id: UUID, workspace_id: UUID
    ) -> int:
        """Remove a workspace's entities and edges outright; returns edges removed."""
        ...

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
        """Edges whose entities or relation match the words of a query."""
        ...

    def get_entity(
        self, session: Session, *, entity_id: UUID, organization_id: UUID | None = None
    ) -> GraphEntity | None: ...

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
        """Edges within `hops` of an entity."""
        ...

    def export_relationships(
        self,
        session: Session,
        *,
        organization_id: UUID,
        workspace_id: UUID | None,
        sensitivities: list[str],
    ) -> list[StoredRelationship]:
        """Explicit (not extracted) edges for a portable export."""
        ...

    def snapshot(
        self,
        session: Session,
        *,
        organization_id: UUID,
        workspace_id: UUID | None,
        when: datetime,
        limit: int,
    ) -> tuple[list[GraphEntity], list[StoredRelationship], bool]:
        """Newest entities and the edges among them valid at `when`; (…, …, truncated)."""
        ...

    def counts(self, session: Session, *, when: datetime) -> dict[UUID, tuple[int, int]]:
        """Per organization: (entities, edges valid at `when`)."""
        ...

    def fingerprint(self, session: Session, *, organization_id: UUID) -> str:
        """Changes whenever the organization's graph does; used as a cache key."""
        ...

    def ping(self, session: Session) -> str:
        """Round-trip to the backend; returns its version. Raises when unreachable."""
        ...


@dataclass(frozen=True)
class BackendOption:
    """One selectable backend, described for operators."""

    label: str
    summary: str
    choose_when: str
    available: bool
    enable: tuple[str, ...] = ()


# The catalogues are the single source for docs, the console's Backends page and
# the settings' error messages. `available` means the adapter ships in this build.
GRAPH_STORES: dict[str, BackendOption] = {
    "postgres": BackendOption(
        label="PostgreSQL",
        summary="Entities and edges as tables in Albert's own PostgreSQL database.",
        choose_when=(
            "The default. One database to run and back up, and graph writes commit with "
            "the memory they came from. Suits lookups of one or two hops."
        ),
        available=True,
        enable=("Set ALBERT_GRAPH_STORE=postgres in .env (this is the default).",),
    ),
    "falkordb": BackendOption(
        label="FalkorDB",
        summary="A Redis-based graph database queried with Cypher.",
        choose_when=(
            "Deep multi-hop traversal is a core workload and you want a small footprint "
            "on a single host. Also the lightest database Graphiti can build on. "
            "Graph writes no longer commit with the memory they came from."
        ),
        available=True,
        enable=(
            "Set ALBERT_GRAPH_STORE=falkordb in .env.",
            "Start it with the others: docker compose --profile falkordb up -d",
            "Re-index so the new store fills: docker compose exec api albert-admin "
            "reindex-memories --all",
        ),
    ),
    "neo4j": BackendOption(
        label="Neo4j",
        summary="The established graph database: Cypher, graph algorithms, clustering.",
        choose_when=(
            "You need its ecosystem (graph data science, visual tooling, enterprise "
            "support) or already operate it. The heaviest option to run: allow it at "
            "least 1-2 GB of memory."
        ),
        available=True,
        enable=(
            "Set ALBERT_GRAPH_STORE=neo4j and ALBERT_NEO4J_PASSWORD=<a strong password> in .env.",
            "Start it with the others: docker compose --profile neo4j up -d",
            "Re-index so the new store fills: docker compose exec api albert-admin "
            "reindex-memories --all",
        ),
    ),
}

GRAPH_BUILDERS: dict[str, BackendOption] = {
    "regex": BackendOption(
        label="Regex",
        summary='Pattern matching for statements like "A uses B". No model.',
        choose_when=(
            "No model is available. Free and deterministic, but finds little in ordinary "
            "prose; explicit relationships written through the API still work fully."
        ),
        available=True,
        enable=("Set ALBERT_LLM_PROVIDER=none in .env (this is the default).",),
    ),
    "llm-classifier": BackendOption(
        label="LLM classifier",
        summary="Albert's own extractor, using any OpenAI-compatible model.",
        choose_when=(
            "The first step up from regex: typed entities and relationships from every "
            "memory, written to whichever store is configured. One model call per memory."
        ),
        available=True,
        enable=(
            "Set ALBERT_LLM_PROVIDER to openai-compatible (with ALBERT_OPENAI_API_KEY and "
            "ALBERT_CLASSIFICATION_MODEL), chatgpt-oauth, or openclaw (an OpenClaw gateway "
            "agent; see docs/PROVIDERS.md) in .env.",
            "Restart: docker compose up -d api worker",
            "Re-index existing memories: docker compose exec api albert-admin "
            "reindex-memories --all",
        ),
    ),
    "graphiti": BackendOption(
        label="Graphiti",
        summary="A temporal knowledge-graph framework that tracks facts as they change.",
        choose_when=(
            "Facts that change over time are central and plain extraction is not enough. "
            "Needs FalkorDB or Neo4j and several model calls per memory."
        ),
        available=True,
        enable=(
            "Set ALBERT_GRAPH_BUILDER=graphiti with ALBERT_GRAPH_STORE=falkordb or neo4j.",
            "Configure openai-compatible classification and embedding models.",
            "Restart api and worker, then run albert-admin reindex-memories --all.",
        ),
    ),
}

_override: GraphStore | None = None
_instances: dict[str, GraphStore] = {}


def set_graph_store(store: GraphStore | None) -> None:
    """Install a store for this process (tests, embedding); None restores the setting."""
    global _override
    _override = store


def get_graph_store() -> GraphStore:
    if _override is not None:
        return _override
    from albert.config import get_settings

    name = get_settings().graph_store
    if name not in _instances:
        if name == "postgres":
            from albert.graph import PostgresGraphStore

            _instances[name] = PostgresGraphStore()
        elif name == "falkordb":
            from albert.graph_cypher import FalkorDBGraphStore

            settings = get_settings()
            _instances[name] = FalkorDBGraphStore(
                settings.falkordb_url, graph_name=settings.falkordb_graph
            )
        elif name == "neo4j":
            from albert.graph_cypher import Neo4jGraphStore

            settings = get_settings()
            assert settings.neo4j_password is not None  # enforced by Settings
            _instances[name] = Neo4jGraphStore(
                settings.neo4j_url,
                user=settings.neo4j_user,
                password=settings.neo4j_password.get_secret_value(),
                database=settings.neo4j_database,
            )
        else:  # the setting's validator refuses anything not shipped
            raise RuntimeError(f"Graph store {name!r} is not available in this build")
    return _instances[name]
