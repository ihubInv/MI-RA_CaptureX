"""Background jobs (spec 5, 11; NFR-10).

Anything longer than a second returns a job_id at once. Job state lives in
the ``jobs`` table, so a browser refresh never loses it, and a calibration
result is written in one transaction at the end of the job, so a crash part
way through never leaves a half-written profile.

Runners:
  ThreadRunner    in-process thread pool (development, single workstation)
  DramatiqRunner  Redis-backed queue with a separate ``worker`` container
"""

from __future__ import annotations

import logging
import os
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set

from sqlalchemy import select

from ..calibration.intrinsic import CalibrationError
from ..config import data_root, settings
from ..db import models as m
from ..db.repository import DomainError, job_dict, new_job_id, now, to_jsonable
from ..db.session import Database
from .events import EventHub

log = logging.getLogger(__name__)


@dataclass
class JobContext:
    job_id: str
    db: Database
    hub: EventHub
    params: Dict[str, Any]
    user_id: Optional[int]
    root: Path = field(default_factory=data_root)
    _last_push: float = 0.0
    _log: List[str] = field(default_factory=list)

    @property
    def cfg(self) -> Dict[str, Any]:
        return settings()

    def progress(self, frac: float, stage: Optional[str] = None, message: Optional[str] = None, force: bool = False) -> None:
        """Store progress and push it to the dashboard (rate-limited to 4 updates/s)."""
        t = time.time()
        if not force and t - self._last_push < 0.25 and frac < 1.0:
            return
        self._last_push = t
        with self.db.session() as s:
            j = s.get(m.Job, self.job_id)
            if j is None:
                return
            j.progress = float(max(0.0, min(1.0, frac)))
            if stage:
                j.stage = stage
            if message:
                j.message = message
            j.log = self._log[-200:]
            ev = {"type": "job_progress", **job_dict(j)}
        self.hub.publish(ev)

    def cancelled(self) -> bool:
        return self.job_id in CANCEL_REQUESTED

    def check_cancel(self) -> None:
        if self.cancelled():
            raise DomainError("CANCELLED", "stopped by the operator")

    def log(self, msg: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        self._log.append(line)
        log.info("[%s] %s", self.job_id, msg)


# Jobs the operator asked to stop. A queued one never starts; a running one stops at its next
# check (downloads check every megabyte). In-process: the thread runner only.
CANCEL_REQUESTED: Set[str] = set()


def request_cancel(job_id: str) -> None:
    CANCEL_REQUESTED.add(job_id)


Handler = Callable[[JobContext], Dict[str, Any]]
HANDLERS: Dict[str, Handler] = {}


def handler(name: str) -> Callable[[Handler], Handler]:
    def deco(fn: Handler) -> Handler:
        HANDLERS[name] = fn
        return fn

    return deco


def execute_job(db: Database, hub: EventHub, job_id: str) -> None:
    from ..spatial import jobs as _spatial_jobs  # noqa: F401 - spatial_check, spatial_update
    from . import handlers  # noqa: F401 - registers HANDLERS

    with db.session() as s:
        j = s.get(m.Job, job_id)
        if j is None or j.state != "queued":
            return  # cancelled (or already taken) before it started
        if job_id in CANCEL_REQUESTED:
            j.state, j.stage, j.finished_at = "cancelled", "cancelled", now()
            j.error = {"code": "CANCELLED", "message": "stopped by the operator before it started", "details": {}}
            CANCEL_REQUESTED.discard(job_id)
            return
        j.state = "running"
        j.started_at = now()
        jtype, params, uid = j.type, dict(j.params or {}), j.created_by
    ctx = JobContext(job_id, db, hub, params, uid)
    ctx.progress(0.0, "starting", force=True)
    try:
        fn = HANDLERS[jtype]
        result = to_jsonable(fn(ctx))
        state, error = "succeeded", None
    except (CalibrationError, DomainError) as e:
        result, state = None, "failed"
        error = {"code": e.code, "message": e.message, "details": to_jsonable(getattr(e, "details", {}))}
        ctx.log(f"failed: {e.code}: {e.message}")
    except Exception as e:  # noqa: BLE001 - report every failure to the operator
        result, state = None, "failed"
        error = {"code": "JOB_FAILED", "message": f"{type(e).__name__}: {e}", "details": {"trace": traceback.format_exc()[-4000:]}}
        ctx.log(f"failed: {type(e).__name__}: {e}")
        log.exception("job %s failed", job_id)
    if error and error.get("code") == "CANCELLED":
        state = "cancelled"
    CANCEL_REQUESTED.discard(job_id)
    with db.session() as s:
        j = s.get(m.Job, job_id)
        if j is not None:
            j.state = state
            j.result = result
            j.error = error
            j.progress = 1.0 if state == "succeeded" else j.progress
            j.stage = "done" if state == "succeeded" else "failed"
            j.finished_at = now()
            j.log = ctx._log[-200:]
            ev = {"type": "job_progress", **job_dict(j)}
    hub.publish(ev)


class ThreadRunner:
    def __init__(self, db: Database, hub: EventHub, workers: int = 2) -> None:
        self.db = db
        self.hub = hub
        self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="vrcs-job")

    def submit(self, jtype: str, params: Dict[str, Any], user_id: Optional[int]) -> Dict[str, Any]:
        jid = _create_job(self.db, jtype, params, user_id)
        self.pool.submit(execute_job, self.db, self.hub, jid)
        with self.db.session() as s:
            return job_dict(s.get(m.Job, jid))  # type: ignore[arg-type]

    def recover_interrupted(self) -> int:
        """Jobs left running by a crash or restart are marked failed, never half-applied."""
        n = 0
        with self.db.session() as s:
            for j in s.scalars(select(m.Job).where(m.Job.state.in_(["queued", "running"]))):
                j.state = "failed"
                j.error = {"code": "INTERRUPTED", "message": "the API restarted while this job was running; start it again", "details": {}}
                j.finished_at = now()
                n += 1
        return n

    def shutdown(self) -> None:
        self.pool.shutdown(wait=False, cancel_futures=True)


class DramatiqRunner:
    """Queue jobs for the ``worker`` container (docker-compose)."""

    def __init__(self, db: Database) -> None:
        from .worker import run_job  # imports dramatiq

        self.db = db
        self.actor = run_job

    def submit(self, jtype: str, params: Dict[str, Any], user_id: Optional[int]) -> Dict[str, Any]:
        jid = _create_job(self.db, jtype, params, user_id)
        self.actor.send(jid)
        with self.db.session() as s:
            return job_dict(s.get(m.Job, jid))  # type: ignore[arg-type]

    def recover_interrupted(self) -> int:
        return 0

    def shutdown(self) -> None:
        pass


def _create_job(db: Database, jtype: str, params: Dict[str, Any], user_id: Optional[int]) -> str:
    from ..spatial import jobs as _spatial_jobs  # noqa: F401
    from . import handlers  # noqa: F401

    if jtype not in HANDLERS:
        raise DomainError("BAD_JOB", f"unknown job type {jtype}")
    jid = new_job_id()
    with db.session() as s:
        s.add(m.Job(id=jid, type=jtype, state="queued", params=to_jsonable(params), created_by=user_id, log=[]))
    return jid


def make_runner(db: Database, hub: EventHub) -> Any:
    if os.environ.get("VRCS_JOB_BACKEND", "thread") == "dramatiq":
        return DramatiqRunner(db)
    return ThreadRunner(db, hub, workers=int(os.environ.get("VRCS_JOB_THREADS", "2")))
