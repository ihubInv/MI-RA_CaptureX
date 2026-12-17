"""Frame-level sync check across the rig (spec 6), run before every recording.

Frame-level sync needs two things that only hardware provides:
  * genlock: every sensor exposes each frame at the same instant
    (``/camera/timingReferenceLock`` reports it), and
  * shared timecode: every camera stamps that frame with the same timecode
    (timecode input External, all readings equal).

Timecodes are read over the network one camera at a time, so each reading is
first brought to one common instant using the time the request was answered;
what remains is the real disagreement between the cameras' clocks.

Without that hardware, ``software_sync`` (on by default) lets the rig record
anyway: VRCS measures every camera's clock at record start and stop
(camera/clock_sync.py) and matches the clips frame for frame afterwards. Then
missing genlock and shared timecode are warnings; an unreadable timecode, a
different frame rate or shutter still block, because the clock method needs
them.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from statistics import median
from typing import Any, Dict, List, Mapping, Optional, Sequence

SHARED_TC_SOURCES = {"External", "Embedded"}
DAY_SECONDS = 24 * 3600


@dataclass
class Issue:
    code: str
    message: str
    blocking: bool

    def to_dict(self) -> Dict[str, Any]:
        return {"code": self.code, "message": self.message, "blocking": self.blocking}


@dataclass
class CameraSync:
    camera_id: str
    reachable: bool
    reference_locked: Optional[bool]
    timecode: Optional[str]
    timecode_source: Optional[str]
    frame_rate: Optional[str]
    shutter: Optional[str]
    codec: Optional[str]
    offset_frames: Optional[float] = None
    rtt_ms: Optional[float] = None
    issues: List[Issue] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "camera_id": self.camera_id,
            "reachable": self.reachable,
            "reference_locked": self.reference_locked,
            "timecode": self.timecode,
            "timecode_source": self.timecode_source,
            "frame_rate": self.frame_rate,
            "shutter": self.shutter,
            "codec": self.codec,
            "offset_frames": None if self.offset_frames is None else round(self.offset_frames, 2),
            "rtt_ms": None if self.rtt_ms is None else round(self.rtt_ms, 1),
            "issues": [i.to_dict() for i in self.issues],
            "ok": not any(i.blocking for i in self.issues),
        }


@dataclass
class SyncReport:
    state: str  # frame_locked | timecode_matched | software_sync | unsynchronised
    ok_to_record: bool
    fps: Optional[float]
    cameras: List[CameraSync]
    summary: List[str]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "state": self.state,
            "ok_to_record": self.ok_to_record,
            "fps": self.fps,
            "summary": self.summary,
            "blocking": sorted({i.code for c in self.cameras for i in c.issues if i.blocking}),
            "cameras": [c.to_dict() for c in self.cameras],
        }


def _tc_seconds(tc: str, fps: float) -> float:
    parts = tc.replace(";", ":").split(":")
    h, m, s, f = (int(p) for p in parts)
    return h * 3600 + m * 60 + s + f / max(1, round(fps))


def _wrap(seconds: float) -> float:
    """Shortest signed difference on a 24 h timecode clock."""
    return (seconds + DAY_SECONDS / 2) % DAY_SECONDS - DAY_SECONDS / 2


def _shutter_label(p: Mapping[str, Any]) -> Optional[str]:
    if p.get("shutter_speed") is not None:
        return f"1/{p['shutter_speed']}"
    if p.get("shutter_angle") is not None:
        return f"{float(p['shutter_angle']) / 100:g}°"
    return None


def _majority(values: Sequence[Optional[str]]) -> Optional[str]:
    vals = [v for v in values if v is not None]
    return Counter(vals).most_common(1)[0][0] if vals else None


def evaluate(probes: Sequence[Mapping[str, Any]], cfg: Optional[Mapping[str, Any]] = None) -> SyncReport:
    """Turn one ``sync_probe`` per camera into a per-camera verdict and a rig verdict."""
    cfg = dict(cfg or {})
    need_lock = bool(cfg.get("require_genlock", True))
    need_tc = bool(cfg.get("require_shared_timecode", True))
    tol = float(cfg.get("max_timecode_offset_frames", 1))
    soft = bool(cfg.get("software_sync", True))
    if soft:
        need_lock = need_tc = False  # reported, but the clock measurement covers them

    cams: List[CameraSync] = []
    for p in probes:
        cams.append(CameraSync(
            camera_id=str(p["camera_id"]),
            reachable=bool(p.get("reachable")),
            reference_locked=p.get("reference_locked"),
            timecode=p.get("timecode"),
            timecode_source=p.get("timecode_source"),
            frame_rate=None if p.get("frame_rate") is None else str(p["frame_rate"]),
            shutter=_shutter_label(p),
            codec=p.get("codec"),
            rtt_ms=p.get("rtt_ms"),
        ))
    by_id = {c.camera_id: c for c in cams}
    live = [c for c in cams if c.reachable]

    fps_label = _majority([c.frame_rate for c in live])
    shutter_label = _majority([c.shutter for c in live])
    try:
        fps = float(fps_label) if fps_label else None
    except ValueError:
        fps = None

    # Timecode disagreement, every reading brought to the same instant.
    readings = {}
    for p in probes:
        c = by_id[str(p["camera_id"])]
        if c.reachable and c.timecode and p.get("timecode_at") and fps:
            try:
                readings[c.camera_id] = _tc_seconds(c.timecode, fps) - float(p["timecode_at"])
            except (ValueError, TypeError):
                pass
    if readings:
        ref = median(readings.values())
        for cid, v in readings.items():
            by_id[cid].offset_frames = _wrap(v - ref) * (fps or 0)

    for c in cams:
        if not c.reachable:
            c.issues.append(Issue("UNREACHABLE", "camera did not answer", True))
            continue
        if c.reference_locked is not True:
            c.issues.append(Issue("NOT_GENLOCKED",
                                  "no timing reference lock: its frames are not captured at the same instant as the others",
                                  need_lock))
        if c.timecode_source not in SHARED_TC_SOURCES:
            c.issues.append(Issue("TC_NOT_SHARED",
                                  f"timecode input is {c.timecode_source or 'unknown'} (its own clock), not External",
                                  need_tc))
        if c.offset_frames is not None:
            slack = tol + (c.rtt_ms or 0.0) / 2000.0 * (fps or 0)
            if abs(c.offset_frames) > slack:
                secs = c.offset_frames / fps if fps else 0.0
                c.issues.append(Issue("TC_MISMATCH",
                                      f"timecode {c.offset_frames:+.0f} frames ({secs:+.2f} s) from the rig",
                                      need_tc))
        elif c.timecode is None:
            c.issues.append(Issue("TC_UNREADABLE", "timecode could not be read", need_tc or soft))
        if fps_label and c.frame_rate and c.frame_rate != fps_label:
            c.issues.append(Issue("FPS_MISMATCH", f"{c.frame_rate} fps while the rig runs {fps_label} fps", True))
        if shutter_label and c.shutter and c.shutter != shutter_label:
            c.issues.append(Issue("SHUTTER_MISMATCH", f"shutter {c.shutter} while the rig uses {shutter_label}", True))
        if c.codec and c.codec.lower().startswith("braw"):
            c.issues.append(Issue("BRAW", "records Blackmagic RAW, which CaptureX cannot extract frames from (use ProRes)", False))

    all_live = len(live) == len(cams) and bool(cams)
    locked = all_live and all(c.reference_locked is True for c in cams)
    tc_ok = all_live and all(
        c.timecode_source in SHARED_TC_SOURCES and c.offset_frames is not None
        and not any(i.code == "TC_MISMATCH" for i in c.issues) for c in cams)
    fmt_ok = not any(i.code in ("FPS_MISMATCH", "SHUTTER_MISMATCH") for c in cams for i in c.issues)
    tc_readable = all_live and all(c.offset_frames is not None for c in cams)
    if locked and tc_ok and fmt_ok:
        state = "frame_locked"
    elif tc_ok and fmt_ok:
        state = "timecode_matched"
    elif soft and tc_readable and fmt_ok:
        state = "software_sync"
    else:
        state = "unsynchronised"

    summary: List[str] = []
    n_unlocked = sum(1 for c in live if c.reference_locked is not True)
    n_tc = sum(1 for c in live if c.timecode_source not in SHARED_TC_SOURCES)
    offs = [c.offset_frames for c in live if c.offset_frames is not None]
    if len(live) < len(cams):
        summary.append(f"{len(cams) - len(live)} camera(s) unreachable")
    if n_unlocked:
        summary.append(f"{n_unlocked} of {len(live)} cameras not genlocked")
    if n_tc:
        summary.append(f"{n_tc} of {len(live)} cameras on their own timecode clock")
    if len(offs) > 1 and fps:
        spread = max(offs) - min(offs)
        summary.append(f"timecode spread {spread:.0f} frames ({spread / fps:.2f} s)")
    if not fmt_ok:
        summary.append("frame rate or shutter differs between cameras")
    if state == "frame_locked":
        summary.insert(0, "All cameras genlocked with matching timecode: frame N is the same instant on every camera.")
    elif state == "timecode_matched":
        summary.insert(0, "Timecodes match, but without genlock each camera's exposure can be up to one frame apart.")
    elif state == "software_sync":
        summary.insert(0, "No genlock or shared timecode: CaptureX measures each camera's clock at record start and stop "
                          "and matches frames in software (nearest frame; exposures up to half a frame apart).")
    ok = not any(i.blocking for c in cams for i in c.issues)
    return SyncReport(state, ok, fps, cams, summary)
