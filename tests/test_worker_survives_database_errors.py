"""The worker outlives a database that is briefly unavailable.

SQLite raises "database is locked" when the API holds the file past the busy
timeout; PostgreSQL drops connections on restart. Either is transient, and a
worker that dies on it leaves every later job pending until someone notices.
"""

from __future__ import annotations

import pytest
from sqlalchemy.exc import OperationalError

import albert.worker as worker


def test_a_transient_database_error_does_not_stop_the_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def claim_job(session, worker_id):  # type: ignore[no-untyped-def]
        calls.append("claim")
        if len(calls) == 1:
            raise OperationalError("SELECT jobs", {}, Exception("database is locked"))
        worker._stop = True
        return None

    monkeypatch.setattr(worker, "claim_job", claim_job)
    monkeypatch.setattr(worker, "housekeeping", lambda session: None)
    monkeypatch.setattr(worker.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(worker, "_stop", False)

    worker.run()

    assert calls == ["claim", "claim"]
