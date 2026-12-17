"""Frame quality checks before calibration (spec 7; FR-09).

| Check        | Method                                         | Default reject rule                          |
|--------------|------------------------------------------------|----------------------------------------------|
| Blur         | variance of Laplacian over the board region    | below the 20th percentile of the camera's session |
| Exposure     | share of board pixels clipped high or low      | more than 2% clipped                         |
| Corner count | ChArUco corners found                          | fewer than 12                                |
| Board tilt   | angle between board normal and optical axis    | kept; camera flagged if every frame is within 15 deg |
| Duplicates   | board pose too close to one already kept       | within 2 deg and 2% of image width           |

The operator can force any frame either way; overrides win and are logged.
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import cv2
import numpy as np

from ..calibration.camera_model import Intrinsics
from ..calibration.charuco import BoardSpec, Detection
from ..calibration.transforms import rodrigues, rotation_angle_deg


@dataclass
class QCRow:
    frame: int
    kept: bool
    reasons: List[str] = field(default_factory=list)
    n_corners: int = 0
    blur: Optional[float] = None
    clipped: Optional[float] = None
    tilt_deg: Optional[float] = None
    center_px: Optional[Tuple[float, float]] = None
    override: Optional[str] = None  # "keep" | "reject"


@dataclass
class CameraQC:
    camera_id: str
    rows: List[QCRow]
    flags: List[str] = field(default_factory=list)

    @property
    def kept_frames(self) -> List[int]:
        return [r.frame for r in self.rows if r.kept]

    def summary(self) -> Dict[str, Any]:
        reasons: Dict[str, int] = {}
        for r in self.rows:
            if not r.kept:
                for x in r.reasons:
                    key = x.split(":")[0]
                    reasons[key] = reasons.get(key, 0) + 1
        return {
            "camera_id": self.camera_id,
            "frames_total": len(self.rows),
            "frames_kept": len(self.kept_frames),
            "reject_reasons": reasons,
            "flags": self.flags,
        }


def board_mask(shape: Tuple[int, int], corners: np.ndarray, grow_px: int = 0) -> np.ndarray:
    hull = cv2.convexHull(corners.astype(np.float32)).astype(np.int32)
    m = np.zeros(shape, np.uint8)
    cv2.fillConvexPoly(m, hull, 255)
    if grow_px > 0:
        m = cv2.dilate(m, np.ones((grow_px, grow_px), np.uint8))
    return m > 0


def image_metrics(img: np.ndarray, det: Detection) -> Tuple[float, float]:
    """(blur score, clipped fraction) over the board region."""
    gray = img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    if gray.dtype != np.uint8:
        hi = float(np.iinfo(gray.dtype).max)
        lo_thr, hi_thr = 0.01 * hi, 0.99 * hi
    else:
        lo_thr, hi_thr = 2, 253
    mask = board_mask(gray.shape[:2], det.corners)
    if mask.sum() < 50:
        return 0.0, 1.0
    lap = cv2.Laplacian(gray, cv2.CV_64F)
    blur = float(lap[mask].var())
    px = gray[mask]
    clipped = float(np.mean((px <= lo_thr) | (px >= hi_thr)))
    return blur, clipped


def board_pose_tilt(det: Detection, board: BoardSpec, intr: Intrinsics) -> Tuple[Optional[float], Optional[np.ndarray]]:
    """Angle between board normal and the optical axis, and the board rotation (for duplicates)."""
    if len(det) < 6:
        return None, None
    ok, rvec, _t = cv2.solvePnP(det.object_points(board), det.corners, intr.K, intr.dist, flags=cv2.SOLVEPNP_IPPE)
    if not ok:
        return None, None
    R = rodrigues(rvec.ravel())
    n = R @ np.array([0.0, 0.0, 1.0])
    tilt = float(np.degrees(np.arccos(np.clip(abs(n[2]), -1.0, 1.0))))
    return tilt, R


def guess_intrinsics(image_size: Tuple[int, int]) -> Intrinsics:
    """Rough K for QC before intrinsics exist (tilt and duplicate checks only)."""
    w, h = image_size
    f = 1.2 * w
    return Intrinsics(K=np.array([[f, 0, w / 2], [0, f, h / 2], [0, 0, 1]]), dist=np.zeros(5), image_size=image_size)


def run_qc(
    camera_id: str,
    frames: Sequence[Tuple[int, Path]],
    detections: Mapping[int, Detection],
    board: BoardSpec,
    intrinsics: Optional[Intrinsics] = None,
    cfg: Optional[Mapping[str, Any]] = None,
    min_corners: int = 12,
    overrides: Optional[Mapping[int, str]] = None,
    image_loader: Any = None,
) -> CameraQC:
    cfg = dict(cfg or {})
    pct = float(cfg.get("blur_percentile", 20))
    max_clip = float(cfg.get("max_clipped_fraction", 0.02))
    min_spread = float(cfg.get("min_tilt_spread_deg", 15))
    dup_deg = float(cfg.get("duplicate_deg", 2.0))
    dup_frac = float(cfg.get("duplicate_frac_width", 0.02))
    load = image_loader or (lambda p: cv2.imread(str(p), cv2.IMREAD_UNCHANGED))
    overrides = overrides or {}

    rows: List[QCRow] = []
    rot: Dict[int, np.ndarray] = {}
    size: Optional[Tuple[int, int]] = None
    for f, path in frames:
        det = detections.get(f)
        row = QCRow(frame=f, kept=True, n_corners=len(det) if det is not None else 0)
        if det is None or len(det) < min_corners:
            row.kept = False
            row.reasons.append(f"corners: {row.n_corners} < {min_corners}")
            rows.append(row)
            continue
        img = load(path)
        if img is None:
            row.kept = False
            row.reasons.append("unreadable: image could not be loaded")
            rows.append(row)
            continue
        size = size or (img.shape[1], img.shape[0])
        row.blur, row.clipped = image_metrics(img, det)
        row.center_px = (float(det.corners[:, 0].mean()), float(det.corners[:, 1].mean()))
        tilt, R = board_pose_tilt(det, board, intrinsics or guess_intrinsics(size))
        row.tilt_deg = tilt
        if R is not None:
            rot[f] = R
        if row.clipped > max_clip:
            row.kept = False
            row.reasons.append(f"exposure: {100 * row.clipped:.1f}% of board pixels clipped")
        rows.append(row)

    # Blur: relative to this camera's own session.
    blurs = [r.blur for r in rows if r.blur is not None]
    if len(blurs) >= 5:
        thr = float(np.percentile(blurs, pct))
        for r in rows:
            if r.blur is not None and r.blur < thr:
                r.kept = False
                r.reasons.append(f"blur: {r.blur:.1f} below the session's {pct:g}th percentile {thr:.1f}")

    # Duplicates: board pose too close to one already kept (in frame order).
    width = size[0] if size else 1
    kept_poses: List[Tuple[np.ndarray, Tuple[float, float]]] = []
    for r in rows:
        if not r.kept or r.frame not in rot or r.center_px is None:
            continue
        for R, c in kept_poses:
            if rotation_angle_deg(R, rot[r.frame]) < dup_deg and np.hypot(c[0] - r.center_px[0], c[1] - r.center_px[1]) < dup_frac * width:
                r.kept = False
                r.reasons.append("duplicate: board pose too close to a kept frame")
                break
        else:
            kept_poses.append((rot[r.frame], r.center_px))

    for r in rows:
        o = overrides.get(r.frame)
        if o in ("keep", "reject"):
            r.override = o
            r.kept = o == "keep"

    flags: List[str] = []
    tilts = [r.tilt_deg for r in rows if r.kept and r.tilt_deg is not None]
    if tilts and max(tilts) < min_spread:
        flags.append(f"tilt: every kept frame is within {min_spread:g} deg of face-on; focal length will be poorly constrained")
    return CameraQC(camera_id, rows, flags)


def write_csv(qc: CameraQC, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["frame", "kept", "n_corners", "blur", "clipped", "tilt_deg", "override", "reasons"])
        for r in qc.rows:
            w.writerow([r.frame, int(r.kept), r.n_corners, _fmt(r.blur), _fmt(r.clipped), _fmt(r.tilt_deg), r.override or "", "; ".join(r.reasons)])


def read_csv(path: Path) -> List[Dict[str, Any]]:
    with open(path, "r", encoding="utf-8") as f:
        return [
            {
                "frame": int(row["frame"]),
                "kept": row["kept"] == "1",
                "n_corners": int(row["n_corners"]),
                "blur": _num(row["blur"]),
                "clipped": _num(row["clipped"]),
                "tilt_deg": _num(row["tilt_deg"]),
                "override": row["override"] or None,
                "reasons": [x for x in row["reasons"].split("; ") if x],
            }
            for row in csv.DictReader(f)
        ]


def load_overrides(path: Path) -> Dict[str, Dict[int, str]]:
    if not path.exists():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {cam: {int(k): v for k, v in d.items()} for cam, d in raw.items()}


def _fmt(v: Optional[float]) -> str:
    return "" if v is None else f"{v:.6g}"


def _num(s: str) -> Optional[float]:
    return float(s) if s else None
