from __future__ import annotations

import logging
import os
import signal
import socket
import time
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from albert.capture_promotion import promote_capture_checkpoint
from albert.capture_retention import expire_capture_events
from albert.chatgpt_oauth import provider_wait_seconds as chatgpt_wait_seconds
from albert.config import get_settings
from albert.db import SessionLocal
from albert.graph_builders import get_graph_builder
from albert.links import process_recall_traces
from albert.models import (
    AuditEvent,
    CaptureCheckpoint,
    Episode,
    Job,
    MemoryRecall,
    ResourceLock,
    Trace,
    WorkingMemory,
    utcnow,
)
from albert.openclaw_llm import provider_wait_seconds as openclaw_wait_seconds
from albert.services import MAX_JOB_ATTEMPTS, enrich_episode, enrich_memory
from albert.trace_writer import get_trace_writer
from albert.tracing import traced_job

logger = logging.getLogger("albert.worker")
_stop = False
RECALL_BATCH = 500
RECALL_BATCHES_PER_PASS = 10


def _stop_handler(_signum, _frame) -> None:  # type: ignore[no-untyped-def]
    global _stop
    _stop = True


def claim_job(session: Session, worker_id: str) -> Job | None:
    now = utcnow()
    statement = (
        select(Job)
        .where(Job.status == "pending", Job.available_at <= now)
        .order_by(Job.created_at)
        .limit(1)
    )
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        statement = statement.with_for_update(skip_locked=True)
    job = session.scalar(statement)
    if job is None:
        return None
    job.status = "running"
    job.locked_at = now
    job.locked_by = worker_id
    job.attempts += 1
    session.commit()
    session.refresh(job)
    return job


def process_job(session: Session, job: Job) -> None:
    try:
        with traced_job(job):
            if job.job_type == "enrich_memory":
                revision_at = job.payload.get("revision_at")
                enrich_memory(
                    session,
                    UUID(job.payload["memory_id"]),
                    revision_at=datetime.fromisoformat(revision_at) if revision_at else None,
                    expected_fingerprint=job.payload.get("content_fingerprint"),
                )
            elif job.job_type == "enrich_episode":
                enrich_episode(session, UUID(job.payload["episode_id"]))
            elif job.job_type == "promote_capture_checkpoint":
                promote_capture_checkpoint(session, UUID(job.payload["checkpoint_id"]))
            elif job.job_type == "graph_forget":
                workspace = job.payload.get("workspace_id")
                get_graph_builder().forget(
                    job.organization_id,
                    UUID(workspace) if workspace else None,
                    [UUID(value) for value in job.payload["source_ids"]],
                    job.payload["episode_ids"],
                )
            elif job.job_type == "graph_forget_scope":
                get_graph_builder().forget_scope(
                    job.organization_id, UUID(job.payload["workspace_id"])
                )
            else:
                raise ValueError(f"Unknown job type: {job.job_type}")
        job.status = "complete"
        job.last_error = None
        session.commit()
    except Exception as exc:
        session.rollback()
        job = session.get(Job, job.id)
        if job is None:
            raise
        job.last_error = f"{type(exc).__name__}: {exc}"[:10_000]
        wait = chatgpt_wait_seconds(exc)
        if wait is None:
            wait = openclaw_wait_seconds(exc)
        if wait is not None:
            # Waiting on the LLM provider (ChatGPT sign-in or usage limit, or an
            # OpenClaw gateway that is down or refusing its token), not a fault
            # in this job: keep its retries for real failures.
            job.attempts = max(0, job.attempts - 1)
            job.status = "pending"
            job.available_at = utcnow() + timedelta(seconds=wait)
            session.commit()
            logger.warning(
                "Job waiting for the LLM provider",
                extra={
                    "job_id": str(job.id),
                    "job_type": job.job_type,
                    "error": type(exc).__name__,
                },
            )
            return
        if job.attempts >= MAX_JOB_ATTEMPTS:
            job.status = "failed"
            if job.job_type == "enrich_episode":
                episode = session.get(Episode, UUID(job.payload["episode_id"]))
                if episode is not None:
                    episode.enrichment_status = "failed"
                    episode.enrichment_error = job.last_error
            elif job.job_type == "promote_capture_checkpoint":
                checkpoint = session.get(CaptureCheckpoint, UUID(job.payload["checkpoint_id"]))
                if checkpoint is not None:
                    checkpoint.promotion_status = "failed"
                    checkpoint.promotion_error = job.last_error
                    session.add(
                        AuditEvent(
                            organization_id=checkpoint.organization_id,
                            workspace_id=checkpoint.workspace_id,
                            principal_id=checkpoint.owner_principal_id,
                            event_type="capture.checkpoint.failed",
                            resource_type="capture_checkpoint",
                            resource_id=str(checkpoint.id),
                            detail={
                                "through_sequence": checkpoint.through_sequence,
                                "failure_type": (job.last_error or "unknown").split(":", 1)[0][
                                    :100
                                ],
                            },
                        )
                    )
        else:
            job.status = "pending"
            job.available_at = utcnow() + timedelta(seconds=min(300, 2**job.attempts))
        session.commit()
        logger.exception("Job failed", extra={"job_id": str(job.id), "job_type": job.job_type})


def housekeeping(session: Session) -> None:
    now = utcnow()
    expired_ids = list(
        session.scalars(
            select(WorkingMemory.id).where(
                WorkingMemory.status == "active", WorkingMemory.expires_at <= now
            )
        )
    )
    session.query(WorkingMemory).filter(
        WorkingMemory.status == "active", WorkingMemory.expires_at <= now
    ).update({WorkingMemory.status: "expired", WorkingMemory.completed_at: now})
    if expired_ids:
        session.query(ResourceLock).filter(
            ResourceLock.working_memory_id.in_(expired_ids),
            ResourceLock.released_at.is_(None),
        ).update({ResourceLock.released_at: now}, synchronize_session=False)
    session.query(Job).filter(
        Job.status == "running", Job.locked_at < now - timedelta(minutes=15)
    ).update({Job.status: "pending", Job.locked_at: None, Job.locked_by: None})
    retention = timedelta(days=get_settings().trace_retention_days)
    session.query(Trace).filter(Trace.started_at < now - retention).delete(
        synchronize_session=False
    )
    session.query(MemoryRecall).filter(MemoryRecall.recalled_at < now - retention).delete(
        synchronize_session=False
    )
    expire_capture_events(session, now=now)
    session.commit()
    try:
        for _ in range(RECALL_BATCHES_PER_PASS):
            if process_recall_traces(session) < RECALL_BATCH:
                break
    except Exception:  # derived data; never stop the worker over it
        session.rollback()
        logger.exception("recall processing failed")


def run() -> None:
    global _stop
    logging.basicConfig(level=getattr(logging, get_settings().log_level.upper(), logging.INFO))
    signal.signal(signal.SIGTERM, _stop_handler)
    signal.signal(signal.SIGINT, _stop_handler)
    worker_id = f"{socket.gethostname()}:{os.getpid()}"
    last_housekeeping = 0.0
    logger.info("Albert worker started", extra={"worker_id": worker_id})
    while not _stop:
        try:
            with SessionLocal() as session:
                if time.monotonic() - last_housekeeping > get_settings().housekeeping_seconds:
                    housekeeping(session)
                    last_housekeeping = time.monotonic()
                job = claim_job(session, worker_id)
                if job is not None:
                    process_job(session, job)
                    continue
        except OperationalError:
            # The database was busy or briefly away (a SQLite lock, a PostgreSQL
            # restart). The job stays pending; the next pass claims it.
            logger.warning("database unavailable; retrying", exc_info=True)
        time.sleep(get_settings().worker_poll_seconds)
    get_trace_writer().stop()
    logger.info("Albert worker stopped")


if __name__ == "__main__":
    run()
