"""Calibration sessions and their folder layout (spec 7; FR-06, FR-07).

calibration_data/sessions/2026-12-16_EXT_0007/
  session.json            type, cameras, board_id, operator, notes, sync info
  raw/CAM_01/A001_C003.mov
  frames/CAM_01/000123.png
  detections/CAM_01.npz
  qc/CAM_01.csv
  job_manifest.json
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import tempfile
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple


class SessionType(str, Enum):
    INTRINSIC = "intrinsic"
    EXTRINSIC = "extrinsic"
    WORLD_REF = "world_ref"
    VERIFICATION = "verification"


TYPE_CODE = {
    SessionType.INTRINSIC: "INT",
    SessionType.EXTRINSIC: "EXT",
    SessionType.WORLD_REF: "WRF",
    SessionType.VERIFICATION: "VER",
}

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".dng"}
VIDEO_EXT = {".mov", ".mp4", ".mxf", ".avi", ".braw"}
CAM_RE = re.compile(r"(CAM_\d{2})", re.IGNORECASE)


@dataclass
class SessionInfo:
    id: str
    type: SessionType
    cameras: List[str]
    board_id: str
    operator: str
    created_at: str
    notes: str = ""
    targets: List[str] = field(default_factory=list)  # verification target board ids
    synced: Optional[bool] = None  # shared timecode and reference lock on every camera
    sync: Dict[str, Any] = field(default_factory=dict)  # per-camera timecode source / lock at capture
    camera_metadata: Dict[str, Any] = field(default_factory=dict)  # format, lens, exposure per camera
    alignment: Dict[str, Any] = field(default_factory=dict)  # how clips were matched frame for frame (timecode / flash)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["type"] = self.type.value
        return d

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "SessionInfo":
        d = dict(d)
        d["type"] = SessionType(d["type"])
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


def sessions_root(data_root: Path) -> Path:
    return Path(data_root) / "calibration_data" / "sessions"


def new_session_id(root: Path, stype: SessionType, today: Optional[dt.date] = None) -> str:
    """Unique id: <date>_<TYPE>_<seq>, seq counting every session ever made (FR-06)."""
    today = today or dt.date.today()
    root.mkdir(parents=True, exist_ok=True)
    seqs = [int(m.group(1)) for p in root.iterdir() if (m := re.search(r"_(\d{4})$", p.name))]
    return f"{today.isoformat()}_{TYPE_CODE[stype]}_{(max(seqs) + 1 if seqs else 1):04d}"


def atomic_write_text(path: Path, text: str) -> None:
    """Write via a temp file and rename, so a crash never leaves half a file (NFR-10)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def atomic_write_json(path: Path, obj: Any) -> None:
    atomic_write_text(path, json.dumps(obj, indent=2, default=_json_default))


def _json_default(o: Any) -> Any:
    import numpy as np

    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, (np.floating, np.integer)):
        return o.item()
    if isinstance(o, Enum):
        return o.value
    if isinstance(o, (dt.date, dt.datetime)):
        return o.isoformat()
    raise TypeError(f"not JSON serialisable: {type(o)}")


class SessionStore:
    def __init__(self, data_root: Path) -> None:
        self.root = sessions_root(data_root)

    def path(self, session_id: str) -> Path:
        if not re.fullmatch(r"[\w\-]+", session_id):
            raise ValueError("bad session id")
        return self.root / session_id

    def create(
        self,
        stype: SessionType,
        cameras: List[str],
        board_id: str,
        operator: str,
        notes: str = "",
        targets: Optional[List[str]] = None,
    ) -> SessionInfo:
        sid = new_session_id(self.root, stype)
        info = SessionInfo(
            id=sid,
            type=stype,
            cameras=sorted(cameras),
            board_id=board_id,
            operator=operator,
            created_at=dt.datetime.now(dt.timezone.utc).isoformat(),
            notes=notes,
            targets=targets or [],
        )
        p = self.path(sid)
        for sub in ("raw", "frames", "detections", "qc"):
            (p / sub).mkdir(parents=True, exist_ok=True)
        self.save(info)
        return info

    def save(self, info: SessionInfo) -> None:
        atomic_write_json(self.path(info.id) / "session.json", info.to_dict())

    def load(self, session_id: str) -> SessionInfo:
        with open(self.path(session_id) / "session.json", "r", encoding="utf-8") as f:
            return SessionInfo.from_dict(json.load(f))

    def list(self) -> List[SessionInfo]:
        out = []
        if self.root.exists():
            for p in sorted(self.root.iterdir()):
                if (p / "session.json").exists():
                    out.append(self.load(p.name))
        return out

    # -- files ---------------------------------------------------------------
    def frames(self, session_id: str, cam: str) -> List[Tuple[int, Path]]:
        d = self.path(session_id) / "frames" / cam
        out = []
        if d.exists():
            for p in sorted(d.iterdir()):
                if p.suffix.lower() in IMAGE_EXT and p.stem.isdigit():
                    out.append((int(p.stem), p))
        return out

    def raw_clips(self, session_id: str, cam: str) -> List[Path]:
        d = self.path(session_id) / "raw" / cam
        return sorted(p for p in d.iterdir() if p.suffix.lower() in VIDEO_EXT) if d.exists() else []

    def detections_path(self, session_id: str, cam: str, target: Optional[str] = None) -> Path:
        """detections/CAM_01.npz, or detections/<target>/CAM_01.npz for each verification target."""
        d = self.path(session_id) / "detections"
        return (d / target / f"{cam}.npz") if target else (d / f"{cam}.npz")

    def qc_path(self, session_id: str, cam: str) -> Path:
        return self.path(session_id) / "qc" / f"{cam}.csv"

    def overrides_path(self, session_id: str) -> Path:
        return self.path(session_id) / "qc" / "overrides.json"


def sha256(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def camera_of(path: Path, cameras: Iterable[str]) -> Optional[str]:
    """CAM_xx from a folder or file name."""
    for part in reversed(path.parts):
        m = CAM_RE.search(part)
        if m:
            cid = m.group(1).upper()
            return cid if cid in set(cameras) else None
    return None


def import_folder(
    store: SessionStore,
    session_id: str,
    source: Path,
    link: bool = False,
    progress: Optional[Any] = None,
) -> Dict[str, Dict[str, int]]:
    """FR-07: file images or video per camera under the session.

    The source holds one sub-folder per camera (CAM_01/...) or files whose
    names contain the camera id. Images are numbered frames/CAM_xx/000001.png
    in name order; videos go to raw/CAM_xx/. With ``link`` files are
    hard-linked instead of copied (same disk only).
    """
    info = store.load(session_id)
    sp = store.path(session_id)
    files = sorted(p for p in Path(source).rglob("*") if p.is_file())
    counts: Dict[str, Dict[str, int]] = {c: {"images": 0, "videos": 0, "skipped": 0} for c in info.cameras}
    next_frame: Dict[str, int] = {c: (max([f for f, _ in store.frames(session_id, c)], default=0) + 1) for c in info.cameras}
    manifest: List[Dict[str, Any]] = []
    for i, p in enumerate(files):
        cam = camera_of(p.relative_to(source), info.cameras)
        ext = p.suffix.lower()
        if cam is None or ext not in IMAGE_EXT | VIDEO_EXT:
            continue
        if ext in IMAGE_EXT:
            dest = sp / "frames" / cam / f"{next_frame[cam]:06d}{ext}"
            next_frame[cam] += 1
            counts[cam]["images"] += 1
        else:
            dest = sp / "raw" / cam / p.name
            if dest.exists():
                counts[cam]["skipped"] += 1
                continue
            counts[cam]["videos"] += 1
        dest.parent.mkdir(parents=True, exist_ok=True)
        if link:
            try:
                os.link(p, dest)
            except OSError:
                shutil.copy2(p, dest)
        else:
            shutil.copy2(p, dest)
        manifest.append({"source": str(p), "dest": str(dest.relative_to(sp)), "sha256": sha256(dest)})
        if progress:
            progress((i + 1) / len(files))
    prev = []
    mp = sp / "import_manifest.json"
    if mp.exists():
        prev = json.loads(mp.read_text(encoding="utf-8"))
    atomic_write_json(mp, prev + manifest)
    return counts
