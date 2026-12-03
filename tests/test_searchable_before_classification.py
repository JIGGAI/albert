"""A stored record is searchable before the classifier has answered.

Classification can take tens of seconds per record with an LLM provider, and
indefinitely while that provider is down. Chunking and embedding need none of
its output, so they must not wait for it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

import albert.services as services
import albert.worker as worker
from albert.api import app
from albert.classifier import Classification, heuristic_classify
from albert.db import SessionLocal
from albert.models import Episode, Job, Memory, MemoryChunk

from .conftest import drain_jobs

pytestmark = pytest.mark.anyio


def _process_one() -> None:
    with SessionLocal() as session:
        job = worker.claim_job(session, "test-worker")
        assert job is not None
        worker.process_job(session, job)


def _memories_for(episode_id: str) -> list[Memory]:
    with SessionLocal() as session:
        return list(session.scalars(select(Memory).where(Memory.episode_id == UUID(episode_id))))


def _during_classification(
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    probe: Callable[[TestClient], Any],
    result: Callable[[str], Classification] = heuristic_classify,
) -> dict[str, Any]:
    """Run `probe` against the live API at the moment the classifier is called."""
    seen: dict[str, Any] = {"calls": 0}

    def classifier(text: str) -> Classification:
        seen["calls"] += 1
        with TestClient(app, headers={"Authorization": f"Bearer {key}"}) as sync_client:
            seen["probe"] = probe(sync_client)
        return result(text)

    monkeypatch.setattr(services, "classify", classifier)
    return seen


async def test_episode_is_searchable_while_the_classifier_is_running(
    client: httpx.AsyncClient, identity: tuple[str, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    drain_jobs()
    created = await client.post(
        "/v1/episodes", json={"content": "Altair calibrates the north relay."}
    )
    episode_id = created.json()["id"]

    def probe(sync_client: TestClient) -> dict[str, Any]:
        search = sync_client.post("/v1/search", json={"query": "Altair north relay"}).json()
        episode = sync_client.get(f"/v1/episodes/{episode_id}").json()
        return {"hits": search["hits"], "indexing": episode["indexing"]}

    seen = _during_classification(monkeypatch, identity[0], probe)
    drain_jobs()

    assert seen["calls"] == 1
    indexing = seen["probe"]["indexing"]
    assert indexing["searchable"] is True
    assert indexing["state"] == "running"
    assert indexing["memory_id"]
    assert any(hit["memory_id"] == indexing["memory_id"] for hit in seen["probe"]["hits"])

    after = (await client.get(f"/v1/episodes/{episode_id}")).json()["indexing"]
    assert after["state"] == "complete" and after["memory_id"] == indexing["memory_id"]


async def test_episode_stays_searchable_when_the_classifier_fails(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    drain_jobs()
    created = await client.post("/v1/episodes", json={"content": "Deneb archives the tide tables."})
    episode_id = created.json()["id"]

    def unavailable(text: str) -> Classification:
        raise RuntimeError("classifier provider is down")

    monkeypatch.setattr(services, "classify", unavailable)
    _process_one()

    indexing = (await client.get(f"/v1/episodes/{episode_id}")).json()["indexing"]
    assert indexing["searchable"] is True
    assert indexing["state"] == "retrying"
    search = await client.post("/v1/search", json={"query": "Deneb tide tables"})
    assert any(hit["memory_id"] == indexing["memory_id"] for hit in search.json()["hits"])

    monkeypatch.setattr(services, "classify", heuristic_classify)
    with SessionLocal() as session:
        for job in session.scalars(select(Job).where(Job.status == "pending")):
            job.available_at = services.utcnow()
        session.commit()
    drain_jobs()

    after = (await client.get(f"/v1/episodes/{episode_id}")).json()["indexing"]
    assert after["state"] == "complete"
    memories = _memories_for(episode_id)
    assert [str(memory.id) for memory in memories] == [indexing["memory_id"]]


async def test_classifier_result_is_applied_to_the_already_searchable_memory(
    client: httpx.AsyncClient, identity: tuple[str, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    drain_jobs()
    created = await client.post(
        "/v1/episodes",
        json={"content": "Rigel holds the payroll ledger.", "sensitivity": "internal"},
    )
    episode_id = created.json()["id"]

    def probe(sync_client: TestClient) -> dict[str, Any]:
        memory = _memories_for(episode_id)[0]
        return {"type": memory.memory_type, "sensitivity": memory.sensitivity}

    def model_result(text: str) -> Classification:
        return Classification(
            memory_type="decision",
            sensitivity="confidential",
            confidence=0.4,
            entities=[],
            relationships=[],
        )

    seen = _during_classification(monkeypatch, identity[0], probe, model_result)
    drain_jobs()

    assert seen["probe"] == {"type": "fact", "sensitivity": "internal"}
    (memory,) = _memories_for(episode_id)
    assert memory.memory_type == "decision"
    assert memory.sensitivity == "confidential"
    assert memory.confidence == pytest.approx(0.4)
    assert memory.metadata_["derived_from_episode"] is True
    assert memory.metadata_["embedding"]["chunks"] >= 1
    with SessionLocal() as session:
        episode = session.get(Episode, memory.episode_id)
        assert episode is not None and episode.sensitivity == "confidential"
        chunks = session.scalar(
            select(func.count()).select_from(MemoryChunk).where(MemoryChunk.memory_id == memory.id)
        )
    assert chunks >= 1


async def test_episode_deleted_while_classifying_does_not_come_back(
    client: httpx.AsyncClient, identity: tuple[str, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    drain_jobs()
    created = await client.post("/v1/episodes", json={"content": "Spica keeps the harbour codes."})
    episode_id = created.json()["id"]

    def probe(sync_client: TestClient) -> int:
        return sync_client.delete(f"/v1/episodes/{episode_id}").status_code

    seen = _during_classification(monkeypatch, identity[0], probe)
    drain_jobs()

    assert seen["probe"] == 204
    memories = _memories_for(episode_id)
    assert memories and all(memory.status == "deleted" for memory in memories)
    assert all("Spica" not in memory.content for memory in memories)
    search = await client.post("/v1/search", json={"query": "Spica harbour codes"})
    assert search.json()["hits"] == []


async def test_explicit_memory_has_vectors_while_the_classifier_is_running(
    client: httpx.AsyncClient, identity: tuple[str, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    drain_jobs()
    created = await client.post(
        "/v1/memories", json={"subject": "Relay", "content": "Mizar relays the dawn signal."}
    )
    memory_id = created.json()["id"]

    def probe(sync_client: TestClient) -> int:
        with SessionLocal() as session:
            return session.scalar(
                select(func.count())
                .select_from(MemoryChunk)
                .where(MemoryChunk.memory_id == UUID(memory_id))
            )

    seen = _during_classification(monkeypatch, identity[0], probe)
    drain_jobs()

    assert seen["calls"] == 1
    assert seen["probe"] >= 1
