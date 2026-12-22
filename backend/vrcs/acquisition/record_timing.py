"""Record start/stop timing across the rig, and the per-take start/end check.

Measured on the PYXIS 6K rig (firmware 10.0/10.1, 2026-12-18 and 12-22, clip frames counted from the
proxies):

* A camera that is **live streaming** starts recording ~0.33-0.45 s after the command and ends its
  clip on a whole second of clip time (frame counts 300, 330, 600 ...): it keeps recording until the
  first whole second that falls about 0.4-0.7 s or more after the stop command.
* A camera that is **not streaming** starts ~0.15 s sooner and stops ~0.15 s after the command, on any
  frame (296, 319, 593 ...).

So a take where some cameras stream and some do not starts ~150 ms and ends 0.3-0.5 s apart
(CAM_01/03/08 on 2026-12-18, CAM_06 on 2026-12-22). With every camera streaming they start and end
within one frame. And when the stop lands where the whole-second point is 0.4-0.7 s away, some
streaming cameras take it and some take the next one: a one-second difference (2026-12-17 11:45).

The record route therefore (1) puts every camera in the same stream state before Record and (2) when
they stream, sends Stop at a moment where the next whole second of clip time is ~0.9 s away: clearly
late enough for every camera, while the previous one is clearly too soon for all of them.
"""

from __future__ import annotations

import math
from statistics import median
from typing import Any, Dict, Mapping, Optional

# Live-stream states in which the camera's encoder runs (camera/livestream.py ACTIVE_STATES).
STREAMING_STATES = {"Streaming", "Connecting", "Flushing"}

START_DELAY_STREAMING_S = 0.39   # command -> first frame, streaming camera (0.33-0.45 measured)
STOP_TARGET_FRACTION = 0.12      # send Stop when clip time is N + 0.12 s: next whole second ~0.88 s later


def stop_wait_s(record_sent_at: float, now: float, start_delay_s: float = START_DELAY_STREAMING_S,
                target_fraction: float = STOP_TARGET_FRACTION) -> float:
    """Seconds to wait before sending Stop so every streaming camera ends on the same whole second."""
    clip_time = now - (record_sent_at + start_delay_s)
    if clip_time <= 0:
        return 0.0
    return (target_fraction - (clip_time % 1.0)) % 1.0


def _tc_seconds(tc: str, fps: float) -> float:
    h, m, s, f = (int(x) for x in tc.replace(";", ":").split(":"))
    return h * 3600 + m * 60 + s + f / fps


def alignment(take: Mapping[str, Any], tolerance_frames: float = 1.5) -> Optional[Dict[str, Any]]:
    """Where each camera's clip starts and ends on the PC clock, relative to the rig's median.

    Uses the clip's start timecode, its frame count and the camera clock measured at Record and Stop.
    Returns None when the take has no clips or clocks yet.
    """
    fps = float(take.get("fps") or 0)
    clocks = take.get("clocks") or {}
    start_c, stop_c = clocks.get("start") or {}, clocks.get("stop") or {}
    ref = take.get("record_sent_at")
    rows: Dict[str, Dict[str, Any]] = {}
    for cam, clip in sorted((take.get("clips") or {}).items()):
        a = start_c.get(cam)
        b = stop_c.get(cam) or a
        if not fps or not clip or not clip.get("start_timecode") or not clip.get("frames") or not a or not a.get("ok"):
            continue
        offset = (float(a["offset_s"]) + float(b["offset_s"])) / 2.0
        t0 = _tc_seconds(str(clip["start_timecode"]), fps) - offset  # camera time-of-day = PC time + offset
        anchor = float(ref if ref else a.get("measured_at", t0))
        t0 += round((anchor - t0) / 86400.0) * 86400.0
        rows[cam] = {"start": t0, "end": t0 + int(clip["frames"]) / fps, "frames": int(clip["frames"])}
    if not rows:
        return None
    m_start = median(r["start"] for r in rows.values())
    m_end = median(r["end"] for r in rows.values())
    tol = tolerance_frames / fps
    cams: Dict[str, Any] = {}
    for cam, r in rows.items():
        ds, de = r["start"] - m_start, r["end"] - m_end
        cams[cam] = {"start_ms": round(ds * 1000, 1), "end_ms": round(de * 1000, 1), "frames": r["frames"],
                     "start_ok": abs(ds) <= tol, "end_ok": abs(de) <= tol}
    common_start = max(r["start"] for r in rows.values())
    common_end = min(r["end"] for r in rows.values())
    bad_start = sorted(c for c, v in cams.items() if not v["start_ok"])
    bad_end = sorted(c for c, v in cams.items() if not v["end_ok"])
    return {
        "cameras": cams,
        "tolerance_ms": round(tol * 1000, 1),
        "start_spread_ms": round((max(r["start"] for r in rows.values()) - min(r["start"] for r in rows.values())) * 1000, 1),
        "end_spread_ms": round((max(r["end"] for r in rows.values()) - min(r["end"] for r in rows.values())) * 1000, 1),
        "common_frames": max(0, int(math.floor((common_end - common_start) * fps + 1e-6))),
        "bad_start": bad_start,
        "bad_end": bad_end,
        "ok": not bad_start and not bad_end,
    }
