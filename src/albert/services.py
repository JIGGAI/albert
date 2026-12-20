from __future__ import annotations

import hashlib
import json
import secrets
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from albert.chunking import chunk_text
from albert.classifier import (
    ExtractedEntity,
    ExtractedRelationship,
    classify,
    contains_likely_secret,
)
from albert.config import get_settings
from albert.embeddings import get_embedder
from albert.graph_builders import (
    BuildRequest,
    BuiltRelationship,
    get_graph_builder,
    graphiti_episode_id,
)
from albert.graph_store import StoredRelationship, get_graph_store
from albert.links import drop_links_for_memory, drop_similar_links, refresh_links_for_memory
from albert.memory_safety import (
    apply_memory_safety,
    preserve_safety_metadata,
    sanitize_client_metadata,
    trust_level,
)
from albert.models import (
    AuditEvent,
    Episode,
    Job,
    Memory,
    MemoryChunk,
    MemoryRecall,
    MemoryStat,
    ResourceLock,
    WorkingMemory,
    Workspace,
    utcnow,
)
from albert.recorder import set_workspace, span
from albert.schemas import (
    EpisodeCreate,
    EpisodeRead,
    IndexingStatus,
    LockAcquire,
    MemoryCreate,
    MemorySafetyReview,
    MemoryUpdate,
    RelationshipCreate,
    WorkingMemoryCreate,
    WorkingMemoryFinish,
    WorkingMemoryUpdate,
)
from albert.scope import in_workspace
from albert.security import AuthContext, hash_lock_token, verify_lock_token

SENSITIVITY_ORDER = ("public", "internal", "confidential", "restricted")
# Attempts the worker makes at a job before marking it failed.
MAX_JOB_ATTEMPTS = 5
INDEXING_POLL_SECONDS = 0.25


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _highest_sensitivity(*values: str) -> str:
    """Classification may raise a record's sensitivity but never lower it."""
    return max(values, key=SENSITIVITY_ORDER.index)


def reject_secrets(*parts: str | dict | None, what: str = "Content") -> None:
    """Refuse to persist anything that looks like a credential.

    Every text or JSON field Albert stores or exports goes through here, not
    only memory bodies: working-memory notes, graph descriptions and metadata
    are retrievable too.
    """
    for part in parts:
        if part is None:
            continue
        text = part if isinstance(part, str) else json.dumps(part, default=str)
        if contains_likely_secret(text):
            raise HTTPException(
                status_code=422, detail=f"{what} appears to contain a credential or secret"
            )


def resolve_workspace(session: Session, auth: AuthContext, requested: UUID | None) -> UUID | None:
    with span("resolve_scope", requested=str(requested) if requested else None) as handle:
        if auth.workspace_id is not None and requested not in (None, auth.workspace_id):
            raise HTTPException(status_code=403, detail="Workspace is outside the API key scope")
        workspace_id = requested if requested is not None else auth.workspace_id
        if workspace_id is not None:
            exists = session.scalar(
                select(Workspace.id).where(
                    Workspace.id == workspace_id,
                    Workspace.organization_id == auth.organization_id,
                )
            )
            if exists is None:
                raise HTTPException(status_code=404, detail="Workspace not found")
        handle.set(workspace_id=str(workspace_id) if workspace_id else None)
        return workspace_id


def require_shared_write(auth: AuthContext) -> None:
    """Writing or changing an organization-wide record from inside a workspace needs a grant."""
    if auth.workspace_id is not None:
        auth.require("memory.write.organization")


def write_workspace(
    session: Session, auth: AuthContext, requested: UUID | None, scope: str | None
) -> UUID | None:
    """Where a write lands: organization-wide when asked, else the requested or own workspace."""
    if scope == "organization":
        require_shared_write(auth)
        return None
    return resolve_workspace(session, auth, requested)


def audit(
    session: Session,
    auth: AuthContext,
    event_type: str,
    *,
    resource_type: str | None = None,
    resource_id: str | None = None,
    detail: dict | None = None,
) -> None:
    session.add(
        AuditEvent(
            organization_id=auth.organization_id,
            workspace_id=auth.workspace_id,
            principal_id=auth.principal_id,
            event_type=event_type,
            resource_type=resource_type,
            resource_id=resource_id,
            detail=detail or {},
        )
    )


def enqueue(session: Session, organization_id: UUID, job_type: str, payload: dict) -> Job:
    job = Job(organization_id=organization_id, job_type=job_type, payload=payload)
    session.add(job)
    return job


def create_episode(
    session: Session, auth: AuthContext, data: EpisodeCreate
) -> tuple[Episode, bool]:
    """Persist a canonical episode; returns (episode, created).

    Deduplication is scoped to the calling principal so one principal can never
    learn about, or be handed, another principal's episode by re-posting text.
    """
    auth.require("memory.write")
    reject_secrets(data.content, data.metadata)
    workspace_id = write_workspace(session, auth, data.workspace_id, data.scope)
    digest = hashlib.sha256(data.content.encode()).hexdigest()
    duplicate_of = select(Episode).where(
        Episode.organization_id == auth.organization_id,
        Episode.workspace_id == workspace_id,
        Episode.owner_principal_id == auth.principal_id,
        Episode.content_hash == digest,
        Episode.source_uri == data.source_uri,
    )
    existing = session.scalar(duplicate_of)
    if existing is not None:
        return existing, False
    episode = Episode(
        organization_id=auth.organization_id,
        workspace_id=workspace_id,
        project_ref=data.project_ref,
        task_ref=data.task_ref,
        run_ref=data.run_ref,
        owner_principal_id=auth.principal_id,
        source_type=data.source_type,
        source_uri=data.source_uri,
        content=data.content,
        content_hash=digest,
        sensitivity=data.sensitivity,
        occurred_at=data.occurred_at or utcnow(),
        extra=data.metadata,
    )
    session.add(episode)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        existing = session.scalar(duplicate_of)
        if existing is not None:
            return existing, False
        raise HTTPException(status_code=409, detail="Episode was concurrently ingested") from exc
    job = enqueue(session, auth.organization_id, "enrich_episode", {"episode_id": str(episode.id)})
    session.flush()
    episode.enrichment_job_id = job.id
    audit(session, auth, "episode.created", resource_type="episode", resource_id=str(episode.id))
    session.commit()
    session.refresh(episode)
    return episode, True


def create_memory(session: Session, auth: AuthContext, data: MemoryCreate) -> Memory:
    auth.require("memory.write")
    reject_secrets(data.subject, data.content, data.metadata)
    workspace_id = write_workspace(session, auth, data.workspace_id, data.scope)
    confidence, metadata = apply_memory_safety(
        data.content, data.confidence, sanitize_client_metadata(data.metadata)
    )
    memory = Memory(
        organization_id=auth.organization_id,
        workspace_id=workspace_id,
        project_ref=data.project_ref,
        task_ref=data.task_ref,
        run_ref=data.run_ref,
        owner_principal_id=auth.principal_id,
        subject=data.subject,
        content=data.content,
        memory_type=data.memory_type,
        sensitivity=data.sensitivity,
        confidence=confidence,
        valid_from=data.valid_from or utcnow(),
        valid_until=data.valid_until,
        metadata_=metadata,
    )
    session.add(memory)
    session.flush()
    if not metadata.get("quarantined"):
        enqueue(
            session,
            auth.organization_id,
            "enrich_memory",
            {
                "memory_id": str(memory.id),
                "content_fingerprint": _content_fingerprint(memory.subject, memory.content),
            },
        )
    audit(session, auth, "memory.created", resource_type="memory", resource_id=str(memory.id))
    session.commit()
    session.refresh(memory)
    return memory


def get_memory(session: Session, auth: AuthContext, memory_id: UUID) -> Memory:
    auth.require("memory.read")
    statement = select(Memory).where(
        Memory.id == memory_id,
        Memory.organization_id == auth.organization_id,
        Memory.status != "deleted",
    )
    statement = statement.where(in_workspace(Memory.workspace_id, auth.workspace_id))
    memory = session.scalar(statement)
    if memory is None:
        raise HTTPException(status_code=404, detail="Memory not found")
    if memory.sensitivity not in auth.allowed_sensitivities():
        raise HTTPException(status_code=404, detail="Memory not found")
    return memory


def update_memory(
    session: Session, auth: AuthContext, memory_id: UUID, data: MemoryUpdate
) -> Memory:
    auth.require("memory.write")
    memory = get_memory(session, auth, memory_id)
    if memory.workspace_id is None:
        require_shared_write(auth)
    changes = data.model_dump(exclude_unset=True)
    if "valid_until" in changes:
        valid_until = changes["valid_until"]
        if valid_until is not None and _as_utc(valid_until) <= _as_utc(memory.valid_from):
            raise HTTPException(status_code=422, detail="valid_until must be after valid_from")
    metadata = changes.pop("metadata", None)
    reject_secrets(changes.get("subject"), changes.get("content"), metadata)
    for name, value in changes.items():
        setattr(memory, name, value)
    if metadata is not None:
        memory.metadata_ = preserve_safety_metadata(memory.metadata_, metadata)
    text_changed = data.content is not None or data.subject is not None
    if text_changed or data.confidence is not None or metadata is not None:
        memory.confidence, memory.metadata_ = apply_memory_safety(
            memory.content, memory.confidence, memory.metadata_
        )
    graph = get_graph_store()
    if text_changed:
        revision_at = utcnow()
        # Old chunks describe text that no longer exists; drop them now rather
        # than serve them from vector search until the worker catches up.
        _drop_chunks(session, memory.id)
        drop_similar_links(session, memory.id)
        memory.embedding_model = None
        # The facts themselves may have changed: close the old edges now and let
        # re-enrichment extract the current ones.
        graph.close_memory_edges(
            session,
            organization_id=auth.organization_id,
            memory_id=memory.id,
            at=revision_at,
            extracted_only=True,
        )
        if not memory.metadata_.get("quarantined"):
            enqueue(
                session,
                auth.organization_id,
                "enrich_memory",
                {
                    "memory_id": str(memory.id),
                    "content_fingerprint": _content_fingerprint(memory.subject, memory.content),
                    "revision_at": revision_at.isoformat(),
                },
            )
    elif {"sensitivity", "valid_until"}.intersection(changes):
        # The facts are unchanged; their visibility window follows the memory.
        graph.retarget_memory_edges(
            session,
            organization_id=auth.organization_id,
            memory_id=memory.id,
            sensitivity=memory.sensitivity,
            valid_until=memory.valid_until,
        )
    audit(session, auth, "memory.updated", resource_type="memory", resource_id=str(memory.id))
    session.commit()
    session.refresh(memory)
    return memory


def review_memory_safety(
    session: Session, auth: AuthContext, memory_id: UUID, data: MemorySafetyReview
) -> Memory:
    """Review quarantine state without placing restricted bodies in audit telemetry."""
    auth.require("memory.review")
    memory = get_memory(session, auth, memory_id)
    corroborators: list[Memory] = []
    if data.corroborating_memory_ids:
        corroborators = list(
            session.scalars(
                select(Memory).where(
                    Memory.id.in_(data.corroborating_memory_ids),
                    Memory.organization_id == auth.organization_id,
                    Memory.workspace_id == memory.workspace_id,
                    Memory.status == "active",
                )
            )
        )
        usable = [
            item
            for item in corroborators
            if not (item.metadata_ or {}).get("quarantined")
            and (item.metadata_ or {}).get("capture_source_trust", "verified")
            in {"verified", "trusted"}
        ]
        if len(usable) != len(set(data.corroborating_memory_ids)):
            raise HTTPException(status_code=422, detail="Corroboration is not eligible")
        corroborators = usable

    metadata = dict(memory.metadata_ or {})
    if data.action == "reject":
        memory.status = "rejected"
        metadata["quarantined"] = True
    else:
        requested = data.confidence if data.confidence is not None else memory.confidence
        ceiling = float(metadata.get("confidence_ceiling", 0.8))
        if requested > ceiling and not corroborators:
            raise HTTPException(
                status_code=422,
                detail="Confidence above the trust ceiling requires corroboration",
            )
        memory.confidence = requested
        metadata.update(
            {
                "quarantined": False,
                "quarantine_reviewed": True,
                "confidence_corroborated": bool(corroborators),
                "corroborating_memory_ids": sorted(str(item.id) for item in corroborators),
            }
        )
        if memory.embedding_model is None:
            enqueue(
                session,
                auth.organization_id,
                "enrich_memory",
                {
                    "memory_id": str(memory.id),
                    "content_fingerprint": _content_fingerprint(memory.subject, memory.content),
                },
            )
    memory.metadata_ = metadata
    audit(
        session,
        auth,
        f"memory.quarantine_{data.action}",
        resource_type="memory",
        resource_id=str(memory.id),
        detail={
            "reason_codes": list(metadata.get("quarantine_reason_codes", [])),
            "corroboration_count": len(corroborators),
        },
    )
    session.commit()
    session.refresh(memory)
    return memory


def _classify_traced(text: str):  # type: ignore[no-untyped-def]
    with span("classify", provider=get_settings().llm_provider) as handle:
        result = classify(text)
        handle.set(
            memory_type=result.memory_type,
            sensitivity=result.sensitivity,
            confidence=result.confidence,
            entities=len(result.entities),
            relationships=len(result.relationships),
        )
        return result


def _drop_chunks(session: Session, memory_id: UUID) -> None:
    session.query(MemoryChunk).filter(MemoryChunk.memory_id == memory_id).delete(
        synchronize_session=False
    )


def index_memory_chunks(session: Session, memory: Memory) -> None:
    """Replace a memory's chunks and embeddings with ones for its current text."""
    settings = get_settings()
    embedder = get_embedder()
    _drop_chunks(session, memory.id)
    with span("chunk", max_characters=settings.chunk_characters) as chunk_span:
        chunks = chunk_text(
            memory.content,
            max_characters=settings.chunk_characters,
            overlap_characters=settings.chunk_overlap_characters,
        )
        truncated = len(chunks) > settings.max_chunks_per_memory
        chunks = chunks[: settings.max_chunks_per_memory]
        chunk_span.set(chunks=len(chunks), truncated=truncated)
    with span("embed", embedding_model=embedder.name, dimensions=embedder.dimensions) as embed_span:
        for index, chunk in enumerate(chunks):
            text = f"{memory.subject}\n{chunk}" if memory.subject else chunk
            session.add(
                MemoryChunk(
                    memory_id=memory.id,
                    organization_id=memory.organization_id,
                    workspace_id=memory.workspace_id,
                    chunk_index=index,
                    content=chunk,
                    embedding=embedder.embed(text),
                    embedding_model=embedder.name,
                )
            )
        embed_span.set(vectors=len(chunks))
    memory.embedding_model = embedder.name
    memory.metadata_ = {
        **(memory.metadata_ or {}),
        "embedding": {"model": embedder.name, "chunks": len(chunks), "truncated": truncated},
    }


def forget_built_graph(
    session: Session,
    *,
    organization_id: UUID,
    workspace_id: UUID | None,
    source_ids: list[UUID],
    episode_ids: list[str],
    memory_id: UUID | None = None,
) -> None:
    """Queue removal of what a builder keeps of its own about forgotten sources.

    Only Graphiti keeps a store of its own. Its episodes are found by the source
    they were tagged with, by the episode ids given, and, for episodes built
    before tagging, by the provenance on the memory's edges in Albert's store.
    A queued job retries until the builder's store is reachable.
    """
    if not getattr(get_graph_builder(), "keeps_own_store", False):
        return
    found = set(episode_ids)
    if memory_id is not None:
        for metadata in get_graph_store().memory_edge_metadata(
            session, organization_id=organization_id, memory_id=memory_id
        ):
            if isinstance(metadata.get("graphiti_episode_id"), str):
                found.add(metadata["graphiti_episode_id"])
    enqueue(
        session,
        organization_id,
        "graph_forget",
        {
            "workspace_id": str(workspace_id) if workspace_id else None,
            "source_ids": sorted({str(source_id) for source_id in source_ids}),
            "episode_ids": sorted(found),
        },
    )


def forget_episode_graph(session: Session, episode: Episode) -> None:
    """Queue removal of the builder's copy of an episode; call before blanking it."""
    forget_built_graph(
        session,
        organization_id=episode.organization_id,
        workspace_id=episode.workspace_id,
        source_ids=[episode.id],
        episode_ids=[graphiti_episode_id(episode.id, episode.content_hash)],
    )


def _scrub_memory(session: Session, memory: Memory, now: datetime) -> None:
    """Forget a memory: keep the row for audit identity, drop everything it said."""
    sources = [memory.id]
    if memory.episode_id is not None and (memory.metadata_ or {}).get("derived_from_episode"):
        # The episode's text is the memory's text: the builder's copy goes too.
        sources.append(memory.episode_id)
    forget_built_graph(
        session,
        organization_id=memory.organization_id,
        workspace_id=memory.workspace_id,
        source_ids=sources,
        episode_ids=[
            graphiti_episode_id(memory.id, _content_fingerprint(memory.subject, memory.content))
        ],
        memory_id=memory.id,
    )
    memory.status = "deleted"
    memory.subject = ""
    memory.content = ""
    memory.embedding_model = None
    memory.metadata_ = {}
    _drop_chunks(session, memory.id)
    drop_links_for_memory(session, memory.id)
    session.query(MemoryRecall).filter(MemoryRecall.memory_id == memory.id).delete(
        synchronize_session=False
    )
    session.query(MemoryStat).filter(MemoryStat.memory_id == memory.id).delete(
        synchronize_session=False
    )
    get_graph_store().close_memory_edges(
        session,
        organization_id=memory.organization_id,
        memory_id=memory.id,
        at=now,
        extracted_only=False,
    )


def delete_memory(session: Session, auth: AuthContext, memory_id: UUID) -> None:
    auth.require("memory.delete")
    memory = get_memory(session, auth, memory_id)
    if memory.workspace_id is None:
        require_shared_write(auth)
    _scrub_memory(session, memory, utcnow())
    audit(session, auth, "memory.deleted", resource_type="memory", resource_id=str(memory.id))
    session.commit()


def get_episode(session: Session, auth: AuthContext, episode_id: UUID) -> Episode:
    auth.require("memory.read")
    statement = select(Episode).where(
        Episode.id == episode_id,
        Episode.organization_id == auth.organization_id,
        Episode.deleted_at.is_(None),
    )
    statement = statement.where(in_workspace(Episode.workspace_id, auth.workspace_id))
    episode = session.scalar(statement)
    if episode is None or episode.sensitivity not in auth.allowed_sensitivities():
        raise HTTPException(status_code=404, detail="Episode not found")
    return episode


def _short_error(value: str | None) -> str | None:
    """First line of a worker error, bounded: enough to tell a timeout from a bad config."""
    if not value:
        return None
    return value.strip().splitlines()[0][:300]


def indexing_status(session: Session, episode: Episode) -> IndexingStatus:
    from albert.control_markers import is_control_marker

    job = session.get(Job, episode.enrichment_job_id) if episode.enrichment_job_id else None
    attempt = job.attempts if job is not None else 0
    if episode.enrichment_status == "complete":
        memory_id = session.scalar(
            select(Memory.id)
            .where(Memory.episode_id == episode.id, Memory.status == "active")
            .order_by(Memory.created_at.desc())
            .limit(1)
        )
        return IndexingStatus(
            state="complete",
            searchable=not is_control_marker(episode.content),
            attempt=attempt,
            max_attempts=MAX_JOB_ATTEMPTS,
            memory_id=memory_id,
        )
    # Chunks and vectors are written before classification, so the memory can
    # be found while the classifier is still working, or after it has failed.
    indexed = _episode_memory(session, episode.id)
    memory_id = indexed.id if indexed is not None and indexed.status == "active" else None
    if episode.enrichment_status == "failed" or (job is not None and job.status == "failed"):
        return IndexingStatus(
            state="failed",
            searchable=memory_id is not None,
            attempt=attempt,
            max_attempts=MAX_JOB_ATTEMPTS,
            memory_id=memory_id,
            last_error=_short_error(episode.enrichment_error or (job and job.last_error)),
        )
    if job is not None and job.status == "running":
        state = "running"
    elif job is not None and job.attempts > 0:
        state = "retrying"
    else:
        state = "queued"
    return IndexingStatus(
        state=state,
        searchable=memory_id is not None,
        attempt=attempt,
        max_attempts=MAX_JOB_ATTEMPTS,
        memory_id=memory_id,
        last_error=_short_error(job.last_error) if job is not None else None,
        next_attempt_at=job.available_at if state == "retrying" else None,
    )


def episode_read(session: Session, episode: Episode) -> EpisodeRead:
    view = EpisodeRead.model_validate(episode)
    view.indexing = indexing_status(session, episode)
    return view


def wait_for_indexing(session: Session, episode: Episode, seconds: float) -> EpisodeRead:
    """Poll until the episode is searchable or has failed, for at most `seconds`.

    Each poll runs in its own short transaction, so the worker's commits are
    visible and no pooled connection is held while sleeping.
    """
    deadline = time.monotonic() + seconds
    while True:
        session.commit()
        session.refresh(episode)
        view = episode_read(session, episode)
        session.commit()
        state = view.indexing.state if view.indexing else "queued"
        searchable = bool(view.indexing and view.indexing.searchable)
        if searchable or state in ("complete", "failed") or time.monotonic() >= deadline:
            return view
        time.sleep(INDEXING_POLL_SECONDS)


def delete_episode(session: Session, auth: AuthContext, episode_id: UUID) -> None:
    """Delete a canonical episode together with everything derived from it."""
    auth.require("memory.delete")
    episode = get_episode(session, auth, episode_id)
    if episode.workspace_id is None:
        require_shared_write(auth)
    now = utcnow()
    for memory in session.scalars(
        select(Memory).where(Memory.episode_id == episode.id, Memory.status != "deleted")
    ):
        _scrub_memory(session, memory, now)
    forget_episode_graph(session, episode)
    episode.content = ""
    episode.extra = {}
    episode.enrichment_error = None
    episode.deleted_at = now
    from albert.capture_retention import delete_capture_for_episode

    delete_capture_for_episode(session, episode.id, now)
    audit(session, auth, "episode.deleted", resource_type="episode", resource_id=str(episode.id))
    session.commit()


def add_explicit_relationship(
    session: Session, auth: AuthContext, data: RelationshipCreate
) -> StoredRelationship:
    auth.require("graph.write")
    reject_secrets(
        data.source.name,
        data.source.description,
        data.target.name,
        data.target.description,
        data.metadata,
        what="Relationship",
    )
    workspace_id = write_workspace(session, auth, data.workspace_id, data.scope)
    if data.source_memory_id is not None:
        get_memory(session, auth, data.source_memory_id)
    extracted = ExtractedRelationship(
        source=ExtractedEntity(
            data.source.name,
            data.source.entity_type,
            data.source.description,
            data.source.confidence,
        ),
        relation_type=data.relation_type,
        target=ExtractedEntity(
            data.target.name,
            data.target.entity_type,
            data.target.description,
            data.target.confidence,
        ),
        confidence=data.confidence,
    )
    relationship, _created = get_graph_store().add_relationship(
        session,
        organization_id=auth.organization_id,
        workspace_id=workspace_id,
        extracted=extracted,
        source_memory_id=data.source_memory_id,
        sensitivity=data.sensitivity,
        valid_from=data.valid_from or utcnow(),
        valid_until=data.valid_until,
        metadata=data.metadata,
    )
    audit(
        session,
        auth,
        "relationship.created",
        resource_type="relationship",
        resource_id=str(relationship.id),
    )
    session.commit()
    return relationship


def create_working_memory(
    session: Session, auth: AuthContext, data: WorkingMemoryCreate
) -> tuple[WorkingMemory, tuple[ResourceLock, str] | None]:
    auth.require("working_memory.write")
    reject_secrets(data.description, what="Working memory")
    workspace_id = resolve_workspace(session, auth, data.workspace_id)
    working = WorkingMemory(
        organization_id=auth.organization_id,
        workspace_id=workspace_id,
        owner_principal_id=auth.principal_id,
        task_id=data.task_id,
        description=data.description,
        resource_type=data.resource_type,
        resource_ref=data.resource_ref,
        expires_at=utcnow() + timedelta(seconds=data.expires_in_seconds),
    )
    session.add(working)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Task ID already exists") from exc
    lock = None
    if data.acquire_lock:
        if not data.resource_type or not data.resource_ref:
            raise HTTPException(status_code=422, detail="Resource type and reference are required")
        lock = acquire_lock(
            session,
            auth,
            LockAcquire(
                workspace_id=workspace_id,
                working_memory_id=working.id,
                resource_type=data.resource_type,
                resource_ref=data.resource_ref,
                ttl_seconds=min(data.expires_in_seconds, 86400),
            ),
            commit=False,
        )
    audit(
        session,
        auth,
        "working_memory.created",
        resource_type="working_memory",
        resource_id=str(working.id),
    )
    session.commit()
    session.refresh(working)
    return working, lock


def get_working_memory(session: Session, auth: AuthContext, working_id: UUID) -> WorkingMemory:
    statement = select(WorkingMemory).where(
        WorkingMemory.id == working_id,
        WorkingMemory.organization_id == auth.organization_id,
    )
    if auth.workspace_id is not None:
        statement = statement.where(WorkingMemory.workspace_id == auth.workspace_id)
    working = session.scalar(statement)
    if working is None:
        raise HTTPException(status_code=404, detail="Working memory not found")
    return working


def update_working_memory(
    session: Session, auth: AuthContext, working_id: UUID, data: WorkingMemoryUpdate
) -> WorkingMemory:
    auth.require("working_memory.write")
    working = get_working_memory(session, auth, working_id)
    if working.owner_principal_id != auth.principal_id and "admin" not in auth.capabilities:
        raise HTTPException(status_code=403, detail="Working memory is owned by another principal")
    if working.status != "active":
        raise HTTPException(status_code=409, detail="Working memory is not active")
    reject_secrets(data.progress, what="Working memory progress")
    if data.progress is not None:
        working.progress = data.progress
    if data.expires_in_seconds is not None:
        working.expires_at = utcnow() + timedelta(seconds=data.expires_in_seconds)
    session.commit()
    session.refresh(working)
    return working


def finish_working_memory(
    session: Session,
    auth: AuthContext,
    working_id: UUID,
    data: WorkingMemoryFinish,
    *,
    failed: bool,
) -> WorkingMemory:
    auth.require("working_memory.write")
    working = get_working_memory(session, auth, working_id)
    if working.owner_principal_id != auth.principal_id and "admin" not in auth.capabilities:
        raise HTTPException(status_code=403, detail="Working memory is owned by another principal")
    if working.status != "active":
        raise HTTPException(status_code=409, detail="Working memory is not active")
    reject_secrets(data.consolidation_notes, what="Consolidation notes")
    working.status = "failed" if failed else "completed"
    working.completed_at = utcnow()
    working.consolidation_notes = data.consolidation_notes
    session.query(ResourceLock).filter(
        ResourceLock.organization_id == auth.organization_id,
        ResourceLock.working_memory_id == working.id,
        ResourceLock.released_at.is_(None),
    ).update({ResourceLock.released_at: working.completed_at})
    audit(
        session,
        auth,
        f"working_memory.{working.status}",
        resource_type="working_memory",
        resource_id=str(working.id),
    )
    session.commit()
    if data.record and "memory.write" in auth.capabilities:
        record, _created = create_episode(session, auth, task_record_episode(working, data))
        working.record_episode_id = record.id
        session.commit()
    session.refresh(working)
    return working


def task_record_episode(working: WorkingMemory, data: WorkingMemoryFinish) -> EpisodeCreate:
    """The canonical account of a finished task.

    Finishing a task used to leave only ``consolidation_notes`` on the working
    row, which nothing searches. Every completed or failed task now also
    becomes an episode, so the worker classifies and indexes it like any other
    source and later work can find what was done, by whom, and how it ended.
    The episode is keyed by ``working-memory://<task_id>`` and ``task_ref`` so
    it links back to the task and to memories stored under the same task.
    """
    started = working.created_at.isoformat() if working.created_at else "unknown"
    finished = working.completed_at.isoformat() if working.completed_at else "unknown"
    lines = [
        f"# Task record: {working.task_id}",
        "",
        f"Status: {working.status}",
        f"Started: {started}",
        f"Finished: {finished}",
    ]
    if working.resource_type or working.resource_ref:
        resource = f"{working.resource_type or ''} {working.resource_ref or ''}".strip()
        lines.append(f"Resource: {resource}")
    lines += ["", "## Task", "", working.description]
    if working.progress:
        lines += ["", "## Progress", "", json.dumps(working.progress, indent=2, sort_keys=True)]
    lines += [
        "",
        "## Consolidation notes",
        "",
        data.consolidation_notes.strip() or "(none recorded)",
    ]
    return EpisodeCreate(
        workspace_id=working.workspace_id,
        project_ref=data.project_ref,
        task_ref=working.task_id,
        content="\n".join(lines),
        source_type="task-record",
        source_uri=f"working-memory://{working.task_id}",
        sensitivity=data.record_sensitivity,
        occurred_at=working.completed_at,
        metadata={"working_memory_id": str(working.id), "status": working.status},
    )


def acquire_lock(
    session: Session, auth: AuthContext, data: LockAcquire, *, commit: bool = True
) -> tuple[ResourceLock, str]:
    auth.require("locks.acquire")
    working = None
    if data.working_memory_id is not None:
        working = session.scalar(
            select(WorkingMemory).where(
                WorkingMemory.id == data.working_memory_id,
                WorkingMemory.organization_id == auth.organization_id,
            )
        )
        if working is None:
            raise HTTPException(status_code=404, detail="Working memory not found")
        if working.owner_principal_id != auth.principal_id and "admin" not in auth.capabilities:
            raise HTTPException(
                status_code=403, detail="Working memory is owned by another principal"
            )
        if working.status != "active" or _as_utc(working.expires_at) <= utcnow():
            raise HTTPException(status_code=409, detail="Working memory is not active")
        if working.resource_type and working.resource_type != data.resource_type:
            raise HTTPException(status_code=409, detail="Lock resource type does not match task")
        if working.resource_ref and working.resource_ref != data.resource_ref:
            raise HTTPException(
                status_code=409, detail="Lock resource reference does not match task"
            )
    requested_workspace = data.workspace_id
    if requested_workspace is None and working is not None:
        requested_workspace = working.workspace_id
    workspace_id = resolve_workspace(session, auth, requested_workspace)
    if working is not None and working.workspace_id != workspace_id:
        raise HTTPException(status_code=409, detail="Lock workspace does not match task")
    now = utcnow()
    statement = select(ResourceLock).where(
        ResourceLock.organization_id == auth.organization_id,
        ResourceLock.resource_type == data.resource_type,
        ResourceLock.resource_ref == data.resource_ref,
    )
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        statement = statement.with_for_update()
    existing = session.scalar(statement)
    if existing is not None and existing.released_at is None and _as_utc(existing.expires_at) > now:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "Resource is locked",
                "owner_principal_id": str(existing.owner_principal_id),
                "expires_at": existing.expires_at.isoformat(),
            },
        )
    token = secrets.token_urlsafe(32)
    if existing is None:
        lock = ResourceLock(
            organization_id=auth.organization_id,
            workspace_id=workspace_id,
            owner_principal_id=auth.principal_id,
            working_memory_id=data.working_memory_id,
            resource_type=data.resource_type,
            resource_ref=data.resource_ref,
            fence=1,
            token_hash=hash_lock_token(token),
            expires_at=now + timedelta(seconds=data.ttl_seconds),
        )
        session.add(lock)
    else:
        lock = existing
        lock.workspace_id = workspace_id
        lock.owner_principal_id = auth.principal_id
        lock.working_memory_id = data.working_memory_id
        lock.fence += 1
        lock.token_hash = hash_lock_token(token)
        lock.expires_at = now + timedelta(seconds=data.ttl_seconds)
        lock.released_at = None
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Resource was concurrently locked") from exc
    audit(session, auth, "lock.acquired", resource_type="lock", resource_id=str(lock.id))
    if commit:
        session.commit()
        session.refresh(lock)
    return lock, token


def renew_lock(
    session: Session,
    auth: AuthContext,
    lock_id: UUID,
    *,
    token: str,
    fence: int,
    ttl_seconds: int,
) -> ResourceLock:
    auth.require("locks.acquire")
    statement = select(ResourceLock).where(
        ResourceLock.id == lock_id, ResourceLock.organization_id == auth.organization_id
    )
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        statement = statement.with_for_update()
    lock = session.scalar(statement)
    now = utcnow()
    if (
        lock is None
        or lock.owner_principal_id != auth.principal_id
        or lock.fence != fence
        or lock.released_at is not None
        or _as_utc(lock.expires_at) <= now
        or not verify_lock_token(token, lock.token_hash)
    ):
        raise HTTPException(status_code=409, detail="Lock lease is invalid or stale")
    lock.expires_at = now + timedelta(seconds=ttl_seconds)
    session.commit()
    session.refresh(lock)
    return lock


def release_lock(
    session: Session, auth: AuthContext, lock_id: UUID, *, token: str, fence: int
) -> None:
    auth.require("locks.acquire")
    statement = select(ResourceLock).where(
        ResourceLock.id == lock_id, ResourceLock.organization_id == auth.organization_id
    )
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        statement = statement.with_for_update()
    lock = session.scalar(statement)
    if (
        lock is None
        or lock.owner_principal_id != auth.principal_id
        or lock.fence != fence
        or lock.released_at is not None
        or not verify_lock_token(token, lock.token_hash)
    ):
        raise HTTPException(status_code=409, detail="Lock lease is invalid or stale")
    lock.released_at = utcnow()
    audit(session, auth, "lock.released", resource_type="lock", resource_id=str(lock.id))
    session.commit()


def _release_before_model_calls(session: Session) -> None:
    """End the read transaction before an enrichment's external model calls.

    Classification and graph extraction can run for minutes.  Holding the
    enrichment transaction across them keeps a row lock and a pooled
    connection open for that whole time, and the worker's 15-minute stale-job
    reaper will requeue the job while the first attempt is still working.  The
    write phase re-reads the row afterwards, so nothing is lost by releasing
    it here.
    """
    if session.new or session.dirty or session.deleted:
        raise RuntimeError(
            "enrichment requires a session with no pending changes; "
            "commit before calling enrich_memory or enrich_episode"
        )
    session.rollback()
    # A caller that has just committed has no transaction left to roll back, and
    # this session keeps loaded rows across commits; expire them so the write
    # phase sees edits and deletions made while the model was running.
    session.expire_all()


def _content_fingerprint(subject: str, content: str) -> str:
    return hashlib.sha256(f"{subject}\n{content}".encode()).hexdigest()


def _apply_built_relationships(
    session: Session,
    built_relationships: Sequence[BuiltRelationship],
    *,
    organization_id: UUID,
    workspace_id: UUID | None,
    source_memory_id: UUID,
    sensitivity: str,
    fallback_valid_until: datetime | None = None,
    extra_metadata: dict[str, Any] | None = None,
    at: datetime,
) -> tuple[int, int]:
    """Write the edges a builder owns and close the ones it superseded.

    Returns ``(closed, written)``.  Supersessions are grouped by builder and
    close time so each distinct group costs one store call instead of one call
    per edge.
    """
    graph = get_graph_store()
    superseded: dict[tuple[str, datetime], list[str]] = {}
    written = 0
    for built in built_relationships:
        if built.close_only:
            key = (str(built.metadata.get("builder", "")), built.valid_until or at)
            superseded.setdefault(key, []).append(str(built.metadata["graphiti_edge_id"]))
            continue
        if built.relationship is None:
            continue
        _edge, created = graph.add_relationship(
            session,
            organization_id=organization_id,
            workspace_id=workspace_id,
            extracted=built.relationship,
            source_memory_id=source_memory_id,
            sensitivity=sensitivity,
            valid_from=built.valid_from,
            valid_until=built.valid_until or fallback_valid_until,
            metadata={"extracted": True, **(extra_metadata or {}), **built.metadata},
        )
        written += int(created)
    closed = 0
    for (builder, close_at), external_ids in superseded.items():
        closed += graph.close_external_edges(
            session,
            organization_id=organization_id,
            workspace_id=workspace_id,
            builder=builder,
            external_ids=external_ids,
            at=close_at,
        )
    return closed, written


def enrich_memory(
    session: Session,
    memory_id: UUID,
    *,
    revision_at: datetime | None = None,
    expected_fingerprint: str | None = None,
) -> None:
    memory = session.get(Memory, memory_id)
    if memory is None or memory.status != "active":
        return
    set_workspace(memory.workspace_id)
    current_fingerprint = _content_fingerprint(memory.subject, memory.content)
    if expected_fingerprint is not None and current_fingerprint != expected_fingerprint:
        return
    request = BuildRequest(
        memory_id=memory.id,
        organization_id=memory.organization_id,
        workspace_id=memory.workspace_id,
        subject=memory.subject,
        content=memory.content,
        occurred_at=revision_at or memory.valid_from,
        content_fingerprint=current_fingerprint,
    )
    # Vectors need nothing from the classifier: write them first so semantic
    # search finds the memory while classification is still running.
    index_memory_chunks(session, memory)
    session.commit()
    _release_before_model_calls(session)

    result = _classify_traced(f"{request.subject}\n{request.content}")
    builder = get_graph_builder()
    built_relationships = builder.build(request, result.relationships)

    memory = session.get(Memory, memory_id, with_for_update=True)
    if memory is None or memory.status != "active":
        if memory is not None and memory.status == "deleted":
            # Forgotten while the builder ran: whatever it just stored goes too.
            forget_built_graph(
                session,
                organization_id=request.organization_id,
                workspace_id=request.workspace_id,
                source_ids=[memory.id],
                episode_ids=[graphiti_episode_id(memory.id, request.content_fingerprint)],
            )
            session.commit()
        return
    if _content_fingerprint(memory.subject, memory.content) != request.content_fingerprint:
        # The memory was edited while extraction ran, so this result describes a
        # revision that no longer exists.  update_memory already queued a fresh
        # enrichment job for the current one.
        return
    if memory.memory_type == "fact" and result.memory_type not in {"fact", "request"}:
        # An explicit write that reads like a request is still what its author
        # chose to store; only captured prompts are discarded as requests.
        memory.memory_type = result.memory_type
    original_sensitivity = memory.sensitivity
    memory.sensitivity = _highest_sensitivity(memory.sensitivity, result.sensitivity)
    memory.metadata_ = {
        **(memory.metadata_ or {}),
        "classification": {
            "provider": get_settings().llm_provider,
            "graph_builder": get_settings().graph_builder,
            "confidence": result.confidence,
            "suggested_sensitivity": result.sensitivity,
            "original_sensitivity": original_sensitivity,
        },
    }
    now = utcnow()
    with span("write_edges") as edges_span:
        closed = get_graph_store().close_memory_edges(
            session,
            organization_id=memory.organization_id,
            memory_id=memory.id,
            at=now,
            extracted_only=True,
        )
        superseded, written = _apply_built_relationships(
            session,
            built_relationships,
            organization_id=memory.organization_id,
            workspace_id=memory.workspace_id,
            source_memory_id=memory.id,
            sensitivity=memory.sensitivity,
            fallback_valid_until=memory.valid_until,
            at=now,
        )
        edges_span.set(
            edges_closed=closed + superseded, edges_written=written, builder=builder.name
        )
    refresh_links_for_memory(session, memory)


def _episode_trust(episode: Episode) -> str:
    """Source trust for a memory derived from an episode.

    Capture episodes carry the trust their capture profile assigned. Any other
    episode (documents, connector content, memory_ingest) is client-submitted:
    the client may lower it to untrusted, as for direct writes, but never raise
    it above verified.
    """
    if episode.source_type == "automatic_capture":
        return trust_level(episode.extra, default="untrusted")
    return "untrusted" if trust_level(episode.extra) == "untrusted" else "verified"


# Confidence of an episode's memory until the classifier has scored it.
PROVISIONAL_CONFIDENCE = 0.5


def _episode_memory(session: Session, episode_id: UUID) -> Memory | None:
    """The newest memory derived from an episode, whatever its status."""
    return session.scalar(
        select(Memory)
        .where(Memory.episode_id == episode_id)
        .order_by(Memory.created_at.desc())
        .limit(1)
    )


def _episode_safety(episode: Episode, confidence: float) -> tuple[float, dict[str, Any]]:
    return apply_memory_safety(
        episode.content,
        confidence,
        {
            "derived_from_episode": True,
            **(
                {"provenance": episode.extra["provenance"]}
                if isinstance(episode.extra.get("provenance"), dict)
                else {}
            ),
            "capture_source_trust": _episode_trust(episode),
        },
    )


def _index_episode_before_classification(
    session: Session, episode: Episode, subject: str
) -> Memory:
    """Store and index the episode's memory with provisional labels.

    Chunking and embedding need nothing from the classifier, which can take
    tens of seconds per record with an LLM provider and indefinitely while that
    provider is down. The memory carries the episode's own sensitivity, the
    deterministic safety review of its text, the default type and a provisional
    confidence; enrich_episode replaces type and confidence, and raises
    sensitivity, once the classifier answers.
    """
    confidence, metadata = _episode_safety(episode, PROVISIONAL_CONFIDENCE)
    memory = Memory(
        episode_id=episode.id,
        organization_id=episode.organization_id,
        workspace_id=episode.workspace_id,
        project_ref=episode.project_ref,
        task_ref=episode.task_ref,
        run_ref=episode.run_ref,
        owner_principal_id=episode.owner_principal_id,
        subject=subject,
        content=episode.content,
        sensitivity=episode.sensitivity,
        confidence=confidence,
        valid_from=episode.occurred_at,
        metadata_={**metadata, "classification": {"state": "pending"}},
    )
    session.add(memory)
    session.flush()
    from albert.models import CaptureCheckpoint, CaptureEvent

    session.query(CaptureEvent).filter(CaptureEvent.episode_id == episode.id).update(
        {CaptureEvent.derived_memory_id: memory.id}, synchronize_session=False
    )
    session.query(CaptureCheckpoint).filter(CaptureCheckpoint.episode_id == episode.id).update(
        {CaptureCheckpoint.derived_memory_id: memory.id}, synchronize_session=False
    )
    index_memory_chunks(session, memory)
    return memory


def enrich_episode(session: Session, episode_id: UUID) -> None:
    from albert.control_markers import is_control_marker

    episode = session.get(Episode, episode_id)
    if episode is None or episode.deleted_at is not None or episode.enrichment_status == "complete":
        return
    if is_control_marker(episode.content):
        # Direct episodes and already queued capture jobs must also skip indexing.
        episode.enrichment_status = "complete"
        episode.enrichment_error = None
        session.commit()
        return
    if episode.extra.get("capture_promotion_decision") == "discard":
        episode.enrichment_status = "complete"
        episode.enrichment_error = None
        session.commit()
        return
    set_workspace(episode.workspace_id)
    subject = episode.content.strip().splitlines()[0][:500]
    request = BuildRequest(
        memory_id=episode.id,
        organization_id=episode.organization_id,
        workspace_id=episode.workspace_id,
        subject=subject,
        content=episode.content,
        occurred_at=episode.occurred_at,
        content_fingerprint=episode.content_hash,
    )
    memory = _episode_memory(session, episode.id)
    if memory is None:
        memory = _index_episode_before_classification(session, episode, subject)
    elif memory.status != "active":
        # Its memory was forgotten after an earlier attempt indexed it; a retry
        # must not bring the text back.
        episode.enrichment_status = "complete"
        episode.enrichment_error = None
        session.commit()
        return
    memory_id = memory.id
    session.commit()
    _release_before_model_calls(session)

    result = _classify_traced(request.content)
    builder = get_graph_builder()
    built_relationships = builder.build(request, result.relationships)

    episode = session.get(Episode, episode_id)
    if episode is not None and episode.deleted_at is not None:
        # Forgotten while the builder ran: whatever it just stored goes too.
        forget_built_graph(
            session,
            organization_id=request.organization_id,
            workspace_id=request.workspace_id,
            source_ids=[episode.id],
            episode_ids=[graphiti_episode_id(episode.id, request.content_fingerprint)],
        )
        session.commit()
        return
    if episode is None or episode.enrichment_status == "complete":
        return
    if episode.content_hash != request.content_fingerprint:
        return
    memory = session.get(Memory, memory_id, with_for_update=True)
    if memory is None or memory.status != "active":
        # Forgotten while the classifier ran: nothing of this result is kept.
        forget_built_graph(
            session,
            organization_id=request.organization_id,
            workspace_id=request.workspace_id,
            source_ids=[episode.id],
            episode_ids=[graphiti_episode_id(episode.id, request.content_fingerprint)],
        )
        episode.enrichment_status = "complete"
        episode.enrichment_error = None
        session.commit()
        return
    if memory.subject != subject or memory.content != episode.content:
        # Edited while the classifier ran, so this result describes text that is
        # gone. update_memory already queued enrichment for the current text.
        episode.enrichment_status = "complete"
        episode.enrichment_error = None
        session.commit()
        return
    event_class = episode.extra.get("capture_event_class")
    if (
        episode.source_type == "automatic_capture"
        and event_class == "user_goal"
        and result.memory_type == "request"
    ):
        # The user only asked the agent to do something: the prompt stays an
        # episode for session context, but it is not knowledge. Promotion sees
        # the decision and skips the event (see capture_promotion).
        forget_built_graph(
            session,
            organization_id=request.organization_id,
            workspace_id=request.workspace_id,
            source_ids=[episode.id],
            episode_ids=[graphiti_episode_id(episode.id, request.content_fingerprint)],
        )
        _scrub_memory(session, memory, utcnow())
        from albert.models import CaptureEvent

        session.query(CaptureEvent).filter(CaptureEvent.episode_id == episode.id).update(
            {CaptureEvent.derived_memory_id: None}, synchronize_session=False
        )
        episode.extra = {**episode.extra, "capture_promotion_decision": "discard"}
        episode.enrichment_status = "complete"
        episode.enrichment_error = None
        session.commit()
        return
    confidence, metadata = _episode_safety(episode, result.confidence)
    labelled = {
        key: value for key, value in (memory.metadata_ or {}).items() if key != "classification"
    }
    memory.metadata_ = preserve_safety_metadata(memory.metadata_, {**labelled, **metadata})
    if isinstance(event_class, str) and labelled.get("automatic_capture_promotion"):
        # Promotion ran before the classifier answered: apply its label the way
        # promotion would have, so the event class still wins where it should.
        from albert.capture_promotion import resolve_memory_type

        memory.memory_type = resolve_memory_type(event_class, episode.content, result.memory_type)
    else:
        memory.memory_type = result.memory_type
    memory.sensitivity = _highest_sensitivity(
        memory.sensitivity, episode.sensitivity, result.sensitivity
    )
    memory.confidence = confidence
    # The episode holds the same text, so it must be at least as hard to read:
    # otherwise GET /v1/episodes serves what classification just restricted.
    episode.sensitivity = memory.sensitivity
    with span("write_edges") as edges_span:
        closed, written = _apply_built_relationships(
            session,
            built_relationships,
            organization_id=episode.organization_id,
            workspace_id=episode.workspace_id,
            source_memory_id=memory.id,
            sensitivity=memory.sensitivity,
            extra_metadata={"episode_id": str(episode.id)},
            at=utcnow(),
        )
        edges_span.set(
            edges_closed=closed,
            edges_written=written,
            memory_id=str(memory.id),
            builder=builder.name,
        )
    refresh_links_for_memory(session, memory)
    episode.enrichment_status = "complete"
    episode.enrichment_error = None
