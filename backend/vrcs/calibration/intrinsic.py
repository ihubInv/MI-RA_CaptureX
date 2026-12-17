"""Per-camera intrinsic calibration (spec 8.3, FR-12, NFR-01)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

import cv2
import numpy as np

from .camera_model import DIST_SIZES, Intrinsics
from .charuco import BoardSpec, Detection


class CalibrationError(Exception):
    """Raised with a stable ``code`` the API maps to its error body (spec 11)."""

    def __init__(self, code: str, message: str, details: Optional[dict] = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


@dataclass
class IntrinsicResult:
    intrinsics: Intrinsics
    used_frames: List[int]
    dropped_frames: List[int]
    first_pass_rms: float
    rvecs: List[np.ndarray] = field(default_factory=list)
    tvecs: List[np.ndarray] = field(default_factory=list)

    @property
    def rms(self) -> float:
        return float(self.intrinsics.rms_px or 0.0)


def _flags(model: str, fix_k3: bool = False) -> int:
    flags = 0
    if model == "rational8":
        flags |= cv2.CALIB_RATIONAL_MODEL
    if fix_k3:
        flags |= cv2.CALIB_FIX_K3
    return flags


def _points(detections: Sequence[Detection], board: BoardSpec) -> Tuple[List[np.ndarray], List[np.ndarray]]:
    obj = [d.object_points(board).astype(np.float32).reshape(-1, 1, 3) for d in detections]
    img = [d.corners.astype(np.float32).reshape(-1, 1, 2) for d in detections]
    return obj, img


def calibrate_intrinsics(
    detections: Sequence[Detection],
    board: BoardSpec,
    image_size: Tuple[int, int],
    model: str = "opencv5",
    outlier_factor: float = 3.0,
    min_views: int = 8,
    K_guess: Optional[np.ndarray] = None,
) -> IntrinsicResult:
    """Compute K and distortion with RMS and per-view reprojection error.

    After the first pass, views with error above ``outlier_factor`` times the
    median are dropped and calibration runs again (spec 8.3). Standard
    deviations of fx, fy, cx, cy are kept: large values mean the board did
    not cover enough angles or depths.
    """
    if model not in DIST_SIZES:
        raise CalibrationError("BAD_MODEL", f"unknown distortion model {model!r}")
    dets = [d for d in detections if len(d) >= 6]
    if len(dets) < min_views:
        raise CalibrationError(
            "TOO_FEW_VIEWS",
            f"need at least {min_views} usable views, have {len(dets)}",
            {"usable_views": len(dets)},
        )

    def run(ds: Sequence[Detection]) -> Tuple[float, np.ndarray, np.ndarray, list, list, np.ndarray, np.ndarray]:
        obj, img = _points(ds, board)
        flags = _flags(model)
        K0 = None
        if K_guess is not None:
            K0 = np.asarray(K_guess, dtype=np.float64).copy()
            flags |= cv2.CALIB_USE_INTRINSIC_GUESS
        crit = (cv2.TERM_CRITERIA_COUNT + cv2.TERM_CRITERIA_EPS, 100, 1e-10)
        rms, K, dist, rvecs, tvecs, std_int, _std_ext, per_view = cv2.calibrateCameraExtended(
            obj, img, tuple(int(v) for v in image_size), K0, None, flags=flags, criteria=crit
        )
        return float(rms), K, dist.ravel(), list(rvecs), list(tvecs), std_int.ravel(), per_view.ravel()

    rms0, K, dist, rvecs, tvecs, std_int, per_view = run(dets)
    med = float(np.median(per_view))
    keep = [i for i, e in enumerate(per_view) if e <= outlier_factor * med] if med > 0 else list(range(len(dets)))
    dropped = [dets[i].frame for i in range(len(dets)) if i not in set(keep)]
    if dropped and len(keep) >= min_views:
        dets = [dets[i] for i in keep]
        rms, K, dist, rvecs, tvecs, std_int, per_view = run(dets)
    else:
        rms = rms0
        dropped = []

    std = {"fx": float(std_int[0]), "fy": float(std_int[1]), "cx": float(std_int[2]), "cy": float(std_int[3])}
    intr = Intrinsics(
        K=K,
        dist=dist,
        image_size=(int(image_size[0]), int(image_size[1])),
        model=model,
        rms_px=float(rms),
        per_view_px=[float(e) for e in per_view],
        std_intrinsics=std,
        n_views=len(dets),
    )
    return IntrinsicResult(
        intrinsics=intr,
        used_frames=[d.frame for d in dets],
        dropped_frames=dropped,
        first_pass_rms=rms0,
        rvecs=[np.asarray(r).ravel() for r in rvecs],
        tvecs=[np.asarray(t).ravel() for t in tvecs],
    )


def coverage_heatmap(
    detections: Sequence[Detection], image_size: Tuple[int, int], grid: Tuple[int, int] = (16, 12)
) -> np.ndarray:
    """Corner counts per image cell (FR-13). Zero cells are regions with no samples."""
    w, h = image_size
    gx, gy = grid
    H = np.zeros((gy, gx), dtype=np.int64)
    for d in detections:
        cx = np.clip((d.corners[:, 0] / w * gx).astype(int), 0, gx - 1)
        cy = np.clip((d.corners[:, 1] / h * gy).astype(int), 0, gy - 1)
        np.add.at(H, (cy, cx), 1)
    return H
