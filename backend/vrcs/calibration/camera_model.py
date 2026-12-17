"""Pinhole + OpenCV distortion camera model, vectorised in NumPy.

``project`` reproduces ``cv2.projectPoints`` for the two models VRCS supports
(spec 8.3): ``opencv5`` (k1, k2, p1, p2, k3) and ``rational8``
(k1, k2, p1, p2, k3, k4, k5, k6). Bundle adjustment calls it hundreds of
thousands of times per iteration, so it avoids Python loops.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Tuple

import numpy as np

DIST_SIZES = {"opencv5": 5, "rational8": 8}
DIST_NAMES = ["k1", "k2", "p1", "p2", "k3", "k4", "k5", "k6"]


@dataclass
class Intrinsics:
    K: np.ndarray  # 3x3
    dist: np.ndarray  # (5,) or (8,)
    image_size: Tuple[int, int]  # (width, height)
    model: str = "opencv5"
    rms_px: float | None = None
    per_view_px: List[float] = field(default_factory=list)
    std_intrinsics: Dict[str, float] = field(default_factory=dict)
    n_views: int = 0

    def __post_init__(self) -> None:
        self.K = np.asarray(self.K, dtype=float).reshape(3, 3)
        n = DIST_SIZES[self.model]
        d = np.zeros(n)
        src = np.asarray(self.dist, dtype=float).ravel()[:n]
        d[: src.size] = src
        self.dist = d

    @property
    def fx(self) -> float:
        return float(self.K[0, 0])

    @property
    def fy(self) -> float:
        return float(self.K[1, 1])

    def to_dict(self) -> Dict[str, Any]:
        return {
            "K": self.K.tolist(),
            "dist": {"model": self.model, **{DIST_NAMES[i]: float(v) for i, v in enumerate(self.dist)}},
            "image_size": list(self.image_size),
            "rms_px": self.rms_px,
            "per_view_px": list(self.per_view_px),
            "std_intrinsics": dict(self.std_intrinsics),
            "n_views": self.n_views,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Intrinsics":
        dist = d["dist"]
        if isinstance(dist, dict):
            model = dist.get("model", "opencv5")
            coeffs = [dist.get(n, 0.0) for n in DIST_NAMES[: DIST_SIZES[model]]]
        else:
            coeffs = list(dist)
            model = "rational8" if len(coeffs) >= 8 else "opencv5"
        return cls(
            K=np.array(d["K"]),
            dist=np.array(coeffs),
            image_size=tuple(d.get("image_size") or d.get("resolution")),  # type: ignore[arg-type]
            model=model,
            rms_px=d.get("rms_px"),
            per_view_px=d.get("per_view_px", []),
            std_intrinsics=d.get("std_intrinsics", {}),
            n_views=d.get("n_views", 0),
        )


def distort_normalized(xy: np.ndarray, dist: np.ndarray) -> np.ndarray:
    """Apply OpenCV radial/tangential distortion to normalised image points (N,2)."""
    x, y = xy[:, 0], xy[:, 1]
    r2 = x * x + y * y
    r4 = r2 * r2
    r6 = r4 * r2
    k1, k2, p1, p2, k3 = dist[0], dist[1], dist[2], dist[3], dist[4]
    radial = 1.0 + k1 * r2 + k2 * r4 + k3 * r6
    if dist.size >= 8:
        k4, k5, k6 = dist[5], dist[6], dist[7]
        radial = radial / (1.0 + k4 * r2 + k5 * r4 + k6 * r6)
    xd = x * radial + 2.0 * p1 * x * y + p2 * (r2 + 2.0 * x * x)
    yd = y * radial + p1 * (r2 + 2.0 * y * y) + 2.0 * p2 * x * y
    return np.stack([xd, yd], axis=1)


def project(X_cam: np.ndarray, K: np.ndarray, dist: np.ndarray) -> np.ndarray:
    """Project camera-frame points (N,3) to pixels (N,2)."""
    z = X_cam[:, 2]
    xy = X_cam[:, :2] / z[:, None]
    xd = distort_normalized(xy, dist)
    u = K[0, 0] * xd[:, 0] + K[0, 1] * xd[:, 1] + K[0, 2]
    v = K[1, 1] * xd[:, 1] + K[1, 2]
    return np.stack([u, v], axis=1)


def project_world(X_world: np.ndarray, T_cam_world: np.ndarray, K: np.ndarray, dist: np.ndarray) -> np.ndarray:
    Xc = X_world @ T_cam_world[:3, :3].T + T_cam_world[:3, 3]
    return project(Xc, K, dist)


def undistort_points(uv: np.ndarray, K: np.ndarray, dist: np.ndarray) -> np.ndarray:
    """Pixels -> normalised, undistorted image coordinates (N,2)."""
    import cv2

    pts = np.asarray(uv, dtype=np.float64).reshape(-1, 1, 2)
    crit = (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 50, 1e-12)
    out = cv2.undistortPointsIter(pts, K, dist, None, None, crit)
    return out.reshape(-1, 2)
