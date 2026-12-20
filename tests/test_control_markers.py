from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from albert.control_markers import is_control_marker
from albert.db import SessionLocal
from albert.models import CaptureEvent, Episode, Memory

from .conftest import drain_jobs


@pytest.mark.parametrize("content", ["NO_REPLY", " HEARTBEAT_OK ", "\nNO_REPLY\t"])
def test_exact_marker(content):
    assert is_control_marker(content)


@pytest.mark.parametrize(
    "content",
    ["NO REPLY", "no_reply", '"NO_REPLY"', "Use NO_REPLY when idle.", "HEARTBEAT_OK: checked", ""],
)
def test_preserve_non_markers(content):
    assert not is_control_marker(content)


@pytest.mark.anyio
@pytest.mark.parametrize("content", ["NO_REPLY", " HEARTBEAT_OK ", "\nNO_REPLY\t"])
async def test_direct_episode_never_indexed(client, content, monkeypatch):
    import albert.services as services

    def forbidden(*args, **kwargs):
        pytest.fail("control marker reached indexing or classification")

    monkeypatch.setattr(services, "_index_episode_before_classification", forbidden)
    monkeypatch.setattr(services, "_classify_traced", forbidden)
    posted = await client.post("/v1/episodes", json={"content": content})
    assert posted.status_code == 201
    eid = posted.json()["id"]
    drain_jobs()
    read = await client.get("/v1/episodes/" + eid)
    assert read.json()["content"] == content
    assert read.json()["indexing"]["state"] == "complete"
    assert read.json()["indexing"]["searchable"] is False
    assert read.json()["indexing"]["memory_id"] is None
    with SessionLocal() as session:
        assert session.scalar(select(Memory).where(Memory.episode_id == UUID(eid))) is None


@pytest.mark.anyio
@pytest.mark.parametrize("content", ["NO_REPLY", " HEARTBEAT_OK "])
async def test_capture_keeps_sequence_without_indexing_or_promotion(client, content):
    started = await client.post(
        "/v1/capture/sessions",
        json={"client_session_id": str(uuid4()), "idempotency_key": str(uuid4())},
    )
    sid = started.json()["id"]
    body = {
        "sequence": 1,
        "idempotency_key": str(uuid4()),
        "event_class": "assistant_outcome",
        "content": content,
    }
    posted = await client.post(f"/v1/capture/sessions/{sid}/events", json=body)
    assert posted.status_code == 201
    assert (await client.post(f"/v1/capture/sessions/{sid}/events", json=body)).status_code == 200
    with SessionLocal() as session:
        event = session.scalar(select(CaptureEvent).where(CaptureEvent.session_id == UUID(sid)))
        episode = session.get(Episode, event.episode_id)
        assert episode.content == content
        assert episode.enrichment_job_id is None
        eid = episode.id
    checkpoint = await client.post(
        f"/v1/capture/sessions/{sid}/checkpoints",
        json={"through_sequence": 1, "idempotency_key": str(uuid4())},
    )
    assert checkpoint.status_code == 201
    drain_jobs()
    with SessionLocal() as session:
        assert session.scalar(select(Memory).where(Memory.episode_id == eid)) is None
    assert (await client.get(f"/v1/capture/checkpoints/{checkpoint.json()['id']}")).json()[
        "promotion_status"
    ] == "complete"


@pytest.mark.anyio
async def test_mixed_content_remains_indexed(client):
    content = (
        "The idle response uses NO_REPLY; the actual deployment decision is to retain audit events."
    )
    posted = await client.post("/v1/episodes", json={"content": content})
    drain_jobs()
    read = await client.get("/v1/episodes/" + posted.json()["id"])
    assert read.json()["indexing"]["searchable"] is True
    memory = await client.get("/v1/memories/" + read.json()["indexing"]["memory_id"])
    assert memory.json()["content"] == content
