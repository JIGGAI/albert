from __future__ import annotations

import hashlib
import re
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from albert.classifier import is_request_text
from albert.control_markers import is_control_marker
from albert.memory_safety import apply_memory_safety
from albert.models import AuditEvent, CaptureCheckpoint, CaptureEvent, Episode, Memory, utcnow
from albert.recorder import current_recorder

_SENSITIVITY = ("public", "internal", "confidential", "restricted")
_DURABLE_CLASSES = {
    "assistant_outcome",
    "correction",
    "decision",
    "failure_summary",
    "pre_compaction_checkpoint",
    "selected_tool_outcome",
    "user_goal",
    "vcs_checkpoint",
}
_CHATTER = re.compile(
    r"^(?:ok(?:ay)?|thanks?|hello|hi|got it|sounds good|working on it|done)[.!\s]*$", re.I
)
# A user prompt that only steers the current turn ("thanks, keep going") states
# nothing worth remembering; anything with its own content is promoted.
_CONTINUATION = re.compile(
    r"^(?:(?:ok(?:ay)?|thanks?|thank you|great|cool|yes|sure)[,.!\s]+)*(?:please\s+)?"
    r"(?:keep (?:going|working)|continue|carry on|go ahead|proceed)"
    r"(?:\s+(?:on|with)\s+(?:this|that|it)(?:\s+task)?)?[.!\s]*$",
    re.I,
)
_PROCEDURE = re.compile(r"\b(?:steps?|procedure|runbook|how to|first.+then)\b", re.I | re.S)
_LESSON = re.compile(r"\b(?:lesson|learned|root cause|failed because|avoid)\b", re.I)
_CLAIM_PREFIX = re.compile(r"^(?:correction|decision|fact)\s*:\s*", re.I)
_CLAIM_SUBJECT = re.compile(
    r"^(.+?)\s+(?:is|are|was|were|should be|must be)\s+\S+", re.I
)


def _normalized(content: str) -> str:
    return " ".join(content.casefold().split())


def _claim_subject(content: str) -> str | None:
    claim = _CLAIM_PREFIX.sub("", content.strip())
    match = _CLAIM_SUBJECT.match(claim)
    return _normalized(match.group(1)) if match else None


def classified_type(memory: Memory | None) -> str | None:
    """The classifier's label for a memory, or None while classification is pending."""
    if memory is None:
        return None
    classification = (memory.metadata_ or {}).get("classification")
    if isinstance(classification, dict) and classification.get("state") == "pending":
        return None
    return memory.memory_type


def resolve_memory_type(event_class: str, content: str, classified: str | None) -> str:
    """The type a promoted memory gets, from its event class and the classifier's label.

    The event class wins where the adapter already knows what it captured: a
    ``decision`` event is a decision and a checkpoint is project state. A failure
    summary is a lesson only when it contains one; a transient tool error is a
    task result. Otherwise the classifier's label stands, and the keyword cues
    only fill in while it has not answered.
    """
    if event_class == "decision":
        return "decision"
    if event_class in {"vcs_checkpoint", "pre_compaction_checkpoint"}:
        return "project_state"
    if event_class == "failure_summary":
        if classified in {"lesson", "warning"} or _LESSON.search(content):
            return "lesson"
        return "task_result"
    if classified not in (None, "fact", "request"):
        return classified
    if _LESSON.search(content):
        return "lesson"
    if _PROCEDURE.search(content):
        return "procedure"
    return "fact"


def _fingerprint(event: CaptureEvent) -> str:
    # Content alone: the same statement captured as a decision and again as an
    # outcome is one memory, and the type no longer depends on the event only.
    return hashlib.sha256(_normalized(event.content).encode()).hexdigest()


def _durable(event: CaptureEvent) -> bool:
    content = event.content.strip()
    return bool(
        event.event_class in _DURABLE_CLASSES
        and len(content) >= 12
        and not is_control_marker(content)
        and not _CHATTER.match(content)
        and not (event.event_class == "user_goal" and _CONTINUATION.match(content))
    )


def _is_request(event: CaptureEvent, memory: Memory | None) -> bool:
    """A user prompt that only asked the agent to do something is not a memory.

    The classifier's ``request`` label decides once it has answered; until then,
    or without a model, the deterministic cue in the classifier module does.
    """
    if event.event_class != "user_goal":
        return False
    classified = classified_type(memory)
    if classified is not None:
        return classified == "request"
    return is_request_text(event.content)


def _promotion_metadata(
    checkpoint: CaptureCheckpoint, event: CaptureEvent, fingerprint: str
) -> dict[str, object]:
    return {
        "automatic_capture_promotion": True,
        "capture_checkpoint_id": str(checkpoint.id),
        "capture_session_id": str(checkpoint.session_id),
        "capture_event_id": str(event.id),
        "capture_event_sequence": event.sequence,
        "capture_event_class": event.event_class,
        "capture_profile_key": event.profile_key,
        "capture_profile_version": event.profile_version,
        "capture_source_trust": event.source_trust,
        "capture_retention_days": event.retention_days,
        "capture_derivative_policy": event.derivative_policy,
        "capture_promotion_fingerprint": fingerprint,
        "provenance": event.provenance,
    }


def _existing_canonical(session: Session, event: CaptureEvent, fingerprint: str) -> Memory | None:
    candidates = session.scalars(
        select(Memory).where(
            Memory.organization_id == event.organization_id,
            Memory.workspace_id == event.workspace_id,
            Memory.owner_principal_id == event.owner_principal_id,
            Memory.status == "active",
        )
    )
    return next(
        (
            memory
            for memory in candidates
            if (memory.metadata_ or {}).get("capture_promotion_fingerprint") == fingerprint
        ),
        None,
    )


def _event_memory(session: Session, event: CaptureEvent) -> Memory | None:
    if event.derived_memory_id is not None:
        memory = session.get(Memory, event.derived_memory_id)
        if memory is not None:
            return memory
    return session.scalar(
        select(Memory).where(Memory.episode_id == event.episode_id, Memory.status == "active")
    )


def _discard_memory(session: Session, event: CaptureEvent, memory: Memory | None) -> None:
    episode = session.get(Episode, event.episode_id) if event.episode_id else None
    if episode is not None:
        episode.extra = {**episode.extra, "capture_promotion_decision": "discard"}
    if memory is not None and memory.status != "deleted":
        from albert.services import _scrub_memory

        _scrub_memory(session, memory, utcnow())
    event.derived_memory_id = None


def _supersede_previous(session: Session, event: CaptureEvent, memory: Memory) -> None:
    if event.event_class != "correction":
        return
    subject = _claim_subject(event.content)
    if subject is None:
        return
    candidates = session.execute(
        select(Memory, CaptureEvent)
        .join(CaptureEvent, CaptureEvent.derived_memory_id == Memory.id)
        .where(
            CaptureEvent.session_id == event.session_id,
            CaptureEvent.sequence < event.sequence,
            Memory.status == "active",
            Memory.id != memory.id,
        )
        .order_by(CaptureEvent.sequence.desc())
    ).all()
    previous = next(
        (
            candidate_memory
            for candidate_memory, candidate_event in candidates
            if _claim_subject(candidate_event.content) == subject
        ),
        None,
    )
    if previous is None:
        return
    previous.status = "superseded"
    previous.valid_until = event.occurred_at
    previous.metadata_ = {
        **(previous.metadata_ or {}),
        "superseded_by_memory_id": str(memory.id),
        "superseded_at": event.occurred_at.isoformat(),
        "contradiction_flagged": True,
        "contradiction_memory_ids": [str(memory.id)],
    }
    memory.metadata_ = {
        **(memory.metadata_ or {}),
        "supersedes_memory_id": str(previous.id),
        "contradiction_flagged": True,
        "contradiction_memory_ids": [str(previous.id)],
    }


def promote_capture_checkpoint(session: Session, checkpoint_id: UUID) -> None:
    checkpoint = session.get(CaptureCheckpoint, checkpoint_id)
    if checkpoint is None or checkpoint.deleted_at is not None:
        return
    if checkpoint.promotion_status == "complete":
        return
    checkpoint.promotion_status = "running"
    checkpoint.promotion_error = None
    session.commit()

    checkpoint = session.get(CaptureCheckpoint, checkpoint_id)
    assert checkpoint is not None
    prior_sequence = session.scalar(
        select(CaptureCheckpoint.through_sequence)
        .where(
            CaptureCheckpoint.session_id == checkpoint.session_id,
            CaptureCheckpoint.through_sequence < checkpoint.through_sequence,
            CaptureCheckpoint.deleted_at.is_(None),
        )
        .order_by(CaptureCheckpoint.through_sequence.desc())
        .limit(1)
    ) or 0
    events = list(
        session.scalars(
            select(CaptureEvent)
            .where(
                CaptureEvent.session_id == checkpoint.session_id,
                CaptureEvent.sequence > prior_sequence,
                CaptureEvent.sequence <= checkpoint.through_sequence,
                CaptureEvent.deleted_at.is_(None),
                CaptureEvent.organization_id == checkpoint.organization_id,
                CaptureEvent.workspace_id == checkpoint.workspace_id,
                CaptureEvent.owner_principal_id == checkpoint.owner_principal_id,
            )
            .order_by(CaptureEvent.sequence)
        )
    )
    promoted: list[Memory] = []
    for event in events:
        memory = _event_memory(session, event)
        if not _durable(event):
            _discard_memory(session, event, memory)
            continue
        if memory is None:
            from albert.services import enrich_episode

            enrich_episode(session, event.episode_id)
            memory = _event_memory(session, event)
        if memory is None:
            episode = session.get(Episode, event.episode_id) if event.episode_id else None
            if episode is not None and episode.extra.get("capture_promotion_decision") == "discard":
                # The classifier labelled it a request while enriching it just now.
                event.derived_memory_id = None
                continue
            raise RuntimeError(f"capture event {event.id} has no derived memory")
        if _is_request(event, memory):
            _discard_memory(session, event, memory)
            continue
        fingerprint = _fingerprint(event)
        canonical = _existing_canonical(session, event, fingerprint)
        if canonical is not None and canonical.id != memory.id:
            _discard_memory(session, event, memory)
            event.derived_memory_id = canonical.id
            promoted.append(canonical)
            continue
        memory.memory_type = resolve_memory_type(
            event.event_class, event.content, classified_type(memory)
        )
        memory.sensitivity = max(
            memory.sensitivity, event.sensitivity, key=_SENSITIVITY.index
        )
        memory.valid_from = event.occurred_at
        memory.metadata_ = {
            **(memory.metadata_ or {}),
            **_promotion_metadata(checkpoint, event, fingerprint),
        }
        memory.confidence, memory.metadata_ = apply_memory_safety(
            memory.content,
            memory.confidence,
            memory.metadata_,
            default_trust=event.source_trust,
        )
        episode = session.get(Episode, event.episode_id) if event.episode_id else None
        if episode is not None:
            episode.extra = {**episode.extra, "capture_promotion_decision": "promote"}
        event.derived_memory_id = memory.id
        _supersede_previous(session, event, memory)
        promoted.append(memory)

    unique = {memory.id: memory for memory in promoted}
    checkpoint.derived_memory_id = promoted[-1].id if promoted else None
    checkpoint.metadata_ = {
        **checkpoint.metadata_,
        "promoted_memory_ids": [str(memory_id) for memory_id in unique],
        "promoted_count": len(unique),
        "discarded_count": len(events) - len(promoted),
    }
    checkpoint.promotion_status = "complete"
    checkpoint.promotion_error = None
    session.add(
        AuditEvent(
            organization_id=checkpoint.organization_id,
            workspace_id=checkpoint.workspace_id,
            principal_id=checkpoint.owner_principal_id,
            event_type="capture.checkpoint.completed",
            resource_type="capture_checkpoint",
            resource_id=str(checkpoint.id),
            detail={
                "through_sequence": checkpoint.through_sequence,
                "promoted_count": len(unique),
                "discarded_count": len(events) - len(promoted),
            },
        )
    )
    session.commit()
    recorder = current_recorder()
    if recorder is not None:
        recorder.note(
            capture_stage="consolidation",
            checkpoint_id=str(checkpoint.id),
            checkpoint_status="complete",
            promoted_count=len(unique),
            discarded_count=len(events) - len(promoted),
        )
