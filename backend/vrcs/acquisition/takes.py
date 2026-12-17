"""Takes: one multi-camera recording, with the clock measurements made around it.

A take is written when VRCS starts recording and completed when it stops:

    <data_root>/takes/<take_id>.json
      camera_ids, clip_name, fps
      clocks.start / clocks.stop   one ClockReading per camera (camera/clock_sync.py)
      clips                        per camera: the clip the camera reported (name, startTimecode)

Frame extraction finds the take of a session's clips by clip name or start
timecode and uses its clocks to match frames without genlock (spec 6).
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from .sessions import atomic_write_json


class TakeStore:
    def __init__(self, data_root: Path) -> None:
        self.root = Path(data_root) / "takes"

    def path(self, take_id: str) -> Path:
        if not take_id or any(ch in take_id for ch in "/\\.:"):
            raise ValueError(f"bad take id {take_id!r}")
        return self.root / f"{take_id}.json"

    def new_id(self, now: Optional[dt.datetime] = None) -> str:
        now = now or dt.datetime.now()
        base = "TAKE_" + now.strftime("%Y%m%d_%H%M%S")
        tid, n = base, 1
        while self.path(tid).exists():
            n += 1
            tid = f"{base}_{n}"
        return tid

    def save(self, take: Mapping[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self.path(str(take["take_id"])), dict(take))

    def load(self, take_id: str) -> Dict[str, Any]:
        p = self.path(take_id)
        if not p.exists():
            raise FileNotFoundError(take_id)
        return json.loads(p.read_text(encoding="utf-8"))

    def list(self, limit: int = 200) -> List[Dict[str, Any]]:
        if not self.root.exists():
            return []
        files = sorted(self.root.glob("TAKE_*.json"), reverse=True)[:limit]
        out = []
        for f in files:
            try:
                out.append(json.loads(f.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError):
                continue
        return out

    def open_take(self, camera_ids: List[str]) -> Optional[Dict[str, Any]]:
        """The newest take still recording on any of these cameras."""
        for t in self.list(50):
            if t.get("stopped_at") is None and set(t.get("camera_ids", [])) & set(camera_ids):
                return t
        return None


def _stem(name: Optional[str]) -> str:
    return Path(str(name or "")).stem.lower()


def clip_matches(file_name: str, clip_name: Optional[str]) -> bool:
    """Whether a file is (a copy or render of) the camera clip ``clip_name``.

    Same stem, or the clip's stem followed by a separator and a suffix, as DaVinci
    Resolve names renders that keep the source name ("..._C002_1.mov", "..._C002 V1.mov").
    """
    clip = _stem(clip_name)
    if not clip:
        return False
    f = _stem(file_name)
    return f == clip or (f.startswith(clip) and f[len(clip)] in "_ -.")


def find_take(takes: List[Dict[str, Any]], clips: Mapping[str, Path],
              start_timecodes: Optional[Mapping[str, Optional[str]]] = None) -> Optional[Dict[str, Any]]:
    """The take these clip files came from: every camera's clip name, or start timecode, matches."""
    tcs = start_timecodes or {}
    for t in takes:
        tclips = t.get("clips") or {}
        if not all(c in tclips for c in clips):
            continue
        by_name = all(clip_matches(p.name, tclips[c].get("name")) for c, p in clips.items())
        by_tc = all(tcs.get(c) and tclips[c].get("start_timecode") == tcs.get(c) for c in clips)
        if by_name or by_tc:
            return t
    return None
