"""Camera health polling (spec 6; FR-02, FR-03, NFR-07).

Health rules:
  Online    ping replies and /system returns 200 within the timeout
  Degraded  ping replies but the API times out or errors on N polls in a row
  Offline   no ping reply on N polls in a row
  Optics changed is a separate flag: focus or zoom differs from the active
  baseline by more than the tolerance. It never claims the camera moved.

The poller has no database or web code: it hands each status to a callback.
"""

from __future__ import annotations

import asyncio
import logging
import platform
import shutil
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional
from urllib.parse import urlparse

import httpx

from ..config import CameraConfig
from .blackmagic_api import BlackmagicCamera, CameraSnapshot

log = logging.getLogger(__name__)


class Health(str, Enum):
    UNKNOWN = "unknown"
    ONLINE = "online"
    DEGRADED = "degraded"
    OFFLINE = "offline"


@dataclass
class HealthTracker:
    fail_count: int = 3
    state: Health = Health.UNKNOWN
    ping_fails: int = 0
    api_fails: int = 0

    def update(self, ping_ok: bool, api_ok: bool) -> Health:
        if ping_ok and api_ok:
            self.ping_fails = self.api_fails = 0
            self.state = Health.ONLINE
        elif ping_ok:
            self.ping_fails = 0
            self.api_fails += 1
            if self.api_fails >= self.fail_count:
                self.state = Health.DEGRADED
        else:
            self.ping_fails += 1
            self.api_fails = 0
            if self.ping_fails >= self.fail_count:
                self.state = Health.OFFLINE
        return self.state


async def icmp_ping(host: str, timeout_s: float) -> bool:
    if platform.system() == "Windows":
        args = ["ping", "-n", "1", "-w", str(int(timeout_s * 1000)), host]
    else:
        args = ["ping", "-c", "1", "-W", str(max(1, int(round(timeout_s)))), host]
    try:
        proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        return await asyncio.wait_for(proc.wait(), timeout_s + 1.0) == 0
    except (OSError, asyncio.TimeoutError):
        return False


async def tcp_ping(host: str, port: int, timeout_s: float) -> bool:
    try:
        _r, w = await asyncio.wait_for(asyncio.open_connection(host, port), timeout_s)
        w.close()
        return True
    except (OSError, asyncio.TimeoutError):
        return False


@dataclass
class CameraStatus:
    camera_id: str
    state: Health
    ts: float
    snapshot: Optional[CameraSnapshot]
    optics_changed: bool = False
    optics_reasons: List[str] = field(default_factory=list)
    ping_ok: bool = False

    def to_dict(self) -> Dict[str, Any]:
        s = self.snapshot
        return {
            "camera_id": self.camera_id,
            "state": self.state.value,
            "ts": self.ts,
            "ping_ok": self.ping_ok,
            "optics_changed": self.optics_changed,
            "optics_reasons": self.optics_reasons,
            "firmware": s.firmware if s else None,
            "codec": s.codec if s else None,
            "resolution": s.resolution if s else None,
            "frame_rate": s.frame_rate if s else None,
            "focus": s.lens.focus_normalised if s else None,
            "zoom": s.lens.zoom_mm if s else None,
            "iris": s.lens.iris_fstop if s else None,
            "recording": s.recording if s else None,
            "timecode": s.timecode if s else None,
            "reference_locked": s.reference_locked if s else None,
            "latency_ms": s.latency_ms if s else None,
        }


StatusCallback = Callable[[CameraStatus, bool], Awaitable[None]]


class Poller:
    """Polls every camera every ``interval_s`` and reports each status (changed or not)."""

    def __init__(
        self,
        cameras: List[CameraConfig],
        on_status: StatusCallback,
        interval_s: float = 10.0,
        timeout_s: float = 2.0,
        fail_count: int = 3,
        ping_method: str = "auto",
        baseline_lens: Optional[Callable[[], Mapping[str, Mapping[str, Optional[float]]]]] = None,
        optics_tolerance: Optional[Mapping[str, float]] = None,
        client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self.cameras = {c.id: c for c in cameras}
        self.on_status = on_status
        self.interval_s = interval_s
        self.timeout_s = timeout_s
        self.trackers = {c.id: HealthTracker(fail_count) for c in cameras}
        self.last: Dict[str, CameraStatus] = {}
        self.baseline_lens = baseline_lens or (lambda: {})
        self.optics_tolerance = optics_tolerance or {"focus_normalised": 0.005, "zoom_mm": 0.5}
        if ping_method == "auto":
            ping_method = "icmp" if shutil.which("ping") else "tcp"
        self.ping_method = ping_method
        self._own_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout_s)
        self._clients = {
            c.id: BlackmagicCamera(c.id, c.ip, timeout_s, base_url=c.base_url, client=self._client,
                               raw_ok=self._own_client) for c in cameras
        }
        self._task: Optional["asyncio.Task[None]"] = None
        self._wake: Optional[asyncio.Event] = None  # created on the running loop (py3.9)

    def client(self, cam_id: str) -> BlackmagicCamera:
        return self._clients[cam_id]

    async def _reachable(self, cam: CameraConfig) -> bool:
        if cam.api_base:  # simulator: the simulator answers its own reachability probe
            u = urlparse(cam.api_base)
            try:
                r = await self._client.get(f"{u.scheme}://{u.netloc}{u.path.split('/control')[0]}/_ping", timeout=self.timeout_s)
                return r.status_code == 200
            except httpx.HTTPError:
                return False
        if self.ping_method == "icmp":
            return await icmp_ping(cam.ip, self.timeout_s)
        return await tcp_ping(cam.ip, 80, self.timeout_s)

    async def poll_camera(self, cam_id: str) -> CameraStatus:
        cam = self.cameras[cam_id]
        snap, ping_ok = await asyncio.gather(self._clients[cam_id].snapshot(), self._reachable(cam))
        if snap.ok:
            ping_ok = True  # an answering API proves the host is reachable
        state = self.trackers[cam_id].update(ping_ok, snap.ok)
        st = CameraStatus(cam_id, state, time.time(), snap if snap.ok else None, ping_ok=ping_ok)
        base = (self.baseline_lens() or {}).get(cam_id)
        if snap.ok and base:
            st.optics_reasons = _optics_reasons(snap, base, self.optics_tolerance)
            st.optics_changed = bool(st.optics_reasons)
        return st

    async def poll_all(self) -> Dict[str, CameraStatus]:
        results = await asyncio.gather(*(self.poll_camera(c) for c in self.cameras), return_exceptions=True)
        out: Dict[str, CameraStatus] = {}
        for cam_id, r in zip(self.cameras, results):
            if isinstance(r, BaseException):
                log.exception("poll failed for %s", cam_id, exc_info=r)
                continue
            prev = self.last.get(cam_id)
            changed = prev is None or prev.state != r.state or prev.optics_changed != r.optics_changed or _recording(prev) != _recording(r)
            self.last[cam_id] = r
            out[cam_id] = r
            try:
                await self.on_status(r, changed)
            except Exception:  # noqa: BLE001 - a bad callback must not stop polling
                log.exception("status callback failed for %s", cam_id)
        return out

    async def run(self) -> None:
        self._wake = asyncio.Event()
        while True:
            t0 = time.monotonic()
            await self.poll_all()
            delay = max(0.0, self.interval_s - (time.monotonic() - t0))
            try:
                await asyncio.wait_for(self._wake.wait(), delay)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()

    def poll_now(self) -> None:
        """POST /api/cameras/refresh: skip the rest of the current wait."""
        if self._wake is not None:
            self._wake.set()

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self.run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        if self._own_client:
            await self._client.aclose()


def _recording(s: CameraStatus) -> Optional[bool]:
    return s.snapshot.recording if s.snapshot else None


def _optics_reasons(snap: CameraSnapshot, base: Mapping[str, Optional[float]], tol: Mapping[str, float]) -> List[str]:
    out = []
    f_now, f_base = snap.lens.focus_normalised, base.get("focus_normalised")
    if f_now is not None and f_base is not None and abs(f_now - f_base) > tol.get("focus_normalised", 0.005):
        out.append(f"focus {f_now:.4f} vs baseline {f_base:.4f}")
    z_now, z_base = snap.lens.zoom_mm, base.get("zoom_mm")
    if z_now is not None and z_base is not None and abs(z_now - z_base) > tol.get("zoom_mm", 0.5):
        out.append(f"zoom {z_now:.1f} mm vs baseline {z_base:.1f} mm")
    return out
