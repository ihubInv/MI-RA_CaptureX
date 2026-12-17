"""Software clock sync: frame matching without genlock or timecode hardware (spec 6).

The cameras' timecode cannot be set over the REST API, but it can be read.
Each camera runs its own timecode clock (TimeOfDay or Internal). VRCS reads
that clock back to back for about a second and notes, against the PC clock,
when the frame number ticks over. Every reading bounds the offset between the
camera clock and the PC clock::

    reading v sent at s, answered at r  ->  camera time was in [v, v+1) frames
    at some PC instant in [s, r]        ->  offset in [v/fps - r, (v+1)/fps - s]

Intersecting the bounds of ~100 readings pins each camera's offset to a few
milliseconds. Measured at record start and at record stop, it also gives the
drift between the crystals. With the clip's start timecode this says, for any
PC instant, which clip frame each camera was exposing.

What it cannot do is move the exposures: without genlock the sensors are not
phase-locked, so the nearest frames on two cameras can be up to half a frame
apart. The alignment reports exactly how far apart they are.
"""

from __future__ import annotations

import asyncio
import json
import socket
import time
from dataclasses import asdict, dataclass
from statistics import median
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from ..acquisition.frame_extract import timecode_to_frames
from .blackmagic_api import BlackmagicCamera, CameraAPIError

Sample = Tuple[float, float, int]  # PC time request sent, PC time answer read, timecode in frames

# time.time() on Windows (Python < 3.13) moves in 15.6 ms steps: far too coarse here.
# Wall time is read once and carried forward with the high-resolution counter.
_ANCHOR = (time.time(), time.perf_counter())


def now() -> float:
    """Wall-clock seconds with sub-millisecond resolution (same epoch as time.time())."""
    return _ANCHOR[0] + (time.perf_counter() - _ANCHOR[1])


def day_frames(fps: float) -> int:
    return 24 * 3600 * int(round(fps))


def _unwrap(frames: List[int], fps: float) -> List[int]:
    """Keep the count increasing across midnight on a 24 h timecode clock."""
    day = day_frames(fps)
    out: List[int] = []
    add = 0
    for i, v in enumerate(frames):
        if i and v + add < out[-1] - day // 2:
            add += day
        out.append(v + add)
    return out


def _best_overlap(intervals: Sequence[Tuple[float, float]]) -> Tuple[float, float, int]:
    """The stretch covered by the most intervals: (start, end, how many cover it)."""
    events = sorted([(lo, 0) for lo, _ in intervals] + [(hi, 1) for _, hi in intervals])
    best = (0.0, 0.0, 0)
    depth = 0
    for k, (x, kind) in enumerate(events):
        if kind == 0:
            depth += 1
            nxt = events[k + 1][0] if k + 1 < len(events) else x
            if depth > best[2]:
                best = (x, nxt, depth)
        else:
            depth -= 1
    return best


def estimate_offset(samples: Sequence[Sample], fps: float) -> Dict[str, Any]:
    """Camera clock minus PC clock, in seconds, from timed timecode readings.

    Returns offset_s, uncertainty_ms, ticks (frame changes seen), running,
    agreement (share of readings consistent with the answer) and method.
    """
    if not samples or fps <= 0:
        return {"offset_s": None, "uncertainty_ms": None, "ticks": 0, "running": False, "agreement": 0.0,
                "method": "failed", "error": "no readings"}
    frames = _unwrap([v for _, _, v in samples], fps)
    ticks = sum(1 for a, b in zip(frames, frames[1:]) if b != a)
    span = samples[-1][1] - samples[0][0]
    if ticks == 0 and span > 2.0 / fps:
        return {"offset_s": None, "uncertainty_ms": None, "ticks": 0, "running": False, "agreement": 0.0,
                "method": "failed", "error": "timecode is not running (record-run timecode on a stopped camera?)"}
    bounds = [(v / fps - r, (v + 1) / fps - s) for (s, r, _), v in zip(samples, frames)]
    lo, hi, n = _best_overlap(bounds)
    agreement = n / len(bounds)
    if agreement >= 0.8:
        return {"offset_s": (lo + hi) / 2.0, "uncertainty_ms": max((hi - lo) / 2.0, 0.0) * 1000.0, "ticks": ticks,
                "running": True, "agreement": round(agreement, 3), "method": "edges"}
    # The camera's answers do not fit one clock tightly (jittery replies): fall back to the middle of each bound.
    mids = sorted((a + b) / 2.0 for a, b in bounds)
    mid = median(mids)
    spread = median(abs(m - mid) for m in mids)
    return {"offset_s": mid, "uncertainty_ms": (spread * 1.4826 + 0.5 / fps) * 1000.0, "ticks": ticks,
            "running": True, "agreement": round(agreement, 3), "method": "median"}


@dataclass
class ClockReading:
    camera_id: str
    measured_at: float  # PC time (s since epoch) the measurement is centred on
    offset_s: Optional[float]  # camera timecode clock minus PC clock
    uncertainty_ms: Optional[float]
    fps: float
    samples: int
    ticks: int
    rtt_ms: Optional[float]
    method: str  # edges | median | failed
    agreement: float = 0.0
    error: Optional[str] = None

    @property
    def ok(self) -> bool:
        return self.offset_s is not None

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        for k in ("uncertainty_ms", "rtt_ms"):
            if d[k] is not None:
                d[k] = round(d[k], 2)
        d["ok"] = self.ok
        return d

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "ClockReading":
        return cls(**{k: d.get(k) for k in cls.__dataclass_fields__ if k in d})


def _read_http(sock: socket.socket) -> Tuple[bytes, bool]:
    """Read one HTTP/1.1 response; returns (body, server keeps the connection open)."""
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            raise ConnectionError("connection closed")
        buf += chunk
    head, _, body = buf.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    status = int(lines[0].split()[1])
    hdr = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:])}
    keep = hdr.get("connection", "").lower() != "close"
    if "content-length" in hdr:
        n = int(hdr["content-length"])
        while len(body) < n:
            chunk = sock.recv(4096)
            if not chunk:
                raise ConnectionError("connection closed")
            body += chunk
        body = body[:n]
    elif hdr.get("transfer-encoding", "").lower() == "chunked":
        while not body.endswith(b"0\r\n\r\n"):
            chunk = sock.recv(4096)
            if not chunk:
                break
            body += chunk
        out, rest = b"", body
        while rest:
            size_s, _, rest = rest.partition(b"\r\n")
            size = int(size_s.split(b";")[0] or b"0", 16)
            if size == 0:
                break
            out, rest = out + rest[:size], rest[size + 2:]
        body = out
    else:
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            body += chunk
        keep = False
    if status >= 400:
        raise ConnectionError(f"HTTP {status}")
    return body, keep


def _raw_samples(url: str, fps: float, seconds: float, timeout: float, max_samples: int) -> Tuple[List[Sample], Optional[str]]:
    """Back-to-back timecode reads on one kept-alive socket, timed the moment the answer is in.

    Runs in its own thread so that reading 16 cameras at once does not queue the
    timestamps behind each other (the async HTTP client spends milliseconds per
    request on the PC, which blurred the measurement).
    """
    u = urlsplit(url)
    req = (f"GET {u.path} HTTP/1.1\r\nHost: {u.netloc}\r\nAccept: application/json\r\n"
           "Connection: keep-alive\r\n\r\n").encode()
    samples: List[Sample] = []
    sock: Optional[socket.socket] = None
    error: Optional[str] = None
    t_end = now() + seconds
    try:
        while now() < t_end and len(samples) < max_samples:
            if sock is None:
                sock = socket.create_connection((u.hostname, u.port or 80), timeout=timeout)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            s = now()
            sock.sendall(req)
            body, keep = _read_http(sock)
            r = now()
            if not keep:
                sock.close()
                sock = None
            tc = json.loads(body.decode("utf-8") or "{}")
            disp = tc.get("display") or tc.get("timeline")
            try:
                samples.append((s, r, timecode_to_frames(str(disp), fps)))
            except (ValueError, TypeError):
                error = f"unreadable timecode {disp!r}"
                break
    except (OSError, ConnectionError, ValueError) as e:
        error = f"{type(e).__name__}: {e}"
    finally:
        if sock is not None:
            sock.close()
    return samples, error


async def _client_samples(cam: BlackmagicCamera, fps: float, seconds: float, max_samples: int) -> Tuple[List[Sample], Optional[str]]:
    """Same reads through the camera's own HTTP client (simulator / tests)."""
    samples: List[Sample] = []
    t_end = now() + seconds
    while now() < t_end and len(samples) < max_samples:
        s = now()
        try:
            tc = await cam.get("/transports/0/timecode")
        except CameraAPIError as e:
            return samples, str(e)
        r = now()
        disp = (tc or {}).get("display") or (tc or {}).get("timeline")
        try:
            samples.append((s, r, timecode_to_frames(str(disp), fps)))
        except (ValueError, TypeError):
            return samples, f"unreadable timecode {disp!r}"
    return samples, None


async def measure_clock(cam: BlackmagicCamera, fps: float, seconds: float = 1.0, max_samples: int = 600) -> ClockReading:
    """Read the camera's timecode back to back for ``seconds`` and estimate its clock offset."""
    if getattr(cam, "raw_ok", False) and cam.base.startswith("http://"):
        samples, error = await asyncio.to_thread(_raw_samples, cam.base + "/transports/0/timecode", fps, seconds,
                                                 cam.timeout, max_samples)
    else:
        samples, error = await _client_samples(cam, fps, seconds, max_samples)
    est = estimate_offset(samples, fps)
    rtts = sorted((r - s) * 1000.0 for s, r, _ in samples)
    return ClockReading(
        camera_id=cam.cam_id,
        measured_at=(samples[0][0] + samples[-1][1]) / 2.0 if samples else now(),
        offset_s=est["offset_s"],
        uncertainty_ms=est["uncertainty_ms"],
        fps=fps,
        samples=len(samples),
        ticks=est["ticks"],
        rtt_ms=rtts[len(rtts) // 2] if rtts else None,
        method=est["method"],
        agreement=est["agreement"],
        error=error or est.get("error"),
    )


async def measure_rig(cams: Sequence[BlackmagicCamera], fps: float, seconds: float = 1.0) -> Dict[str, ClockReading]:
    """Measure every camera at once (each camera is read one request at a time)."""
    out = await asyncio.gather(*(measure_clock(c, fps, seconds) for c in cams))
    return {r.camera_id: r for r in out}


def rig_summary(readings: Mapping[str, ClockReading]) -> Dict[str, Any]:
    """Spread of the clocks and the worst measurement uncertainty, for the operator."""
    ok = [r for r in readings.values() if r.ok]
    if not ok:
        return {"measured": 0, "failed": sorted(readings), "spread_s": None, "max_uncertainty_ms": None}
    offs = [r.offset_s for r in ok if r.offset_s is not None]
    return {
        "measured": len(ok),
        "failed": sorted(c for c, r in readings.items() if not r.ok),
        "spread_s": round(max(offs) - min(offs), 4),
        "max_uncertainty_ms": round(max(r.uncertainty_ms or 0.0 for r in ok), 2),
    }


# -- clock model --------------------------------------------------------------------------
@dataclass
class ClockModel:
    """camera timecode seconds = t + offset_s + drift * (t - t_ref), t on the PC clock."""

    offset_s: float
    drift: float  # dimensionless: 1e-6 is 1 ppm, ~1 frame per 9 h at 30 fps
    t_ref: float
    uncertainty_ms: float
    readings: int

    def camera_seconds(self, t: float) -> float:
        return t + self.offset_s + self.drift * (t - self.t_ref)

    def pc_time(self, camera_seconds: float) -> float:
        return (camera_seconds - self.offset_s + self.drift * self.t_ref) / (1.0 + self.drift)

    def to_dict(self) -> Dict[str, Any]:
        return {"offset_s": self.offset_s, "drift_ppm": round(self.drift * 1e6, 3), "t_ref": self.t_ref,
                "uncertainty_ms": round(self.uncertainty_ms, 2), "readings": self.readings}


def fit_model(readings: Sequence[ClockReading], max_drift_ppm: float = 200.0) -> Optional[ClockModel]:
    """Offset and drift of one camera from its readings (start, stop, ...)."""
    pts = sorted((r for r in readings if r.ok and r.offset_s is not None), key=lambda r: r.measured_at)
    if not pts:
        return None
    t_ref = pts[0].measured_at
    if len(pts) == 1 or pts[-1].measured_at - t_ref < 5.0:
        best = min(pts, key=lambda r: r.uncertainty_ms or 1e9)
        return ClockModel(float(best.offset_s), 0.0, best.measured_at, float(best.uncertainty_ms or 0.0), len(pts))
    xs = [r.measured_at - t_ref for r in pts]
    ys = [float(r.offset_s) for r in pts]  # type: ignore[arg-type]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    drift = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx if sxx else 0.0
    if abs(drift) * 1e6 > max_drift_ppm:
        drift = 0.0  # a crystal is never this far off: one reading is wrong, keep the plain offset
    offset = my - drift * mx
    return ClockModel(offset, drift, t_ref, max(r.uncertainty_ms or 0.0 for r in pts), len(pts))


def model_from_dict(d: Mapping[str, Any]) -> ClockModel:
    return ClockModel(float(d["offset_s"]), float(d.get("drift_ppm", 0.0)) / 1e6, float(d["t_ref"]),
                      float(d.get("uncertainty_ms", 0.0)), int(d.get("readings", 1)))
