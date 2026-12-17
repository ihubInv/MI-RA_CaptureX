"""Profile versions and profile files (spec 9.5, 10.2, 10.3; FR-19, FR-20, NFR-08).

rig_version is MAJOR.MINOR: MAJOR goes up when any intrinsics change (new
lens, body swap, resolution change); MINOR for an extrinsics-only change.

Every approved profile is written to
calibration_profiles/versions/v<rig_version>/rig.json plus one file per
camera, so downstream tools can use the calibration even if the database is
lost. Version folders are written once and never changed.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

import numpy as np

from ..calibration.camera_model import DIST_NAMES
from ..calibration.world_frame import WORLD_FRAME_INFO


class ProfileExists(Exception):
    pass


def parse_version(v: str) -> tuple:
    major, minor = v.split(".")
    return int(major), int(minor)


def next_version(previous: Optional[str], intrinsics_changed: bool) -> str:
    if not previous:
        return "1.0"
    major, minor = parse_version(previous)
    return f"{major + 1}.0" if intrinsics_changed else f"{major}.{minor + 1}"


def latest_version(versions: List[str]) -> Optional[str]:
    return max(versions, key=parse_version) if versions else None


def camera_entry(
    camera_id: str,
    K: Any,
    dist: Mapping[str, Any],
    R: Any,
    t: Any,
    resolution: Optional[List[int]] = None,
    serial: str = "",
    lens: Optional[Mapping[str, Any]] = None,
    rms_px: Optional[float] = None,
    p95_px: Optional[float] = None,
    n_obs: Optional[int] = None,
    intrinsics_source_profile: Optional[str] = None,
) -> Dict[str, Any]:
    R_ = np.asarray(R, dtype=float)
    t_ = np.asarray(t, dtype=float).ravel()
    return {
        "camera_id": camera_id,
        "serial": serial,
        "resolution": list(resolution) if resolution else None,
        "lens": {
            "model": (lens or {}).get("model"),
            "focal_mm": (lens or {}).get("focal_mm"),
            "focus_normalised": (lens or {}).get("focus_normalised"),
            "iris": (lens or {}).get("iris"),
        },
        "K": np.asarray(K, dtype=float).tolist(),
        "dist": dict(dist),
        "R": R_.tolist(),
        "t": t_.tolist(),
        "center_m": (-R_.T @ t_).tolist(),
        "rms_px": rms_px,
        "p95_px": p95_px,
        "n_obs": n_obs,
        "intrinsics_source_profile": intrinsics_source_profile,
    }


def dist_dict(model: str, coeffs: Any) -> Dict[str, Any]:
    c = np.asarray(coeffs, dtype=float).ravel()
    return {"model": model, **{DIST_NAMES[i]: float(v) for i, v in enumerate(c)}}


def rig_document(
    rig_version: str,
    status: str,
    cameras: List[Dict[str, Any]],
    board: Mapping[str, Any],
    quality: Mapping[str, Any],
    provenance: Mapping[str, Any],
    approved_by: Optional[str] = None,
    approved_at: Optional[str] = None,
    extras: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """The rig.json document (spec 10.3)."""
    doc: Dict[str, Any] = {
        "rig_version": rig_version,
        "status": status,
        "approved_by": approved_by,
        "approved_at": approved_at,
        "world_frame": dict(WORLD_FRAME_INFO),
        "board": {k: board.get(k) for k in ("id", "square_mm", "marker_mm", "dictionary")},
        "quality": {
            "mean_reproj_px": quality.get("mean_reproj_px"),
            "p95_reproj_px": quality.get("p95_reproj_px"),
            "scale_error_mm": quality.get("scale_error_mm"),
        },
        "cameras": sorted(cameras, key=lambda c: c["camera_id"]),
        "provenance": dict(provenance),
    }
    if extras:
        doc.update(extras)
    return doc


def version_dir(profiles_root: Path, rig_version: str) -> Path:
    return Path(profiles_root) / "versions" / f"v{rig_version}"


def write_profile_files(profiles_root: Path, doc: Mapping[str, Any]) -> Path:
    """Write versions/v<ver>/rig.json and cameras/<id>.json once; refuse to overwrite.

    Files are written to a temporary folder and renamed into place, so a
    crash never leaves a partial version folder (NFR-10).
    """
    dest = version_dir(profiles_root, doc["rig_version"])
    if dest.exists():
        raise ProfileExists(f"{dest} already exists; profile versions are never overwritten")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(dir=str(dest.parent), prefix=f".v{doc['rig_version']}."))
    try:
        (tmp / "rig.json").write_text(json.dumps(doc, indent=2), encoding="utf-8")
        cams = tmp / "cameras"
        cams.mkdir()
        for c in doc["cameras"]:
            (cams / f"{c['camera_id']}.json").write_text(json.dumps(c, indent=2), encoding="utf-8")
        os.replace(tmp, dest)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return dest


def set_baseline(profiles_root: Path, rig_version: str) -> None:
    """calibration_profiles/baseline -> versions/v<ver> (symlink; a pointer file where symlinks are not allowed)."""
    root = Path(profiles_root)
    link = root / "baseline"
    target = Path("versions") / f"v{rig_version}"
    if link.is_symlink() or link.exists():
        if link.is_symlink() or link.is_file():
            link.unlink()
        else:
            shutil.rmtree(link)
    try:
        os.symlink(target, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pass
    (root / "baseline.json").write_text(json.dumps({"rig_version": rig_version, "path": str(target)}), encoding="utf-8")


def read_profile(profiles_root: Path, rig_version: str) -> Dict[str, Any]:
    return json.loads((version_dir(profiles_root, rig_version) / "rig.json").read_text(encoding="utf-8"))
