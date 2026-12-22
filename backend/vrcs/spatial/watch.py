"""Optional periodic spatial check (settings.yaml ``spatial.watch``).

Every ``interval_min`` minutes, while there is an approved baseline, the API
queues a ``spatial_check`` job (live-stream frames of the fixed targets). A
check is skipped while the previous one is still queued or running. Admins
can switch it on or off at run time from the Spatial page; the setting in
settings.yaml is the value after a restart.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
from dataclasses import dataclass
from typing import Any, Dict, Optional

from ..db import models as m
from ..db import repository as repo

log = logging.getLogger("vrcs.spatial")


@dataclass
class WatchState:
    enabled: bool = False
    interval_min: float = 30.0
    last_job_id: Optional[str] = None
    last_started: Optional[dt.datetime] = None
    last_error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        nxt = None
        if self.enabled:
            base = self.last_started or dt.datetime.now(dt.timezone.utc)
            nxt = (base + dt.timedelta(minutes=self.interval_min)).isoformat() if self.last_started else "within a minute"
        return {"enabled": self.enabled, "interval_min": self.interval_min, "last_job_id": self.last_job_id,
                "last_started": self.last_started.isoformat() if self.last_started else None,
                "next": nxt, "last_error": self.last_error}


def _busy(state: Any, job_id: Optional[str]) -> bool:
    if not job_id:
        return False
    with state.db.session() as s:
        j = s.get(m.Job, job_id)
        return j is not None and j.state in ("queued", "running")


def tick(state: Any, w: WatchState) -> Optional[str]:
    """Queue one spatial check if due. Returns the job id when one was queued."""
    now = dt.datetime.now(dt.timezone.utc)
    if not w.enabled or _busy(state, w.last_job_id):
        return None
    if w.last_started and now - w.last_started < dt.timedelta(minutes=w.interval_min):
        return None
    with state.db.session() as s:
        if repo.active_profile(s) is None:
            return None
    job = state.runner.submit("spatial_check", {"trigger": "watch"}, None)
    w.last_job_id, w.last_started, w.last_error = job["job_id"], now, None
    log.info("periodic spatial check queued: %s", job["job_id"])
    return job["job_id"]


async def run(state: Any, w: WatchState, poll_s: float = 60.0) -> None:
    while True:
        try:
            await asyncio.to_thread(tick, state, w)
        except Exception as e:  # noqa: BLE001 - the watch must keep running
            w.last_error = str(e)
            log.exception("periodic spatial check failed to start")
        await asyncio.sleep(poll_s)
