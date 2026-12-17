"""Dramatiq worker entry point: ``dramatiq vrcs.jobs.worker`` (docker-compose ``worker`` service)."""

from __future__ import annotations

import os

import dramatiq  # type: ignore[import-not-found]
from dramatiq.brokers.redis import RedisBroker  # type: ignore[import-not-found]

from ..db.session import Database
from .events import hub
from .runner import execute_job

dramatiq.set_broker(RedisBroker(url=os.environ.get("VRCS_REDIS_URL", "redis://redis:6379/0")))
_db = None


def _database() -> Database:
    global _db
    if _db is None:
        _db = Database(create=False)
    return _db


@dramatiq.actor(max_retries=0, time_limit=6 * 3600 * 1000, queue_name="vrcs")
def run_job(job_id: str) -> None:
    execute_job(_database(), hub, job_id)
