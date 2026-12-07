from __future__ import annotations

from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select

from albert.capture_promotion import promote_capture_checkpoint
from albert.db import SessionLocal
from albert.models import CaptureCheckpoint, CaptureEvent, Episode, Job, Memory

from .conftest import create_identity, drain_jobs

pytestmark = pytest.mark.anyio


async def _capture(client: httpx.AsyncClient, events: list[tuple[str, str]]) -> UUID:
    started = await client.post(
        "/v1/capture/sessions",
        json={
            "client_session_id": f"promotion-{uuid4().hex}",
            "idempotency_key": f"promotion-{uuid4().hex}",
        },
    )
    assert started.status_code == 201, started.text
    session_id = started.json()["id"]
    for sequence, (event_class, content) in enumerate(events, 1):
        written = await client.post(
            f"/v1/capture/sessions/{session_id}/events",
            json={
                "sequence": sequence,
                "idempotency_key": f"event-{sequence}-{uuid4().hex}",
                "event_class": event_class,
                "content": content,
            },
        )
        assert written.status_code == 201, written.text
    checkpoint = await client.post(
        f"/v1/capture/sessions/{session_id}/checkpoints",
        json={"through_sequence": len(events), "idempotency_key": f"cp-{uuid4().hex}"},
    )
    assert checkpoint.status_code == 201, checkpoint.text
    assert checkpoint.json()["promotion_status"] == "pending"
    return UUID(checkpoint.json()["id"])


async def test_checkpoint_filters_deduplicates_types_and_supersedes(
    client: httpx.AsyncClient,
) -> None:
    checkpoint_id = await _capture(
        client,
        [
            ("user_goal", "Thanks, please keep working on this task."),
            ("decision", "Decision: the deployment region is us-east-1."),
            ("decision", "  decision: THE deployment region is us-east-1.  "),
            ("correction", "Correction: the deployment region is eu-west-1."),
            (
                "assistant_outcome",
                "Procedure: first run the migration, then verify the health endpoint.",
            ),
        ],
    )
    drain_jobs()

    status = await client.get(f"/v1/capture/checkpoints/{checkpoint_id}")
    assert status.status_code == 200
    assert status.json()["promotion_status"] == "complete"
    assert status.json()["promotion_error"] is None

    with SessionLocal() as session:
        checkpoint = session.get(CaptureCheckpoint, checkpoint_id)
        assert checkpoint is not None
        assert checkpoint.promotion_status == "complete"
        assert checkpoint.promotion_error is None
        assert checkpoint.metadata_["promoted_count"] == 3
        events = list(
            session.scalars(
                select(CaptureEvent)
                .where(CaptureEvent.session_id == checkpoint.session_id)
                .order_by(CaptureEvent.sequence)
            )
        )
        assert events[0].derived_memory_id is None
        assert events[1].derived_memory_id == events[2].derived_memory_id
        memories = list(
            session.scalars(
                select(Memory).where(
                    Memory.organization_id == checkpoint.organization_id,
                    Memory.metadata_["automatic_capture_promotion"].as_boolean().is_(True),
                )
            )
        )
        by_type = {memory.memory_type: memory for memory in memories}
        assert {"decision", "fact", "procedure"} <= set(by_type)
        assert by_type["decision"].status == "superseded"
        assert by_type["decision"].valid_until == events[3].occurred_at
        assert by_type["fact"].metadata_["supersedes_memory_id"] == str(
            by_type["decision"].id
        )
        assert by_type["procedure"].metadata_["capture_source_trust"] == "untrusted"
        assert by_type["procedure"].metadata_["capture_event_id"] == str(events[4].id)

        active_before = session.scalar(
            select(Job).where(Job.id == checkpoint.promotion_job_id)
        ).status
        assert active_before == "complete"
        promote_capture_checkpoint(session, checkpoint.id)
        assert checkpoint.promotion_status == "complete"


async def test_correction_supersedes_matching_claim_not_intervening_memory(
    client: httpx.AsyncClient,
) -> None:
    checkpoint_id = await _capture(
        client,
        [
            ("decision", "Decision: the deployment region is us-east-1."),
            (
                "assistant_outcome",
                "Procedure: first rotate logs, then verify disk usage.",
            ),
            ("correction", "Correction: the deployment region is eu-west-1."),
        ],
    )
    drain_jobs()

    with SessionLocal() as session:
        checkpoint = session.get(CaptureCheckpoint, checkpoint_id)
        assert checkpoint is not None
        events = list(
            session.scalars(
                select(CaptureEvent)
                .where(CaptureEvent.session_id == checkpoint.session_id)
                .order_by(CaptureEvent.sequence)
            )
        )
        original = session.get(Memory, events[0].derived_memory_id)
        intervening = session.get(Memory, events[1].derived_memory_id)
        correction = session.get(Memory, events[2].derived_memory_id)
        assert original is not None
        assert intervening is not None
        assert correction is not None
        assert original.status == "superseded"
        assert original.valid_until == events[2].occurred_at
        assert intervening.status == "active"
        assert intervening.valid_until is None
        assert correction.metadata_["supersedes_memory_id"] == str(original.id)
        assert intervening.metadata_.get("superseded_by_memory_id") is None


async def test_same_content_isolated_by_tenant() -> None:
    identity_a = create_identity("promotion-a")
    identity_b = create_identity("promotion-b")
    checkpoint_ids: list[UUID] = []
    for key, _organization, _workspace in (identity_a, identity_b):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=__import__("albert.api", fromlist=["app"]).app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {key}"},
        ) as tenant_client:
            checkpoint_ids.append(
                await _capture(
                    tenant_client,
                    [("decision", "Decision: use exactly one tenant-local canonical memory.")],
                )
            )
    drain_jobs()
    with SessionLocal() as session:
        checkpoints = [session.get(CaptureCheckpoint, value) for value in checkpoint_ids]
        assert all(
            value is not None and value.promotion_status == "complete" for value in checkpoints
        )
        assert checkpoints[0].organization_id != checkpoints[1].organization_id  # type: ignore[union-attr]
        assert checkpoints[0].derived_memory_id != checkpoints[1].derived_memory_id  # type: ignore[union-attr]


async def test_user_goal_with_content_is_promoted_and_continuations_are_not(
    client: httpx.AsyncClient,
) -> None:
    checkpoint_id = await _capture(
        client,
        [
            ("user_goal", "Book the offsite with Devon in Sonoma; he is vegetarian."),
            ("user_goal", "ok, go ahead"),
            ("user_goal", "Thanks! Please continue with it."),
        ],
    )
    drain_jobs()

    with SessionLocal() as session:
        checkpoint = session.get(CaptureCheckpoint, checkpoint_id)
        assert checkpoint is not None
        assert checkpoint.promotion_status == "complete"
        assert checkpoint.metadata_["promoted_count"] == 1
        events = list(
            session.scalars(
                select(CaptureEvent)
                .where(CaptureEvent.session_id == checkpoint.session_id)
                .order_by(CaptureEvent.sequence)
            )
        )
        assert events[1].derived_memory_id is None
        assert events[2].derived_memory_id is None
        memory = session.get(Memory, events[0].derived_memory_id)
        assert memory is not None
        assert memory.status == "active"
        assert "vegetarian" in memory.content
        assert memory.metadata_["capture_event_class"] == "user_goal"
        # The default profile trusts what the user typed; assistant output is not.
        assert memory.metadata_["capture_source_trust"] == "verified"
        assert events[0].source_trust == "verified"


async def test_user_prompts_that_only_steer_the_agent_are_not_memories(
    client: httpx.AsyncClient,
) -> None:
    checkpoint_id = await _capture(
        client,
        [
            ("user_goal", "Can you check the worker logs for the failing enrichment job?"),
            ("user_goal", "Proceed with the TenHost SDR knowledge audit."),
            ("user_goal", "Remember that Devon is vegetarian and prefers morning meetings."),
        ],
    )
    drain_jobs()

    with SessionLocal() as session:
        checkpoint = session.get(CaptureCheckpoint, checkpoint_id)
        assert checkpoint is not None
        assert checkpoint.promotion_status == "complete"
        assert checkpoint.metadata_["promoted_count"] == 1
        assert checkpoint.metadata_["discarded_count"] == 2
        events = list(
            session.scalars(
                select(CaptureEvent)
                .where(CaptureEvent.session_id == checkpoint.session_id)
                .order_by(CaptureEvent.sequence)
            )
        )
        assert events[0].derived_memory_id is None
        assert events[1].derived_memory_id is None
        kept = session.get(Memory, events[2].derived_memory_id)
        assert kept is not None and kept.status == "active"
        assert kept.memory_type == "preference"
        for event in events[:2]:
            # The prompt stays an episode for session context; its memory is gone.
            episode = session.get(Episode, event.episode_id)
            assert episode is not None and episode.deleted_at is None
            assert episode.extra["capture_promotion_decision"] == "discard"
            assert episode.enrichment_status == "complete"
            remaining = list(
                session.scalars(
                    select(Memory).where(
                        Memory.episode_id == event.episode_id, Memory.status == "active"
                    )
                )
            )
            assert remaining == []


async def test_failure_summary_is_a_lesson_only_when_it_contains_one(
    client: httpx.AsyncClient,
) -> None:
    checkpoint_id = await _capture(
        client,
        [
            ("failure_summary", "Codex turn interrupted by the user."),
            (
                "failure_summary",
                "Deploy failed because the migration lock was still held; "
                "root cause: a stale advisory lock from the aborted run.",
            ),
        ],
    )
    drain_jobs()

    with SessionLocal() as session:
        checkpoint = session.get(CaptureCheckpoint, checkpoint_id)
        assert checkpoint is not None and checkpoint.promotion_status == "complete"
        events = list(
            session.scalars(
                select(CaptureEvent)
                .where(CaptureEvent.session_id == checkpoint.session_id)
                .order_by(CaptureEvent.sequence)
            )
        )
        transient = session.get(Memory, events[0].derived_memory_id)
        lesson = session.get(Memory, events[1].derived_memory_id)
        assert transient is not None and transient.memory_type == "task_result"
        assert lesson is not None and lesson.memory_type == "lesson"


async def test_promotion_keeps_the_classifier_label(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import albert.services as services
    from albert.classifier import Classification

    def model(text: str) -> Classification:
        label = "goal" if "launch" in text else "request"
        return Classification(memory_type=label, sensitivity="internal", confidence=0.9)

    monkeypatch.setattr(services, "classify", model)
    checkpoint_id = await _capture(
        client,
        [
            # No keyword cue: only the model knows this is a goal, and it must stand.
            ("assistant_outcome", "Ship the HairMX migration before the January launch."),
            # The deterministic cue misses this prompt; the model's label discards it.
            ("user_goal", "The HairMX migration status and where we stopped, in one paragraph."),
            # A decision event is a decision whatever the model says.
            ("decision", "Decision: the HairMX launch is on the January calendar."),
        ],
    )
    drain_jobs()

    with SessionLocal() as session:
        checkpoint = session.get(CaptureCheckpoint, checkpoint_id)
        assert checkpoint is not None and checkpoint.promotion_status == "complete"
        assert checkpoint.metadata_["promoted_count"] == 2
        events = list(
            session.scalars(
                select(CaptureEvent)
                .where(CaptureEvent.session_id == checkpoint.session_id)
                .order_by(CaptureEvent.sequence)
            )
        )
        goal = session.get(Memory, events[0].derived_memory_id)
        assert goal is not None and goal.memory_type == "goal"
        assert events[1].derived_memory_id is None
        decision = session.get(Memory, events[2].derived_memory_id)
        assert decision is not None and decision.memory_type == "decision"


async def test_explicit_writes_are_never_relabelled_as_requests(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import albert.services as services
    from albert.classifier import Classification

    monkeypatch.setattr(
        services,
        "classify",
        lambda text: Classification(memory_type="request", sensitivity="internal", confidence=0.9),
    )
    created = await client.post(
        "/v1/memories", json={"content": "Can you check the worker logs every morning?"}
    )
    assert created.status_code == 201, created.text
    drain_jobs()
    with SessionLocal() as session:
        memory = session.get(Memory, UUID(created.json()["id"]))
        assert memory is not None
        assert memory.status == "active"
        assert memory.memory_type == "fact"


@pytest.mark.parametrize(
    ("event_class", "content", "classified", "expected"),
    [
        ("decision", "We go with us-east-1.", "fact", "decision"),
        ("vcs_checkpoint", "Committed the migration.", "fact", "project_state"),
        ("failure_summary", "Turn interrupted by the user.", "fact", "task_result"),
        ("failure_summary", "Turn interrupted by the user.", "lesson", "lesson"),
        ("failure_summary", "Deploy failed because the lock was held.", None, "lesson"),
        ("user_goal", "Devon prefers morning meetings.", "preference", "preference"),
        ("assistant_outcome", "Procedure: first migrate, then verify.", None, "procedure"),
        ("assistant_outcome", "Procedure: first migrate, then verify.", "fact", "procedure"),
        ("assistant_outcome", "The ledger lives in Rigel.", "request", "fact"),
        ("assistant_outcome", "The ledger lives in Rigel.", None, "fact"),
    ],
)
def test_resolve_memory_type(
    event_class: str, content: str, classified: str | None, expected: str
) -> None:
    from albert.capture_promotion import resolve_memory_type

    assert resolve_memory_type(event_class, content, classified) == expected
