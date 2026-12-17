"""Take import: find the clips of VRCS takes in a folder and file them under a session.

The operator copies the cameras' drives (or the renders made from them) into any
folder, in any layout. Each take recorded through VRCS knows the clip every camera
wrote (name and start timecode), so the folder is matched against the takes:

1. by file name: the camera's clip name, or that name with a suffix (a Resolve render);
2. otherwise by the start timecode stored in the file, which is unique per camera
   because the cameras' clocks run apart (software sync, spec 6).

BRAW cannot be decoded here, so a camera whose only file is .braw is listed as
needing a conversion (DaVinci Resolve: render with the source file name kept).
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from .clip_sync import read_start_timecode
from .sessions import VIDEO_EXT, SessionStore, atomic_write_json, sha256
from .takes import clip_matches

BRAW = ".braw"
MAX_TIMECODE_PROBES = 400  # ffprobe calls per scan, for files no name matched


def _video_files(source: Path) -> List[Path]:
    return sorted(p for p in Path(source).rglob("*") if p.is_file() and p.suffix.lower() in VIDEO_EXT)


def _file_entry(p: Path, by: str) -> Dict[str, Any]:
    try:
        size = p.stat().st_size
    except OSError:
        size = None
    return {"path": str(p), "name": p.name, "size": size, "braw": p.suffix.lower() == BRAW, "matched_by": by}


def _pick(files: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The file to use for a camera: a decodable one (largest first), never BRAW."""
    usable = [f for f in files if not f["braw"]]
    return max(usable, key=lambda f: f["size"] or 0) if usable else None


def scan_folder(
    source: Path,
    takes: List[Mapping[str, Any]],
    take_id: Optional[str] = None,
    read_timecode: Callable[[Path], Optional[str]] = read_start_timecode,
    progress: Optional[Callable[[float], None]] = None,
) -> Dict[str, Any]:
    """Which files in ``source`` belong to which take and camera. Reads only; copies nothing."""
    source = Path(source)
    if not source.is_dir():
        raise FileNotFoundError(str(source))
    takes = [t for t in takes if (t.get("clips") and (take_id is None or t.get("take_id") == take_id))]
    files = _video_files(source)
    found: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    unmatched: List[Path] = []
    for p in files:
        hits = [(str(t["take_id"]), cam) for t in takes for cam, c in (t.get("clips") or {}).items()
                if c and clip_matches(p.name, c.get("name"))]
        if len(hits) == 1:
            found.setdefault(hits[0], []).append(_file_entry(p, "name"))
        else:
            # No name match, or two cameras wrote the same name (same camera id set on
            # both): the start timecode tells them apart.
            unmatched.append(p)
    by_tc: Dict[str, List[Tuple[str, str]]] = {}
    for t in takes:
        for cam, c in (t.get("clips") or {}).items():
            if c and c.get("start_timecode"):
                by_tc.setdefault(str(c["start_timecode"]), []).append((str(t["take_id"]), cam))
    left: List[str] = []
    probes = [p for p in unmatched if p.suffix.lower() != BRAW][:MAX_TIMECODE_PROBES]
    for i, p in enumerate(unmatched):
        tc = read_timecode(p) if p in probes else None
        hits = by_tc.get(str(tc), []) if tc else []
        if tc and len(hits) > 1:
            # Same timecode on two cameras: keep the ones whose clip name also fits, if any.
            named = [h for h in hits if clip_matches(p.name, _clip(takes, h).get("name"))]
            hits = named or hits
        if len(hits) == 1:
            found.setdefault(hits[0], []).append(_file_entry(p, "timecode"))
        else:
            left.append(str(p))
        if progress:
            progress((i + 1) / max(1, len(unmatched)))
    out: List[Dict[str, Any]] = []
    for t in takes:
        tid = str(t["take_id"])
        cams: Dict[str, Any] = {}
        for cam in t.get("camera_ids") or []:
            c = (t.get("clips") or {}).get(cam) or {}
            fl = found.get((tid, cam), [])
            pick = _pick(fl)
            state = "ready" if pick else ("braw_only" if fl else "missing")
            cams[cam] = {"clip_name": c.get("name"), "start_timecode": c.get("start_timecode"), "files": fl,
                         "use": pick["path"] if pick else None, "state": state}
        if not any(v["files"] for v in cams.values()):
            continue
        n = {s: sum(1 for v in cams.values() if v["state"] == s) for s in ("ready", "braw_only", "missing")}
        out.append({"take_id": tid, "started_at": t.get("started_at"), "fps": t.get("fps"),
                    "camera_count": len(cams), "ready": n["ready"], "braw_only": n["braw_only"],
                    "missing": n["missing"], "cameras": cams})
    out.sort(key=lambda x: str(x["started_at"] or ""), reverse=True)
    return {"source": str(source), "video_files": len(files), "takes": out,
            "unmatched": left[:50], "unmatched_count": len(left)}


def _clip(takes: List[Mapping[str, Any]], hit: Tuple[str, str]) -> Mapping[str, Any]:
    for t in takes:
        if t.get("take_id") == hit[0]:
            return (t.get("clips") or {}).get(hit[1]) or {}
    return {}


def import_take(
    store: SessionStore,
    session_id: str,
    take_scan: Mapping[str, Any],
    link: bool = False,
    progress: Optional[Callable[[float], None]] = None,
) -> Dict[str, Any]:
    """Copy (or hard-link) each camera's chosen file of one scanned take to raw/CAM_xx/.

    Cameras that are not in the session are skipped. A file already there with the
    same name and size is kept as it is.
    """
    info = store.load(session_id)
    sp = store.path(session_id)
    cams = take_scan["cameras"]
    todo = [(c, Path(v["use"])) for c, v in sorted(cams.items()) if v.get("use") and c in info.cameras]
    total = sum((p.stat().st_size for _, p in todo), 0) or 1
    done_bytes = 0
    imported: Dict[str, str] = {}
    skipped: Dict[str, str] = {}
    manifest: List[Dict[str, Any]] = []
    for cam, v in sorted(cams.items()):
        if cam not in info.cameras:
            skipped[cam] = "camera not in this session"
        elif not v.get("use"):
            skipped[cam] = "only BRAW found (convert it first)" if v.get("state") == "braw_only" else "no file found"
    for cam, src in todo:
        dest = sp / "raw" / cam / src.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        size = src.stat().st_size
        if not (dest.exists() and dest.stat().st_size == size):
            if link:
                try:
                    if dest.exists():
                        dest.unlink()
                    os.link(src, dest)
                except OSError:
                    shutil.copy2(src, dest)
            else:
                shutil.copy2(src, dest)
            manifest.append({"source": str(src), "dest": str(dest.relative_to(sp)), "sha256": sha256(dest),
                             "take_id": take_scan["take_id"], "camera_id": cam})
        imported[cam] = src.name
        done_bytes += size
        if progress:
            progress(done_bytes / total)
    if manifest:
        mp = sp / "import_manifest.json"
        prev = json.loads(mp.read_text(encoding="utf-8")) if mp.exists() else []
        atomic_write_json(mp, prev + manifest)
    return {"take_id": take_scan["take_id"], "imported": imported, "skipped": skipped}
