"""Independent checks of a calibration: triangulation and metric scale (spec 8.7, FR-18, NFR-03)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np
from scipy.optimize import least_squares

from .camera_model import Intrinsics, project, undistort_points
from .charuco import BoardSpec, Detection
from .transforms import T_from_rvec_tvec, average_transforms, inv_T, rvec_tvec, transform_points


def triangulate(
    observations: Sequence[Tuple[np.ndarray, Intrinsics, np.ndarray]],
    refine: bool = True,
) -> Tuple[np.ndarray, float]:
    """Triangulate one 3D world point from >= 2 views.

    ``observations`` holds (T_cam_world, intrinsics, uv). Linear DLT on
    undistorted coordinates, then a nonlinear refinement on pixel error.
    Returns (X_world, rms_px).
    """
    if len(observations) < 2:
        raise ValueError("need at least two views to triangulate")
    A = []
    for T, intr, uv in observations:
        xn = undistort_points(np.asarray(uv).reshape(1, 2), intr.K, intr.dist)[0]
        P = T[:3, :]
        A.append(xn[0] * P[2] - P[0])
        A.append(xn[1] * P[2] - P[1])
    _, _, Vt = np.linalg.svd(np.array(A))
    X = Vt[-1, :3] / Vt[-1, 3]

    def res(x: np.ndarray) -> np.ndarray:
        out = []
        for T, intr, uv in observations:
            out.append(project(transform_points(T, x[None]), intr.K, intr.dist)[0] - np.asarray(uv).ravel())
        return np.concatenate(out)

    if refine:
        X = least_squares(res, X, method="lm").x
    r = res(X).reshape(-1, 2)
    return X, float(np.sqrt(np.mean(np.sum(r**2, axis=1))))


def board_world_pose(
    detections: Mapping[str, Detection],
    intrinsics: Mapping[str, Intrinsics],
    T_cam_world: Mapping[str, np.ndarray],
    board: BoardSpec,
) -> Tuple[np.ndarray, float, List[str]]:
    """Pose of one board seen at one instant by several calibrated cameras.

    Cameras are held fixed; only the 6 board-pose values are solved.
    Returns (T_world_board, rms_px, cameras used).
    """
    from .graph import solve_board_pose

    cams = [c for c in detections if c in T_cam_world and c in intrinsics and len(detections[c]) >= 6]
    if not cams:
        raise ValueError("board not seen by any calibrated camera")
    inits = []
    for c in cams:
        T_cam_board, _ = solve_board_pose(detections[c], board, intrinsics[c])
        inits.append(inv_T(T_cam_world[c]) @ T_cam_board)
    T0 = average_transforms(inits)
    corners = board.corner_points()

    def res(x: np.ndarray) -> np.ndarray:
        T_wb = T_from_rvec_tvec(x[:3], x[3:])
        out = []
        for c in cams:
            d = detections[c]
            Xw = transform_points(T_wb, corners[d.ids])
            uv = project(transform_points(T_cam_world[c], Xw), intrinsics[c].K, intrinsics[c].dist)
            out.append((uv - d.corners).ravel())
        return np.concatenate(out)

    r0, t0 = rvec_tvec(T0)
    sol = least_squares(res, np.concatenate([r0, t0]), loss="huber", f_scale=1.5)
    r = sol.fun.reshape(-1, 2)
    return T_from_rvec_tvec(sol.x[:3], sol.x[3:]), float(np.sqrt(np.mean(np.sum(r**2, axis=1)))), cams


@dataclass
class ScaleCheck:
    known_mm: float
    measured_mm: float

    @property
    def error_mm(self) -> float:
        return self.measured_mm - self.known_mm

    def to_dict(self) -> Dict[str, float]:
        return {"known_mm": self.known_mm, "measured_mm": self.measured_mm, "error_mm": self.error_mm}


def scale_check_points(X_a: np.ndarray, X_b: np.ndarray, known_mm: float) -> ScaleCheck:
    """Compare a triangulated distance with a measured physical one (scale bar or two markers)."""
    d = float(np.linalg.norm(np.asarray(X_a) - np.asarray(X_b)) * 1000.0)
    return ScaleCheck(known_mm=known_mm, measured_mm=d)


def scale_check_two_boards(
    det_a: Mapping[str, Detection],
    det_b: Mapping[str, Detection],
    board_a: BoardSpec,
    board_b: BoardSpec,
    intrinsics: Mapping[str, Intrinsics],
    T_cam_world: Mapping[str, np.ndarray],
    known_center_distance_mm: float,
) -> ScaleCheck:
    """Two boards placed a measured distance apart (board centre to board centre)."""
    Ta, _, _ = board_world_pose(det_a, intrinsics, T_cam_world, board_a)
    Tb, _, _ = board_world_pose(det_b, intrinsics, T_cam_world, board_b)
    ca = transform_points(Ta, board_a.center_point()[None])[0]
    cb = transform_points(Tb, board_b.center_point()[None])[0]
    return scale_check_points(ca, cb, known_center_distance_mm)


def summarize_errors(errs: np.ndarray) -> Dict[str, Optional[float]]:
    if errs.size == 0:
        return {"mean_px": None, "p95_px": None, "rms_px": None, "n": 0}
    return {
        "mean_px": float(errs.mean()),
        "p95_px": float(np.percentile(errs, 95)),
        "rms_px": float(np.sqrt(np.mean(errs**2))),
        "n": int(errs.size),
    }
