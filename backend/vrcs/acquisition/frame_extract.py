"""Frame extraction from recorded clips (spec 7; FR-08).

ProRes / H.264 / H.265 clips decode through OpenCV's FFmpeg backend.
Blackmagic RAW (.braw) needs the Blackmagic RAW SDK, which is not bundled:
export those takes to PNG or ProRes from DaVinci Resolve, or record
calibration takes in ProRes 422 HQ (the spec's recommendation).

Extrinsic sessions take frames by timecode, so frame N on every camera is
the same moment. If timecode is not shared the session is unsynced and only
still-board positions may be used.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence

import cv2


class ExtractError(Exception):
    pass


def timecode_to_frames(tc: str, fps: float) -> int:
    """'HH:MM:SS:FF' (or ';' drop-frame separator) -> absolute frame count at a nominal rate."""
    parts = tc.replace(";", ":").split(":")
    if len(parts) != 4:
        raise ValueError(f"bad timecode {tc!r}")
    h, m, s, f = (int(p) for p in parts)
    nominal = int(round(fps))
    return ((h * 60 + m) * 60 + s) * nominal + f


def frames_to_timecode(n: int, fps: float) -> str:
    nominal = int(round(fps))
    f = n % nominal
    s = n // nominal
    return f"{s // 3600 % 24:02d}:{s // 60 % 60:02d}:{s % 60:02d}:{f:02d}"


def timecode_offsets(start_timecodes: Mapping[str, str], fps: float) -> Dict[str, int]:
    """Per-camera offset so that session frame N maps to clip frame N + offset.

    The session's frame 0 is the latest clip start, the first moment every
    camera was recording.
    """
    starts = {c: timecode_to_frames(tc, fps) for c, tc in start_timecodes.items()}
    t0 = max(starts.values())
    return {c: t0 - s for c, s in starts.items()}


@dataclass
class ClipInfo:
    path: Path
    frames: int
    fps: float
    width: int
    height: int


def probe(path: Path) -> ClipInfo:
    if path.suffix.lower() == ".braw":
        raise ExtractError(
            f"{path.name}: Blackmagic RAW needs the Blackmagic RAW SDK. Export the take to PNG or ProRes "
            "from DaVinci Resolve, or record calibration takes in ProRes 422 HQ."
        )
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise ExtractError(f"cannot open {path}")
    info = ClipInfo(
        path,
        int(cap.get(cv2.CAP_PROP_FRAME_COUNT)),
        float(cap.get(cv2.CAP_PROP_FPS) or 0.0),
        int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
        int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)),
    )
    cap.release()
    return info


def extract(
    clip: Path,
    out_dir: Path,
    frame_indices: Iterable[int],
    name_offset: int = 0,
    sixteen_bit: bool = False,
    progress: Optional[Callable[[float], None]] = None,
    session_of: Optional[Mapping[int, int]] = None,
) -> List[int]:
    """Write the requested clip frames as full-resolution PNGs named by session frame number.

    ``name_offset`` converts clip frame -> session frame (session = clip - offset);
    ``session_of`` gives the session frame of each clip frame explicitly (clock sync with drift).
    Returns the session frame numbers written.
    """
    info = probe(clip)
    # Some containers report no frame count; then read until the clip ends.
    limit = info.frames if info.frames > 0 else None
    wanted = sorted({int(i) for i in frame_indices if int(i) >= 0 and (limit is None or int(i) < limit)})
    out_dir.mkdir(parents=True, exist_ok=True)
    cap = cv2.VideoCapture(str(clip))
    if sixteen_bit:
        cap.set(cv2.CAP_PROP_CONVERT_RGB, 0)
    written: List[int] = []
    pos = -1
    for k, idx in enumerate(wanted):
        # Sequential reads are far faster than seeking for dense lists.
        if idx - pos > 30 or idx < pos:
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            pos = idx - 1
        img = None
        while pos < idx:
            ok, img = cap.read()
            pos += 1
            if not ok:
                img = None
                break
        if img is None:
            break
        sf = session_of[idx] if session_of is not None and idx in session_of else idx - name_offset
        cv2.imwrite(str(out_dir / f"{sf:06d}.png"), img)
        written.append(sf)
        if progress:
            progress((k + 1) / len(wanted))
    cap.release()
    return written


def interval_indices(n_frames: int, every: int, start: int = 0, stop: Optional[int] = None) -> List[int]:
    stop = n_frames if stop is None else min(stop, n_frames)
    return list(range(max(0, start), stop, max(1, every)))


def plan_extraction(
    clips: Mapping[str, Path],
    session_frames: Sequence[int],
    start_timecodes: Optional[Mapping[str, str]] = None,
    fps: Optional[float] = None,
) -> Dict[str, Dict[str, object]]:
    """Map shared session frame numbers to each camera's clip frames (FR-08).

    With start timecodes, frame N means the same instant on every camera.
    Without them the clips are assumed to start together, which is only
    valid for still-board takes (unsynced session).
    """
    offsets: Dict[str, int] = {c: 0 for c in clips}
    synced = False
    if start_timecodes and fps and all(c in start_timecodes for c in clips):
        offsets = timecode_offsets({c: start_timecodes[c] for c in clips}, fps)
        synced = True
    return {
        c: {"clip": str(p), "offset": offsets[c], "clip_frames": [n + offsets[c] for n in session_frames], "synced": synced}
        for c, p in clips.items()
    }
