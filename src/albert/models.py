from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from albert.config import get_settings
from albert.db import Base, VectorOrJSON


def utcnow() -> datetime:
    return datetime.now(UTC)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class Organization(Base, TimestampMixin):
    __tablename__ = "organizations"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200), unique=True)


class Workspace(Base, TimestampMixin):
    __tablename__ = "workspaces"
    __table_args__ = (UniqueConstraint("organization_id", "name"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(200))


class Principal(Base, TimestampMixin):
    __tablename__ = "principals"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    principal_type: Mapped[str] = mapped_column(String(32), default="agent")
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class APIKey(Base, TimestampMixin):
    __tablename__ = "api_keys"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    principal_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("principals.id", ondelete="CASCADE"), index=True
    )
    prefix: Mapped[str] = mapped_column(String(24), unique=True, index=True)
    key_hash: Mapped[bytes] = mapped_column(LargeBinary(32))
    name: Mapped[str] = mapped_column(String(200), default="default")
    capabilities: Mapped[list[str]] = mapped_column(JSON, default=list)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    principal: Mapped[Principal] = relationship()


class ConnectionLink(Base, TimestampMixin):
    """A single-use invitation that mints one scoped API key when redeemed.

    Only the token's digest is stored; the link itself is shown once.
    """

    __tablename__ = "connection_links"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    created_by_principal_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("principals.id", ondelete="SET NULL")
    )
    token_hash: Mapped[bytes] = mapped_column(LargeBinary(32), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    capabilities: Mapped[list[str]] = mapped_column(JSON, default=list)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set for a native-adapter setup link (the agent family it was issued for);
    # None for a plain connection link. The two are redeemed by different routes.
    adapter_family: Mapped[str | None] = mapped_column(String(32))
    api_key_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("api_keys.id", ondelete="SET NULL")
    )


class OAuthClient(Base, TimestampMixin):
    """An OAuth client registered dynamically (RFC 7591) to use the MCP server."""

    __tablename__ = "oauth_clients"

    client_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    client_name: Mapped[str] = mapped_column(String(200))
    client_uri: Mapped[str | None] = mapped_column(String(500))
    redirect_uris: Mapped[list[str]] = mapped_column(JSON, default=list)


class OAuthAuthorizationCode(Base, TimestampMixin):
    """A pending authorization code and the sealed credential it will release once."""

    __tablename__ = "oauth_authorization_codes"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    code_hash: Mapped[bytes] = mapped_column(LargeBinary(32), unique=True)
    client_id: Mapped[str] = mapped_column(String(500), index=True)
    redirect_uri: Mapped[str] = mapped_column(String(2000))
    code_challenge: Mapped[str] = mapped_column(String(128))
    scope: Mapped[str | None] = mapped_column(String(200))
    resource: Mapped[str | None] = mapped_column(String(2000))
    api_key_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("api_keys.id", ondelete="SET NULL")
    )
    credential: Mapped[bytes] = mapped_column(LargeBinary)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class Episode(Base, TimestampMixin):
    __tablename__ = "episodes"
    __table_args__ = (
        Index(
            "uq_episodes_scope_content_source",
            "organization_id",
            "workspace_id",
            "owner_principal_id",
            "content_hash",
            "source_uri",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_episodes_scope", "organization_id", "workspace_id", "project_ref"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(index=True)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    project_ref: Mapped[str | None] = mapped_column(String(300), index=True)
    task_ref: Mapped[str | None] = mapped_column(String(300), index=True)
    run_ref: Mapped[str | None] = mapped_column(String(300), index=True)
    owner_principal_id: Mapped[uuid.UUID] = mapped_column(index=True)
    source_type: Mapped[str] = mapped_column(String(64), default="explicit")
    source_uri: Mapped[str] = mapped_column(String(1000), default="")
    content: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    sensitivity: Mapped[str] = mapped_column(String(32), default="internal")
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    enrichment_status: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    enrichment_error: Mapped[str | None] = mapped_column(Text)
    # The job indexing this episode, so callers can see queued vs retrying vs failed.
    enrichment_job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("jobs.id", ondelete="SET NULL")
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    extra: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class CaptureProfile(Base, TimestampMixin):
    """An immutable, tenant-scoped version of server capture policy."""

    __tablename__ = "capture_profiles"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "scope_key",
            "profile_key",
            "version",
            name="uq_capture_profiles_scope_key_version",
        ),
        Index("ix_capture_profiles_scope_key", "organization_id", "workspace_id", "profile_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(index=True)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    scope_key: Mapped[str] = mapped_column(String(36))
    profile_key: Mapped[str] = mapped_column(String(100))
    version: Mapped[int] = mapped_column(Integer)
    allowed_event_classes: Mapped[list[str]] = mapped_column(JSON, default=list)
    metadata_allowlists: Mapped[dict[str, list[str]]] = mapped_column(JSON, default=dict)
    event_bounds: Mapped[dict[str, dict[str, int]]] = mapped_column(JSON, default=dict)
    sensitivity_floor: Mapped[str] = mapped_column(String(32), default="internal")
    source_trust: Mapped[str] = mapped_column(String(32), default="untrusted")
    retention_days: Mapped[int] = mapped_column(Integer, default=30)
    raw_body_policy: Mapped[str] = mapped_column(String(16), default="deny")
    secret_policy: Mapped[str] = mapped_column(String(16), default="reject")
    derivative_policy: Mapped[str] = mapped_column(String(16), default="cascade")
    deny_reasons: Mapped[dict[str, str]] = mapped_column(JSON, default=dict)
    # Overrides source_trust for individual event classes (e.g. user_goal).
    event_source_trust: Mapped[dict[str, str]] = mapped_column(JSON, default=dict)


class CaptureSession(Base, TimestampMixin):
    """A principal-owned automatic-capture stream."""

    __tablename__ = "capture_sessions"
    __table_args__ = (
        UniqueConstraint(
            "owner_principal_id", "client_session_id", name="uq_capture_sessions_principal_client"
        ),
        UniqueConstraint(
            "owner_principal_id", "idempotency_key", name="uq_capture_sessions_principal_key"
        ),
        Index("ix_capture_sessions_scope", "organization_id", "workspace_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(index=True)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    owner_principal_id: Mapped[uuid.UUID] = mapped_column(index=True)
    client_session_id: Mapped[str] = mapped_column(String(300))
    idempotency_key: Mapped[str] = mapped_column(String(200))
    request_hash: Mapped[str] = mapped_column(String(64))
    contract_version: Mapped[str] = mapped_column(String(16), default="1")
    profile_key: Mapped[str] = mapped_column(String(100), default="safe-default")
    local_event_classes: Mapped[list[str] | None] = mapped_column(JSON)
    local_metadata_allowlists: Mapped[dict[str, list[str]] | None] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(24), default="active", index=True)
    last_sequence: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    end_idempotency_key: Mapped[str | None] = mapped_column(String(200))
    metadata_: Mapped[dict[str, Any]] = mapped_column("metadata", JSON, default=dict)
    provenance: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    project_identity: Mapped[str | None] = mapped_column(String(64), index=True)
    source_commit: Mapped[str | None] = mapped_column(String(128), index=True)
    branch_ref: Mapped[str | None] = mapped_column(String(300), index=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CaptureEvent(Base, TimestampMixin):
    """One ordered, canonical event in a capture session."""

    __tablename__ = "capture_events"
    __table_args__ = (
        UniqueConstraint("session_id", "sequence", name="uq_capture_events_session_sequence"),
        UniqueConstraint("session_id", "idempotency_key", name="uq_capture_events_session_key"),
        Index("ix_capture_events_scope", "organization_id", "workspace_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("capture_sessions.id", ondelete="CASCADE"), index=True
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(index=True)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    owner_principal_id: Mapped[uuid.UUID] = mapped_column(index=True)
    sequence: Mapped[int] = mapped_column(Integer)
    idempotency_key: Mapped[str] = mapped_column(String(200))
    request_hash: Mapped[str] = mapped_column(String(64))
    contract_version: Mapped[str] = mapped_column(String(16), default="1")
    event_class: Mapped[str] = mapped_column(String(64), index=True)
    profile_key: Mapped[str] = mapped_column(String(100), default="safe-default")
    profile_version: Mapped[int] = mapped_column(Integer, default=1)
    policy_decision: Mapped[str] = mapped_column(String(16), default="allow")
    sensitivity: Mapped[str] = mapped_column(String(32), default="internal")
    source_trust: Mapped[str] = mapped_column(String(32), default="untrusted")
    retention_days: Mapped[int] = mapped_column(Integer, default=30)
    body_kind: Mapped[str] = mapped_column(String(16), default="summary")
    screening_decision: Mapped[str] = mapped_column(String(16), default="clean")
    screening_reasons: Mapped[list[str]] = mapped_column(JSON, default=list)
    derivative_policy: Mapped[str] = mapped_column(String(16), default="cascade")
    content: Mapped[str] = mapped_column(Text)
    metadata_: Mapped[dict[str, Any]] = mapped_column("metadata", JSON, default=dict)
    provenance: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    project_identity: Mapped[str | None] = mapped_column(String(64), index=True)
    source_commit: Mapped[str | None] = mapped_column(String(128), index=True)
    branch_ref: Mapped[str | None] = mapped_column(String(300), index=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    episode_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("episodes.id", ondelete="SET NULL"), index=True
    )
    derived_memory_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("memories.id", ondelete="SET NULL"), index=True
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CaptureCheckpoint(Base, TimestampMixin):
    """A retry-safe marker linking a session position to durable memory records."""

    __tablename__ = "capture_checkpoints"
    __table_args__ = (
        UniqueConstraint(
            "session_id", "through_sequence", name="uq_capture_checkpoints_session_sequence"
        ),
        UniqueConstraint(
            "session_id", "idempotency_key", name="uq_capture_checkpoints_session_key"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("capture_sessions.id", ondelete="CASCADE"), index=True
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(index=True)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    owner_principal_id: Mapped[uuid.UUID] = mapped_column(index=True)
    through_sequence: Mapped[int] = mapped_column(Integer)
    idempotency_key: Mapped[str] = mapped_column(String(200))
    request_hash: Mapped[str] = mapped_column(String(64))
    contract_version: Mapped[str] = mapped_column(String(16), default="1")
    episode_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("episodes.id", ondelete="SET NULL"), index=True
    )
    derived_memory_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("memories.id", ondelete="SET NULL"), index=True
    )
    promotion_status: Mapped[str] = mapped_column(String(24), default="pending", index=True)
    promotion_error: Mapped[str | None] = mapped_column(Text)
    promotion_job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("jobs.id", ondelete="SET NULL"), index=True
    )
    metadata_: Mapped[dict[str, Any]] = mapped_column("metadata", JSON, default=dict)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Memory(Base, TimestampMixin):
    __tablename__ = "memories"
    __table_args__ = (
        Index("ix_memories_scope", "organization_id", "workspace_id", "project_ref"),
        Index("ix_memories_type", "organization_id", "memory_type"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    episode_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("episodes.id", ondelete="SET NULL"), index=True
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(index=True)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    project_ref: Mapped[str | None] = mapped_column(String(300), index=True)
    task_ref: Mapped[str | None] = mapped_column(String(300), index=True)
    run_ref: Mapped[str | None] = mapped_column(String(300), index=True)
    owner_principal_id: Mapped[uuid.UUID] = mapped_column(index=True)
    subject: Mapped[str] = mapped_column(String(500), default="")
    content: Mapped[str] = mapped_column(Text)
    memory_type: Mapped[str] = mapped_column(String(64), default="fact")
    sensitivity: Mapped[str] = mapped_column(String(32), default="internal")
    confidence: Mapped[float] = mapped_column(Float, default=1.0)
    status: Mapped[str] = mapped_column(String(32), default="active", index=True)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Model that produced this memory's chunk embeddings; None until enriched.
    embedding_model: Mapped[str | None] = mapped_column(String(300))
    metadata_: Mapped[dict[str, Any]] = mapped_column("metadata", JSON, default=dict)


class ProfileMaterialization(Base, TimestampMixin):
    """Current rebuildable standing profile for one scoped principal."""

    __tablename__ = "profile_materializations"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "workspace_scope",
            "principal_id",
            name="uq_profile_materializations_scope_principal",
        ),
        Index("ix_profile_materializations_scope", "organization_id", "workspace_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column()
    workspace_id: Mapped[uuid.UUID | None] = mapped_column()
    workspace_scope: Mapped[str] = mapped_column(String(36))
    principal_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("principals.id", ondelete="CASCADE"), index=True
    )
    schema_version: Mapped[str] = mapped_column(String(32))
    bucket_config: Mapped[dict[str, list[str]]] = mapped_column(JSON)
    source_digest: Mapped[str] = mapped_column(String(64))
    assertion_count: Mapped[int] = mapped_column(Integer, default=0)
    built_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ProfileAssertion(Base):
    """One current derived assertion; safe to drop and deterministically rebuild."""

    __tablename__ = "profile_assertions"
    __table_args__ = (
        UniqueConstraint(
            "materialization_id", "ordinal", name="uq_profile_assertions_materialization_ordinal"
        ),
        Index("ix_profile_assertions_scope", "organization_id", "workspace_id", "principal_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    materialization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("profile_materializations.id", ondelete="CASCADE"), index=True
    )
    organization_id: Mapped[uuid.UUID] = mapped_column()
    workspace_id: Mapped[uuid.UUID | None] = mapped_column()
    principal_id: Mapped[uuid.UUID] = mapped_column()
    ordinal: Mapped[int] = mapped_column(Integer)
    bucket: Mapped[str] = mapped_column(String(64), index=True)
    value: Mapped[str] = mapped_column(Text)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    trust: Mapped[str] = mapped_column(String(32))
    confidence: Mapped[float] = mapped_column(Float)
    sensitivity: Mapped[str] = mapped_column(String(32), index=True)
    citations: Mapped[list[str]] = mapped_column(JSON)
    decay_multiplier: Mapped[float] = mapped_column(Float, default=1.0)
    decay_reason: Mapped[str] = mapped_column(String(100), default="fresh")
    assertion_key: Mapped[str | None] = mapped_column(String(64), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    decision_state: Mapped[str] = mapped_column(String(24), default="derived")
    suppressed: Mapped[bool] = mapped_column(Boolean, default=False)


class ProfileBucketPolicy(Base, TimestampMixin):
    """Immutable version of an organization/workspace profile bucket policy."""

    __tablename__ = "profile_bucket_policies"
    __table_args__ = (
        UniqueConstraint("organization_id", "workspace_scope", "version"),
        UniqueConstraint("organization_id", "workspace_scope", "idempotency_key"),
        Index("ix_profile_bucket_policies_scope", "organization_id", "workspace_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(index=True)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    workspace_scope: Mapped[str] = mapped_column(String(36))
    version: Mapped[int] = mapped_column(Integer)
    buckets: Mapped[dict[str, list[str]]] = mapped_column(JSON)
    idempotency_key: Mapped[str] = mapped_column(String(200))
    request_digest: Mapped[str] = mapped_column(String(64))
    actor_principal_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("principals.id", ondelete="RESTRICT")
    )


class ProfileAssertionHistory(Base, TimestampMixin):
    """Actor-attributed append-only correction/suppression history."""

    __tablename__ = "profile_assertion_history"
    __table_args__ = (
        UniqueConstraint("organization_id", "idempotency_key"),
        Index("ix_profile_assertion_history_scope", "organization_id", "principal_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(index=True)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    principal_id: Mapped[uuid.UUID] = mapped_column(index=True)
    assertion_id: Mapped[uuid.UUID] = mapped_column(index=True)
    assertion_key: Mapped[str] = mapped_column(String(64), index=True)
    action: Mapped[str] = mapped_column(String(24))
    version: Mapped[int] = mapped_column(Integer)
    prior_value: Mapped[str] = mapped_column(Text)
    new_value: Mapped[str] = mapped_column(Text)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    trust: Mapped[str] = mapped_column(String(32))
    confidence: Mapped[float] = mapped_column(Float)
    sensitivity: Mapped[str] = mapped_column(String(32), index=True)
    decision_state: Mapped[str] = mapped_column(String(24))
    citations: Mapped[list[str]] = mapped_column(JSON)
    actor_principal_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("principals.id", ondelete="RESTRICT")
    )
    idempotency_key: Mapped[str] = mapped_column(String(200))
    request_digest: Mapped[str] = mapped_column(String(64))


class FactEvolution(Base, TimestampMixin):
    """Immutable classification and review history for one evidence delivery."""

    __tablename__ = "fact_evolutions"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "principal_id",
            "idempotency_key",
            name="uq_fact_evolutions_principal_key",
        ),
        Index(
            "ix_fact_evolutions_scope",
            "organization_id",
            "workspace_id",
            "principal_id",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(index=True)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    principal_id: Mapped[uuid.UUID] = mapped_column(index=True)
    idempotency_key: Mapped[str] = mapped_column(String(200))
    request_digest: Mapped[str] = mapped_column(String(64))
    evidence_memory_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("memories.id", ondelete="SET NULL"), index=True
    )
    fact_memory_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("memories.id", ondelete="SET NULL"), index=True
    )
    result_memory_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("memories.id", ondelete="SET NULL"), index=True
    )
    relation: Mapped[str] = mapped_column(String(24))
    decision: Mapped[str] = mapped_column(String(24))
    state: Mapped[str] = mapped_column(String(24), index=True)
    rationale_code: Mapped[str] = mapped_column(String(100))
    review_reason: Mapped[str | None] = mapped_column(String(100))
    impact: Mapped[str] = mapped_column(String(16))
    source_trust: Mapped[str] = mapped_column(String(16))
    confidence_ceiling: Mapped[float] = mapped_column(Float)
    effective_confidence: Mapped[float] = mapped_column(Float)
    effective_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    effective_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    citations: Mapped[list[str]] = mapped_column(JSON)
    reviewed_by_principal_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("principals.id", ondelete="SET NULL")
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DecayPolicy(Base, TimestampMixin):
    """Immutable version of tenant-scoped retrieval aging policy."""

    __tablename__ = "decay_policies"
    __table_args__ = (
        UniqueConstraint(
            "organization_id", "workspace_scope", "version", name="uq_decay_policy_version"
        ),
        Index("ix_decay_policies_scope", "organization_id", "workspace_id", "active"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(index=True)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    workspace_scope: Mapped[str] = mapped_column(String(36))
    version: Mapped[int] = mapped_column(Integer)
    rules: Mapped[dict[str, Any]] = mapped_column(JSON)
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_by_principal_id: Mapped[uuid.UUID] = mapped_column(index=True)
    rollback_of_version: Mapped[int | None] = mapped_column(Integer)


class DecayState(Base, TimestampMixin):
    """Rebuildable effective decay state; canonical memory content is untouched."""

    __tablename__ = "decay_states"
    __table_args__ = (
        UniqueConstraint("memory_id", name="uq_decay_states_memory"),
        Index("ix_decay_states_scope", "organization_id", "workspace_id", "stale"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    memory_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("memories.id", ondelete="CASCADE"), index=True
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(index=True)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    policy_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("decay_policies.id", ondelete="CASCADE"), index=True
    )
    policy_version: Mapped[int] = mapped_column(Integer)
    rule_class: Mapped[str] = mapped_column(String(64))
    freshness_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    evaluated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    age_days: Mapped[float] = mapped_column(Float)
    score_multiplier: Mapped[float] = mapped_column(Float)
    stale: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    protected: Mapped[bool] = mapped_column(Boolean, default=False)
    reason: Mapped[str] = mapped_column(String(100))


class MemoryChunk(Base):
    """A retrievable slice of a memory with its embedding.

    Derived and rebuildable: enrichment replaces a memory's chunks wholesale.
    organization_id and workspace_id are denormalized so the vector index can
    be filtered without a join.
    """

    __tablename__ = "memory_chunks"
    __table_args__ = (
        UniqueConstraint("memory_id", "chunk_index", name="uq_memory_chunks_memory_index"),
        Index("ix_memory_chunks_scope_model", "organization_id", "embedding_model"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    memory_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("memories.id", ondelete="CASCADE"), index=True
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(index=True)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    chunk_index: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float] | None] = mapped_column(
        VectorOrJSON(get_settings().embedding_dimensions)
    )
    embedding_model: Mapped[str] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Entity(Base, TimestampMixin):
    __tablename__ = "entities"
    __table_args__ = (
        # One entity per name in a scope: the type is an attribute the classifier
        # may refine, not part of the identity (migration 0022).
        Index(
            "uq_entities_scope_name",
            "organization_id",
            "workspace_id",
            "canonical_name",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_entities_scope", "organization_id", "workspace_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(index=True)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    canonical_name: Mapped[str] = mapped_column(String(500))
    display_name: Mapped[str] = mapped_column(String(500))
    entity_type: Mapped[str] = mapped_column(String(100), default="concept")
    description: Mapped[str] = mapped_column(Text, default="")
    confidence: Mapped[float] = mapped_column(Float, default=1.0)
    metadata_: Mapped[dict[str, Any]] = mapped_column("metadata", JSON, default=dict)


class Relationship(Base, TimestampMixin):
    __tablename__ = "relationships"
    __table_args__ = (
        Index("ix_relationships_scope", "organization_id", "workspace_id"),
        Index("ix_relationships_nodes", "source_entity_id", "target_entity_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(index=True)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    source_entity_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("entities.id", ondelete="CASCADE"), index=True
    )
    target_entity_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("entities.id", ondelete="CASCADE"), index=True
    )
    relation_type: Mapped[str] = mapped_column(String(100), index=True)
    sensitivity: Mapped[str] = mapped_column(String(32), default="internal", index=True)
    source_memory_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("memories.id", ondelete="SET NULL"), index=True
    )
    confidence: Mapped[float] = mapped_column(Float, default=1.0)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    metadata_: Mapped[dict[str, Any]] = mapped_column("metadata", JSON, default=dict)

    source: Mapped[Entity] = relationship(foreign_keys=[source_entity_id])
    target: Mapped[Entity] = relationship(foreign_keys=[target_entity_id])


class WorkingMemory(Base, TimestampMixin):
    __tablename__ = "working_memories"
    __table_args__ = (UniqueConstraint("organization_id", "task_id"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(index=True)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    owner_principal_id: Mapped[uuid.UUID] = mapped_column(index=True)
    task_id: Mapped[str] = mapped_column(String(300))
    description: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), default="active", index=True)
    progress: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    resource_type: Mapped[str | None] = mapped_column(String(100))
    resource_ref: Mapped[str | None] = mapped_column(String(500))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consolidation_notes: Mapped[str | None] = mapped_column(Text)
    # The task-record episode written when the task finished, if any.
    record_episode_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("episodes.id", ondelete="SET NULL"), index=True
    )


class ResourceLock(Base, TimestampMixin):
    __tablename__ = "resource_locks"
    __table_args__ = (UniqueConstraint("organization_id", "resource_type", "resource_ref"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(index=True)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    owner_principal_id: Mapped[uuid.UUID] = mapped_column(index=True)
    working_memory_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("working_memories.id", ondelete="CASCADE"), index=True
    )
    resource_type: Mapped[str] = mapped_column(String(100))
    resource_ref: Mapped[str] = mapped_column(String(500))
    fence: Mapped[int] = mapped_column(Integer, default=1)
    token_hash: Mapped[bytes] = mapped_column(LargeBinary(32))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Job(Base, TimestampMixin):
    __tablename__ = "jobs"
    __table_args__ = (Index("ix_jobs_claim", "status", "available_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(index=True)
    job_type: Mapped[str] = mapped_column(String(100), index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    locked_by: Mapped[str | None] = mapped_column(String(200))
    last_error: Mapped[str | None] = mapped_column(Text)


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_timeline", "organization_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(index=True)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    principal_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    event_type: Mapped[str] = mapped_column(String(100), index=True)
    resource_type: Mapped[str | None] = mapped_column(String(100))
    resource_id: Mapped[str | None] = mapped_column(String(200))
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Trace(Base):
    """One recorded request or worker job; spans are embedded JSON.

    Holds ids, scores and timings only. Memory content never enters this table.
    """

    __tablename__ = "traces"
    __table_args__ = (
        Index("ix_traces_started", "started_at", "id"),
        Index("ix_traces_written", "written_at", "id"),
        Index("ix_traces_org_started", "organization_id", "started_at"),
        Index("ix_traces_org_workspace_started", "organization_id", "workspace_id", "started_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(16), index=True)
    name: Mapped[str] = mapped_column(String(200), index=True)
    organization_id: Mapped[uuid.UUID | None] = mapped_column()
    principal_id: Mapped[uuid.UUID | None] = mapped_column()
    # The key's workspace for a request, the record's for a job; None when organization-wide.
    workspace_id: Mapped[uuid.UUID | None] = mapped_column()
    status: Mapped[str] = mapped_column(String(16), index=True)
    http_status: Mapped[int | None] = mapped_column(Integer)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Insertion time: rows land in completion order, so the live feed and
    # Last-Event-ID cursor key on this, never on started_at.
    written_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    duration_ms: Mapped[float] = mapped_column(Float, default=0.0)
    summary: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    spans: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)


class MemoryLink(Base, TimestampMixin):
    """A derived connection between two memories; rebuildable from chunks and traces.

    kind `similar` and `recalled` are stored once per pair with the smaller id as
    the source; `sequence` runs from the earlier entry to the later one.
    """

    __tablename__ = "memory_links"
    __table_args__ = (
        UniqueConstraint(
            "source_memory_id", "target_memory_id", "kind", name="uq_memory_links_pair_kind"
        ),
        Index("ix_memory_links_scope", "organization_id", "workspace_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(index=True)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column()
    source_memory_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("memories.id", ondelete="CASCADE"), index=True
    )
    target_memory_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("memories.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(24), index=True)
    weight: Mapped[float] = mapped_column(Float, default=1.0)
    count: Mapped[int] = mapped_column(Integer, default=1)


class MemoryRecall(Base):
    """One memory returned by one counted search. Query text only, never content."""

    __tablename__ = "memory_recalls"
    __table_args__ = (
        UniqueConstraint("trace_id", "memory_id", name="uq_memory_recalls_trace_memory"),
        Index("ix_memory_recalls_memory_time", "memory_id", "recalled_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    memory_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("memories.id", ondelete="CASCADE"))
    organization_id: Mapped[uuid.UUID] = mapped_column(index=True)
    trace_id: Mapped[uuid.UUID] = mapped_column(index=True)
    recalled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    rank: Mapped[int] = mapped_column(Integer)
    query: Mapped[str] = mapped_column(String(500), default="")
    principal_id: Mapped[uuid.UUID | None] = mapped_column()


class MemoryStat(Base):
    """Running recall totals per memory; the map sizes nodes by this."""

    __tablename__ = "memory_stats"

    memory_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("memories.id", ondelete="CASCADE"), primary_key=True
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(index=True)
    recall_count: Mapped[int] = mapped_column(Integer, default=0)
    last_recalled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class ConsoleState(Base):
    """Small key/value store for derived-data cursors."""

    __tablename__ = "console_state"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
