"""Match recorded clips frame for frame across cameras (spec 6, 7; FR-08).

Two ways to know which clip frame on each camera is the same instant:

* **Timecode** (preferred): every clip carries its start timecode. When the
  cameras share one external timecode source, session frame N is clip frame
  N + (latest start - this start) on every camera.
* **Clock** (software sync, no hardware): VRCS measured each camera's own
  timecode clock against the PC at record start and stop (camera/clock_sync.py).
  Clip start timecode + that clock model give the PC time of every clip frame,
  so session frame N is the nearest frame on each camera to one PC instant.
* **Flash** (fallback for rigs without shared timecode): one flash seen by
  all cameras makes the mean image brightness jump in the same instant on
  every clip. The flash frame becomes the common reference.

Without genlock either method matches frames to the nearest frame, but the
exposures themselves can still be up to one frame apart.
"""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

import numpy as np

from ..camera.clock_sync import ClockModel
from .frame_extract import ExtractError, probe, timecode_offsets, timecode_to_frames

TRACE_SIZE = (64, 36)  # downscaled frame used for the brightness trace
SHARED_TC_SOURCES = {"External", "Embedded"}


# -- timecode ---------------------------------------------------------------------------
def read_start_timecode(path: Path) -> Optional[str]:
    """Start timecode stored in the clip (QuickTime tmcd track or container tag), via ffprobe."""
    exe = shutil.which("ffprobe")
    if exe is None:
        return None
    cmd = [exe, "-v", "error", "-show_entries", "format_tags=timecode:stream_tags=timecode", "-of", "json", str(path)]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=True).stdout
    except (subprocess.SubprocessError, OSError):
        return None
    data = json.loads(out or "{}")
    tags = [data.get("format", {}).get("tags", {})] + [s.get("tags", {}) for s in data.get("streams", [])]
    for t in tags:
        tc = t.get("timecode") or t.get("TIMECODE")
        if tc:
            return str(tc)
    return None


# -- flash ------------------------------------------------------------------------------
def brightness_trace(path: Path, max_seconds: Optional[float] = None) -> np.ndarray:
    """Mean grey level (0-255) of every frame, decoded at 64x36 for speed."""
    exe = shutil.which("ffmpeg")
    if exe is not None:
        cmd = [exe, "-v", "error", "-i", str(path)]
        if max_seconds:
            cmd += ["-t", f"{max_seconds:.3f}"]
        cmd += ["-fps_mode", "passthrough", "-vf", f"scale={TRACE_SIZE[0]}:{TRACE_SIZE[1]},format=gray",
                "-f", "rawvideo", "-"]
        try:
            raw = subprocess.run(cmd, capture_output=True, timeout=1800, check=True).stdout
            px = TRACE_SIZE[0] * TRACE_SIZE[1]
            n = len(raw) // px
            if n:
                return np.frombuffer(raw[: n * px], np.uint8).reshape(n, px).mean(axis=1)
        except (subprocess.SubprocessError, OSError):
            pass
    import cv2  # fallback: slower, but needs no ffmpeg on PATH

    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise ExtractError(f"cannot open {path}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
    limit = int(max_seconds * fps) if (max_seconds and fps) else None
    vals: List[float] = []
    while limit is None or len(vals) < limit:
        ok, img = cap.read()
        if not ok:
            break
        g = cv2.cvtColor(cv2.resize(img, TRACE_SIZE, interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        vals.append(float(g.mean()))
    cap.release()
    return np.asarray(vals, dtype=float)


@dataclass
class FlashHit:
    frame: Optional[int]  # first clip frame at least half-lit by the flash
    rise: float  # grey levels between the light before and the flash peak
    score: float  # jump size in robust standard deviations of normal frame-to-frame change
    lead_fraction: float  # how lit the frame before was (0..1): rolling shutter / exposure straddling the flash
    ambiguous: bool  # another jump almost as large: lights switched on, a second flash...
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"frame": self.frame, "rise": round(self.rise, 2), "score": round(self.score, 1),
                "lead_fraction": round(self.lead_fraction, 2), "ambiguous": self.ambiguous, "reason": self.reason}


def detect_flash(trace: np.ndarray, min_rise: float = 4.0, min_score: float = 8.0) -> FlashHit:
    """Find the one sudden brightness jump in a clip's brightness trace."""
    t = np.asarray(trace, dtype=float)
    if len(t) < 5:
        return FlashHit(None, 0.0, 0.0, 0.0, False, "clip too short")
    d = np.diff(t)
    med = float(np.median(d))
    sigma = max(1.4826 * float(np.median(np.abs(d - med))), 0.25)
    i = int(np.argmax(d))  # jump between frame i and i+1
    score = (float(d[i]) - med) / sigma
    lo = max(0, i - 10)
    base = float(np.median(t[lo : i + 1]))
    k = i + 1 + int(np.argmax(t[i + 1 : i + 4]))
    rise = float(t[k] - base)
    if rise < min_rise or score < min_score:
        return FlashHit(None, rise, score, 0.0, False, f"no flash found (largest jump {rise:.1f} grey levels, {score:.1f} sigma)")
    half = base + 0.5 * rise
    frame = next(j for j in range(max(0, i - 1), k + 1) if t[j] >= half)
    lead = float(np.clip((t[frame - 1] - base) / rise, 0.0, 1.0)) if frame > 0 else 0.0
    # A second jump nearly as big, away from this one, makes the choice unsafe.
    mask = np.ones_like(d, dtype=bool)
    mask[max(0, i - 5) : i + 6] = False
    other = float(d[mask].max()) if mask.any() else -np.inf
    ambiguous = bool(other > 0.6 * d[i] and (other - med) / sigma >= min_score)
    return FlashHit(frame, rise, score, lead, ambiguous, "two similar jumps: re-shoot with one clear flash" if ambiguous else "")


# -- alignment --------------------------------------------------------------------------
class SyncError(Exception):
    def __init__(self, code: str, message: str, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.code, self.message, self.details = code, message, details or {}


@dataclass
class Alignment:
    method: str  # timecode | clock | flash | none
    offsets: Dict[str, int]  # session frame N = clip frame N + offset (clock: at N = 0)
    common_frames: int  # session frames every camera recorded
    fps: Optional[float]
    start_timecodes: Dict[str, Optional[str]] = field(default_factory=dict)
    flash: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    genlocked: Optional[bool] = None
    notes: List[str] = field(default_factory=list)
    clock: Dict[str, Dict[str, Any]] = field(default_factory=dict)  # per camera k0, rate, residual_ms, ...
    take_id: Optional[str] = None

    @property
    def synced(self) -> bool:
        return self.method in ("timecode", "clock", "flash")

    def clip_frame(self, cam: str, n: int) -> int:
        """Clip frame of camera ``cam`` that matches session frame ``n``."""
        c = self.clock.get(cam)
        if c is not None:
            return int(math.floor(float(c["k0"]) + n * float(c["rate"]) + 0.5))
        return n + int(self.offsets.get(cam, 0))

    @property
    def phase_spread_ms(self) -> Optional[float]:
        res = [float(c["residual_ms"]) for c in self.clock.values()]
        return round(max(res) - min(res), 1) if res else None

    def to_dict(self) -> Dict[str, Any]:
        if self.genlocked and self.synced:
            accuracy = "same instant (genlocked)"
        elif self.method == "clock":
            unc = max((float(c.get("uncertainty_ms") or 0.0) for c in self.clock.values()), default=0.0)
            accuracy = (f"nearest frame by software clock sync: chosen exposures {self.phase_spread_ms:.0f} ms apart "
                        f"at the start (at most half a frame each way); clocks known to \u00b1{unc:.1f} ms")
        elif self.synced:
            accuracy = "nearest frame; exposures may differ by up to one frame"
        else:
            accuracy = "not aligned: only still-board frames are valid"
        return {"method": self.method, "offsets": self.offsets, "common_frames": self.common_frames, "fps": self.fps,
                "start_timecodes": self.start_timecodes, "flash": self.flash, "genlocked": self.genlocked,
                "synced": self.synced, "notes": self.notes, "clock": self.clock, "take_id": self.take_id,
                "phase_spread_ms": self.phase_spread_ms, "accuracy": accuracy}


def clock_alignment(
    lengths: Mapping[str, int],
    fps: float,
    models: Mapping[str, ClockModel],
    start_timecodes: Mapping[str, str],
) -> Tuple[Dict[str, int], Dict[str, Dict[str, Any]], int, List[str]]:
    """Match clips by each camera's measured clock (software sync).

    Clip frame k of camera c was exposed at PC time t0_c + k / (fps * rate_c),
    t0_c being when its clock showed the clip's start timecode. Session frame N
    is PC instant T0 + N / fps, T0 the latest clip start, so every camera's
    nearest frame is round(k0_c + N * rate_c).
    """
    day_s = 24 * 3600 * int(round(fps)) / fps
    t0: Dict[str, float] = {}
    for c, tc in start_timecodes.items():
        m = models[c]
        t = m.pc_time(timecode_to_frames(tc, fps) / fps)
        # Timecode is a 24 h clock: take the start nearest to when the clock was measured.
        t0[c] = t + round((m.t_ref - t) / day_s) * day_s
    T0 = max(t0.values())
    clock: Dict[str, Dict[str, Any]] = {}
    offsets: Dict[str, int] = {}
    notes: List[str] = []
    for c in sorted(t0):
        m = models[c]
        rate = 1.0 + m.drift
        k0 = fps * rate * (T0 - t0[c])
        k = math.floor(k0 + 0.5)
        residual_ms = (k - k0) / (fps * rate) * 1000.0
        offsets[c] = int(k)
        clock[c] = {"k0": round(k0, 4), "rate": rate, "residual_ms": round(residual_ms, 2),
                    "start_lag_ms": round((T0 - t0[c]) * 1000.0, 1), "offset_s": m.offset_s,
                    "drift_ppm": round(m.drift * 1e6, 3), "uncertainty_ms": round(m.uncertainty_ms, 2)}
        half = 500.0 / fps
        if half - abs(residual_ms) < m.uncertainty_ms:
            notes.append(f"{c} sits between two frames (clock known to \u00b1{m.uncertainty_ms:.1f} ms): "
                         "its frames may be one frame off")
    common = max(0, min(int((lengths[c] - 0.501 - clock[c]["k0"]) / clock[c]["rate"]) + 1 for c in clock))
    drifts = [abs(v["drift_ppm"]) for v in clock.values()]
    if drifts and max(drifts) * 1e-6 * common > 0.25:
        notes.append(f"clocks drift up to {max(drifts):.1f} ppm: frame matching follows the drift through the take")
    return offsets, clock, common, notes


MAX_CLIP_HOURS = 2.0  # a render cannot start later than this into the camera's clip


def _within_clip(file_tc: str, camera_tc: str, fps: float) -> bool:
    """Whether a file's start timecode can lie inside the camera clip that started at ``camera_tc``."""
    try:
        day = 24 * 3600 * int(round(fps))
        d = (timecode_to_frames(file_tc, fps) - timecode_to_frames(camera_tc, fps)) % day
    except ValueError:
        return False
    return d < MAX_CLIP_HOURS * 3600 * fps


def _common_frames(lengths: Mapping[str, int], offsets: Mapping[str, int]) -> int:
    return max(0, min(lengths[c] - offsets[c] for c in lengths))


def align_clips(
    clips: Mapping[str, Path],
    method: str = "auto",
    camera_metadata: Optional[Mapping[str, Mapping[str, Any]]] = None,
    start_timecodes: Optional[Mapping[str, str]] = None,
    fps: Optional[float] = None,
    cfg: Optional[Mapping[str, Any]] = None,
    progress: Optional[Any] = None,
    clocks: Optional[Mapping[str, ClockModel]] = None,
    take_id: Optional[str] = None,
    take_start_timecodes: Optional[Mapping[str, Optional[str]]] = None,
) -> Alignment:
    """Decide how session frame N maps to each camera's clip frame.

    ``method``: auto (clock when VRCS measured the cameras' clocks for this take,
    else timecode when it is shared, else flash), timecode, clock, flash or none.
    ``clocks``: per-camera clock model of the take (software sync).
    ``camera_metadata``: what each camera reported at session creation; it says whether
    timecode was shared (External) and genlock was locked while recording.
    """
    if method not in ("auto", "timecode", "clock", "flash", "none"):
        raise SyncError("BAD_SYNC_METHOD", f"unknown sync method {method!r}")
    cfg = dict(cfg or {})
    infos = {c: probe(p) for c, p in clips.items()}
    lengths = {c: i.frames for c, i in infos.items()}
    fps = fps or next((i.fps for i in infos.values() if i.fps), None)
    meta = camera_metadata or {}
    genlocked = all((meta.get(c) or {}).get("reference_locked") is True for c in clips) if meta else None
    notes: List[str] = []
    rates = sorted({round(i.fps, 3) for i in infos.values() if i.fps})
    if len(rates) > 1:
        notes.append(f"clips have different frame rates {rates}: frames cannot correspond one to one")

    if method == "none":
        return Alignment("none", {c: 0 for c in clips}, min(lengths.values()) if lengths else 0, fps,
                         genlocked=genlocked, notes=notes + ["clips assumed to start together (still-board takes only)"])

    # 1. clock (software sync): needs the take's clock models and every clip's start timecode
    if method in ("auto", "clock"):
        why = ""
        if not clocks or not all(c in clocks for c in clips):
            missing = [c for c in clips if c not in (clocks or {})]
            why = ("no take with clock measurements matches these clips (record through CaptureX with software sync on)"
                   if not clocks else f"no clock measurement for {', '.join(missing)}")
        elif not fps:
            why = "frame rate unknown"
        else:
            tcs = {c: (start_timecodes or {}).get(c) or read_start_timecode(p) for c, p in clips.items()}
            for c in clips:
                cam_tc = (take_start_timecodes or {}).get(c)
                if not tcs[c]:
                    tcs[c] = cam_tc
                elif cam_tc and cam_tc != tcs[c] and not (start_timecodes or {}).get(c):
                    if _within_clip(str(tcs[c]), cam_tc, float(fps)):
                        # A render of part of the clip starts later, on its own frame.
                        notes.append(f"{c}: clip file says start {tcs[c]}, camera reported {cam_tc}: "
                                     "using the file (a trimmed render)")
                    else:
                        notes.append(f"{c}: clip file timecode {tcs[c]} is not within the camera's clip "
                                     f"(starts {cam_tc}; a render with timeline timecode?): using the camera's")
                        tcs[c] = cam_tc
            missing = [c for c, t in tcs.items() if not t]
            if missing:
                why = f"no start timecode for {', '.join(missing)}"
            else:
                offsets, clock, common, cnotes = clock_alignment(lengths, float(fps), clocks,
                                                                 {c: str(t) for c, t in tcs.items()})
                if common > 0:
                    return Alignment("clock", offsets, common, fps, start_timecodes=tcs, genlocked=genlocked,
                                     notes=notes + cnotes, clock=clock, take_id=take_id)
                why = "the clips do not overlap in time"
        if method == "clock":
            raise SyncError("NO_CLOCK_SYNC", "Clips cannot be matched by measured clocks: " + why, {"notes": notes})
        notes.append(f"software clock sync not used: {why}")

    # 2. timecode
    if method in ("auto", "timecode"):
        tcs: Dict[str, Optional[str]] = {c: (start_timecodes or {}).get(c) or read_start_timecode(p) for c, p in clips.items()}
        have_all = all(tcs.values()) and bool(fps)
        if meta:
            shared = all((meta.get(c) or {}).get("timecode_source") in SHARED_TC_SOURCES for c in clips)
        else:
            shared = None  # unknown: session made without reading the cameras
        if have_all and (shared is not False or method == "timecode" or start_timecodes):
            offsets = timecode_offsets({c: str(t) for c, t in tcs.items()}, float(fps or 0))
            common = _common_frames(lengths, offsets)
            if common > 0:
                if shared is None:
                    notes.append("timecode source of the cameras was not recorded with the session; assumed shared")
                if shared is False:
                    notes.append("cameras ran their own timecode clocks; timecode alignment forced by the operator")
                return Alignment("timecode", offsets, common, fps, start_timecodes=tcs, genlocked=genlocked, notes=notes)
            notes.append("clip timecodes do not overlap: the cameras' clocks are not shared")
        elif not have_all:
            missing = [c for c, t in tcs.items() if not t]
            notes.append(f"no start timecode in the clips of {', '.join(missing)}" if missing else "frame rate unknown")
        else:
            notes.append("cameras ran their own timecode clocks (not External): timecode cannot match frames")
        if method == "timecode":
            raise SyncError("NO_SHARED_TIMECODE", "Clips cannot be matched by timecode: " + "; ".join(notes),
                            {"start_timecodes": tcs})

    # 3. flash
    secs = float(cfg.get("flash_search_seconds", 60)) or None
    hits: Dict[str, FlashHit] = {}
    for k, (c, p) in enumerate(sorted(clips.items())):
        hits[c] = detect_flash(brightness_trace(p, secs), float(cfg.get("flash_min_rise", 4.0)),
                               float(cfg.get("flash_min_score", 8.0)))
        if progress:
            progress((k + 1) / len(clips), c)
    missing = [c for c, h in hits.items() if h.frame is None]
    unsure = [c for c, h in hits.items() if h.ambiguous]
    if missing or unsure:
        if method == "flash" or not missing or len(missing) < len(clips):
            raise SyncError(
                "FLASH_NOT_FOUND" if missing else "FLASH_AMBIGUOUS",
                (f"No flash found in the clips of {', '.join(missing)}. " if missing else "")
                + (f"More than one flash-like jump in {', '.join(unsure)}. " if unsure else "")
                + "Fire one short, bright flash that every camera sees (within the first "
                f"{int(secs or 0)} s of recording) and import again, or extract with sync 'none' for still-board takes.",
                {"flash": {c: h.to_dict() for c, h in hits.items()}, "notes": notes},
            )
        notes.append("no flash in any clip")
        return Alignment("none", {c: 0 for c in clips}, min(lengths.values()) if lengths else 0, fps,
                         genlocked=genlocked, notes=notes + ["clips not aligned: only still-board frames are valid"])
    first = min(h.frame for h in hits.values() if h.frame is not None)
    offsets = {c: int(h.frame) - first for c, h in hits.items() if h.frame is not None}
    straddle = [c for c, h in hits.items() if 0.2 < h.lead_fraction < 0.8]
    if straddle:
        notes.append(f"flash fell between two frames on {', '.join(straddle)}: matched to the nearest frame")
    return Alignment("flash", offsets, _common_frames(lengths, offsets), fps,
                     flash={c: h.to_dict() for c, h in hits.items()}, genlocked=genlocked, notes=notes)
