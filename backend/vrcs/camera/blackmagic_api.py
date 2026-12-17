"""Async client for the Blackmagic Camera Control REST API (spec 6).

Checked against the firmware OpenAPI files in docs/camera_api/openapi/:

* ``PUT /transports/0/record`` is deprecated there. Recording starts with
  ``POST /transports/0/record`` and stops with ``POST /transports/0/stop``;
  the deprecated PUT is only a fallback for older firmware.
* ``/lens/focus`` returns ``normalised`` only; ``/lens/zoom`` returns
  ``focalLength`` (mm) and ``normalised``; ``/lens/iris`` returns
  ``apertureStop``, ``apertureNumber`` and ``normalised``.
* ``/camera/timingReferenceLock`` and ``/transports/0/timecode/source``
  tell whether sync was in place for a session (spec 2, 7).
* ``GET /clips`` lists clips on the active disk. There is no download
  endpoint in this API version (see ``download_clip``).
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import httpx


_ANCHOR = (time.time(), time.perf_counter())


def precise_now() -> float:
    """time.time() with sub-ms resolution (Windows time.time() steps by 15.6 ms)."""
    return _ANCHOR[0] + (time.perf_counter() - _ANCHOR[1])


class CameraAPIError(Exception):
    def __init__(self, cam_id: str, path: str, status: Optional[int], message: str) -> None:
        super().__init__(f"{cam_id} {path}: {message}")
        self.cam_id = cam_id
        self.path = path
        self.status = status


class NotSupported(CameraAPIError):
    """501 (not implemented on this device) or 404 (no such endpoint on this firmware)."""


@dataclass
class LensState:
    focus_normalised: Optional[float] = None
    zoom_mm: Optional[float] = None
    zoom_normalised: Optional[float] = None
    iris_fstop: Optional[float] = None
    iris_normalised: Optional[float] = None


@dataclass
class CameraSnapshot:
    """What the poller records per camera per cycle (FR-02, FR-03)."""

    cam_id: str
    ok: bool
    latency_ms: Optional[float] = None
    product_name: Optional[str] = None
    device_name: Optional[str] = None
    firmware: Optional[str] = None
    codec: Optional[str] = None
    resolution: Optional[List[int]] = None  # [width, height] as the camera records it
    sensor_resolution: Optional[List[int]] = None
    frame_rate: Optional[str] = None
    lens: LensState = field(default_factory=LensState)
    recording: Optional[bool] = None
    timecode: Optional[str] = None
    timecode_source: Optional[str] = None
    reference_locked: Optional[bool] = None
    errors: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _num(v: Any) -> Optional[float]:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


class BlackmagicCamera:
    def __init__(
        self,
        cam_id: str,
        ip: str = "",
        timeout: float = 2.0,
        base_url: Optional[str] = None,
        client: Optional[httpx.AsyncClient] = None,
        raw_ok: Optional[bool] = None,
    ) -> None:
        self.cam_id = cam_id
        self.base = (base_url or f"http://{ip}/control/api/v1").rstrip("/")
        self._own_client = client is None
        # The clock measurement may open its own sockets to the camera (much less jitter than
        # httpx). True for a client this class or the poller made; a client passed in by a test
        # (in-process transport) keeps the httpx path.
        self.raw_ok = self._own_client if raw_ok is None else raw_ok
        self.http = client or httpx.AsyncClient(timeout=timeout)
        self.timeout = timeout

    async def close(self) -> None:
        if self._own_client:
            await self.http.aclose()

    async def __aenter__(self) -> "BlackmagicCamera":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    # -- raw calls -------------------------------------------------------
    async def _request(self, method: str, path: str, body: Optional[dict] = None) -> httpx.Response:
        try:
            r = await self.http.request(method, f"{self.base}{path}", json=body, timeout=self.timeout)
        except httpx.TimeoutException as e:
            raise CameraAPIError(self.cam_id, path, None, "timeout") from e
        except httpx.HTTPError as e:
            raise CameraAPIError(self.cam_id, path, None, f"{type(e).__name__}: {e}") from e
        if r.status_code in (404, 405, 501):
            raise NotSupported(self.cam_id, path, r.status_code, "not supported by this camera/firmware")
        if r.status_code >= 400:
            raise CameraAPIError(self.cam_id, path, r.status_code, r.text[:200])
        return r

    async def get(self, path: str) -> Dict[str, Any]:
        r = await self._request("GET", path)
        return r.json() if r.content else {}

    async def put(self, path: str, body: dict) -> None:
        await self._request("PUT", path, body)

    async def post(self, path: str, body: Optional[dict] = None) -> None:
        await self._request("POST", path, body)

    # -- reads -------------------------------------------------------------
    async def system(self) -> Dict[str, Any]:
        return await self.get("/system")

    async def product(self) -> Dict[str, Any]:
        return await self.get("/system/product")

    async def format(self) -> Dict[str, Any]:
        return await self.get("/system/format")

    async def lens(self) -> LensState:
        focus, zoom, iris = await asyncio.gather(
            self._try("/lens/focus"), self._try("/lens/zoom"), self._try("/lens/iris")
        )
        return LensState(
            focus_normalised=_num((focus or {}).get("normalised")),
            zoom_mm=_num((zoom or {}).get("focalLength")),
            zoom_normalised=_num((zoom or {}).get("normalised")),
            iris_fstop=_num((iris or {}).get("apertureStop")),
            iris_normalised=_num((iris or {}).get("normalised")),
        )

    async def exposure(self) -> Dict[str, Any]:
        iso, shutter, wb = await asyncio.gather(
            self._try("/video/iso"), self._try("/video/shutter"), self._try("/video/whiteBalance")
        )
        return {"iso": iso, "shutter": shutter, "white_balance": wb}

    async def clips(self) -> List[Dict[str, Any]]:
        return list((await self.get("/clips")).get("clips", []))

    async def media_workingset(self) -> Dict[str, Any]:
        return await self.get("/media/workingset")

    async def _try(self, path: str, errors: Optional[Dict[str, str]] = None) -> Optional[Dict[str, Any]]:
        try:
            return await self.get(path)
        except NotSupported:
            return None
        except CameraAPIError as e:
            if errors is not None:
                errors[path] = str(e)
            return None

    async def snapshot(self) -> CameraSnapshot:
        """One call per camera per poll cycle. /system must answer; the rest are best effort."""
        t0 = time.perf_counter()
        snap = CameraSnapshot(self.cam_id, ok=False)
        try:
            await self.system()
        except CameraAPIError as e:
            snap.errors["/system"] = str(e)
            return snap
        snap.latency_ms = (time.perf_counter() - t0) * 1000.0
        snap.ok = True
        errs = snap.errors
        product, fmt, lens, rec, tc, tcs, lock = await asyncio.gather(
            self._try("/system/product", errs),
            self._try("/system/format", errs),
            self.lens(),
            self._try("/transports/0/record", errs),
            self._try("/transports/0/timecode", errs),
            self._try("/transports/0/timecode/source", errs),
            self._try("/camera/timingReferenceLock", errs),
        )
        if product:
            snap.product_name = product.get("productName")
            snap.device_name = product.get("deviceName")
            snap.firmware = product.get("softwareVersion")
        if fmt:
            snap.codec = fmt.get("codec")
            snap.frame_rate = fmt.get("frameRate")
            rr = fmt.get("recordResolution") or {}
            if rr.get("width"):
                snap.resolution = [int(rr["width"]), int(rr["height"])]
            sr = fmt.get("sensorResolution") or {}
            if sr.get("width"):
                snap.sensor_resolution = [int(sr["width"]), int(sr["height"])]
        snap.lens = lens
        if rec is not None:
            snap.recording = bool(rec.get("recording"))
        if tc:
            snap.timecode = tc.get("display") or tc.get("timeline")
        if tcs:
            snap.timecode_source = tcs.get("timecodeInputSource") or tcs.get("source")
        if lock is not None:
            snap.reference_locked = bool(lock.get("locked"))
        return snap

    async def session_metadata(self) -> Dict[str, Any]:
        """Recording format, exposure, lens and sync state saved with each session (spec 6, 7)."""
        snap, expo = await asyncio.gather(self.snapshot(), self.exposure())
        return {
            "codec": snap.codec,
            "resolution": snap.resolution,
            "frame_rate": snap.frame_rate,
            "lens": asdict(snap.lens),
            "exposure": expo,
            "timecode_source": snap.timecode_source,
            "reference_locked": snap.reference_locked,
            "firmware": snap.firmware,
        }

    # -- control -------------------------------------------------------------
    async def start_recording(self, clip_name: Optional[str] = None) -> None:
        body = {"clipName": clip_name} if clip_name else None
        try:
            await self.post("/transports/0/record", body)
        except NotSupported:
            # Older firmware: the deprecated PUT form.
            legacy: Dict[str, Any] = {"recording": True}
            if clip_name:
                legacy["clipName"] = clip_name
            await self.put("/transports/0/record", legacy)

    async def stop_recording(self) -> None:
        try:
            await self.post("/transports/0/stop")
        except NotSupported:
            await self.put("/transports/0/record", {"recording": False})

    async def set_recording(self, on: bool, clip_name: Optional[str] = None) -> None:
        if on:
            await self.start_recording(clip_name)
        else:
            await self.stop_recording()

    async def sync_probe(self) -> Dict[str, Any]:
        """Everything frame-level sync depends on, read at one moment (spec 6).

        The timecode request is timed so the caller can bring every camera's
        reading to one common instant before comparing them.
        """

        async def timed_timecode() -> Tuple[Optional[Dict[str, Any]], float, float]:
            t0 = precise_now()
            try:
                tc = await self.get("/transports/0/timecode")
            except CameraAPIError:
                tc = None
            t1 = precise_now()
            return tc, (t0 + t1) / 2.0, (t1 - t0) * 1000.0

        # Timecode first and alone: other requests in flight delay the answer and
        # blur the timing. Of three readings keep the fastest (least uncertain).
        best: Tuple[Optional[Dict[str, Any]], float, float] = (None, precise_now(), float("inf"))
        for _ in range(3):
            r = await timed_timecode()
            if r[0] is None:
                break
            if r[2] < best[2]:
                best = r
        tc, t_mid, rtt_ms = best
        fmt, shutter, src, lock = await asyncio.gather(
            self._try("/system/format"), self._try("/video/shutter"),
            self._try("/transports/0/timecode/source"), self._try("/camera/timingReferenceLock"),
        )
        rtt_ms = rtt_ms if tc is not None else None
        return {
            "camera_id": self.cam_id,
            "reachable": tc is not None or fmt is not None,
            "timecode": (tc or {}).get("display"),
            "timecode_at": t_mid,
            "rtt_ms": rtt_ms,
            "frame_rate": (fmt or {}).get("frameRate"),
            "codec": (fmt or {}).get("codec"),
            "shutter_speed": (shutter or {}).get("shutterSpeed"),
            "shutter_angle": (shutter or {}).get("shutterAngle"),
            "timecode_source": (src or {}).get("timecodeInputSource"),
            "reference_locked": (lock or {}).get("locked"),
        }

    async def download_clip(self, clip: Dict[str, Any], dest: str) -> None:
        """Not available: the Camera Control REST API in docs/camera_api has no media download.

        Options for FR-05 (a lab decision): pull the CFexpress cards, or use a
        network file-transfer service the camera exposes outside this API.
        """
        raise NotSupported(self.cam_id, "/clips (download)", None, "clip download is not part of the REST API")


async def record_many(cameras: List[BlackmagicCamera], on: bool, clip_name: Optional[str] = None) -> List[Dict[str, Any]]:
    """FR-04: send record to every selected camera at once and log when each answered.

    Start times land a few to tens of ms apart: fine for a still board, not
    for a moving wand (use genlock and matched timecode, spec 6).
    """
    t_req = time.time()

    async def one(cam: BlackmagicCamera) -> Dict[str, Any]:
        t0 = time.time()
        try:
            await cam.set_recording(on, clip_name)
            return {"camera_id": cam.cam_id, "ok": True, "requested_at": t0, "answered_at": time.time(), "error": None}
        except CameraAPIError as e:
            return {"camera_id": cam.cam_id, "ok": False, "requested_at": t0, "answered_at": time.time(), "error": str(e)}

    out = await asyncio.gather(*(one(c) for c in cameras))
    for o in out:
        o["offset_ms"] = (o["answered_at"] - t_req) * 1000.0
    return list(out)
