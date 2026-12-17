"""Rig bundle adjustment over camera poses and board poses (spec 8.6, FR-16, FR-24).

Unknowns: 6 pose values per free camera, 6 per board observation (frame),
optionally the intrinsics of free cameras. Board corners are known in the
board frame, so no 3D points are solved for (ADR-001). Cost:

    min  sum_{i,f,k} rho( || x_ifk - pi(K_i, d_i, T_ci_w T_w_bf X_k) ||^2 )

with rho a Huber loss (1.5 px) and pi the OpenCV projection. The Jacobian
sparsity pattern is always passed: it is what makes 16 cameras x ~300 boards
finish in minutes.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Mapping, Optional, Sequence

import numpy as np
from scipy.optimize import least_squares
from scipy.sparse import coo_matrix

from .camera_model import Intrinsics
from .charuco import BoardSpec, Detection
from .transforms import make_T, rodrigues_batch, rotvec


@dataclass
class CameraStats:
    mean_px: float
    p95_px: float
    rms_px: float
    n_obs: int  # corner observations

    def to_dict(self) -> dict:
        return {"mean_px": self.mean_px, "p95_px": self.p95_px, "rms_px": self.rms_px, "n_obs": self.n_obs}


@dataclass
class BAResult:
    T_cam_ref: Dict[str, np.ndarray]
    T_ref_board: Dict[int, np.ndarray]
    intrinsics: Dict[str, Intrinsics]
    camera_stats: Dict[str, CameraStats]
    mean_px: float
    p95_px: float
    initial_mean_px: float
    cost: float
    nfev: int
    success: bool
    message: str
    seconds: float
    n_params: int
    n_residuals: int
    history: List[dict] = field(default_factory=list)


@dataclass
class _Obs:
    cam: np.ndarray  # (N,) camera index
    frame: np.ndarray  # (N,) frame index
    X: np.ndarray  # (N,3) board-frame points
    uv: np.ndarray  # (N,2) measured pixels


def _gather(
    detections: Mapping[str, Sequence[Detection]],
    cams: Sequence[str],
    frames: Sequence[int],
    board: BoardSpec,
) -> _Obs:
    ci = {c: i for i, c in enumerate(cams)}
    fi = {f: i for i, f in enumerate(frames)}
    corners = board.corner_points()
    cam_l, fr_l, X_l, uv_l = [], [], [], []
    for c, dets in detections.items():
        if c not in ci:
            continue
        for d in dets:
            if d.frame not in fi:
                continue
            n = len(d)
            cam_l.append(np.full(n, ci[c]))
            fr_l.append(np.full(n, fi[d.frame]))
            X_l.append(corners[d.ids])
            uv_l.append(d.corners)
    if not cam_l:
        return _Obs(np.zeros(0, int), np.zeros(0, int), np.zeros((0, 3)), np.zeros((0, 2)))
    return _Obs(np.concatenate(cam_l), np.concatenate(fr_l), np.concatenate(X_l), np.concatenate(uv_l))


def _project_batch(Xc: np.ndarray, intr: np.ndarray, n_dist: int) -> np.ndarray:
    """Per-point intrinsics: intr rows are [fx, fy, cx, cy, d0..dn]."""
    z = Xc[:, 2]
    z = np.where(np.abs(z) < 1e-9, 1e-9, z)
    x = Xc[:, 0] / z
    y = Xc[:, 1] / z
    r2 = x * x + y * y
    r4 = r2 * r2
    r6 = r4 * r2
    k1, k2, p1, p2, k3 = (intr[:, 4 + i] for i in range(5))
    radial = 1.0 + k1 * r2 + k2 * r4 + k3 * r6
    if n_dist >= 8:
        k4, k5, k6 = (intr[:, 9 + i] for i in range(3))
        radial = radial / (1.0 + k4 * r2 + k5 * r4 + k6 * r6)
    xd = x * radial + 2.0 * p1 * x * y + p2 * (r2 + 2.0 * x * x)
    yd = y * radial + p1 * (r2 + 2.0 * y * y) + 2.0 * p2 * x * y
    return np.stack([intr[:, 0] * xd + intr[:, 2], intr[:, 1] * yd + intr[:, 3]], axis=1)


def bundle_adjust(
    detections: Mapping[str, Sequence[Detection]],
    intrinsics: Mapping[str, Intrinsics],
    board: BoardSpec,
    T_cam_ref0: Mapping[str, np.ndarray],
    T_ref_board0: Mapping[int, np.ndarray],
    fixed_cameras: Sequence[str] = (),
    refine_intrinsics: bool = False,
    huber_px: float = 1.5,
    max_nfev: int = 200,
    progress: Optional[Callable[[dict], None]] = None,
) -> BAResult:
    """Refine every free camera pose and every board pose together.

    ``fixed_cameras`` hold their pose (and intrinsics) fixed: the reference
    camera in a full run, or every Stable camera in selective recalibration
    (spec 9.4) so the world frame does not drift. With no fixed cameras the
    first camera is held fixed to remove the gauge freedom.
    """
    t0 = time.time()
    cams = sorted(c for c in T_cam_ref0 if c in intrinsics)
    frames = sorted(T_ref_board0)
    fixed = [c for c in cams if c in set(fixed_cameras)] or [cams[0]]
    free = [c for c in cams if c not in fixed]
    models = {intrinsics[c].model for c in cams}
    n_dist = 8 if "rational8" in models else 5
    obs = _gather(detections, cams, frames, board)
    if obs.cam.size == 0:
        raise ValueError("no observations for bundle adjustment")

    nC, nF = len(cams), len(frames)
    free_idx = {cams.index(c): k for k, c in enumerate(free)}
    n_intr = 4 + n_dist
    intr_free = free if refine_intrinsics else []
    intr_idx = {cams.index(c): k for k, c in enumerate(intr_free)}

    off_cam = 0
    off_board = off_cam + 6 * len(free)
    off_intr = off_board + 6 * nF
    n_params = off_intr + n_intr * len(intr_free)

    intr0 = np.zeros((nC, n_intr))
    for i, c in enumerate(cams):
        K = intrinsics[c].K
        d = np.zeros(n_dist)
        d[: intrinsics[c].dist.size] = intrinsics[c].dist[:n_dist]
        intr0[i, :4] = [K[0, 0], K[1, 1], K[0, 2], K[1, 2]]
        intr0[i, 4:] = d

    x0 = np.zeros(n_params)
    cam_r0 = np.zeros((nC, 3))
    cam_t0 = np.zeros((nC, 3))
    for i, c in enumerate(cams):
        cam_r0[i] = rotvec(T_cam_ref0[c][:3, :3])
        cam_t0[i] = T_cam_ref0[c][:3, 3]
    for i, k in free_idx.items():
        x0[off_cam + 6 * k : off_cam + 6 * k + 3] = cam_r0[i]
        x0[off_cam + 6 * k + 3 : off_cam + 6 * k + 6] = cam_t0[i]
    for j, f in enumerate(frames):
        x0[off_board + 6 * j : off_board + 6 * j + 3] = rotvec(T_ref_board0[f][:3, :3])
        x0[off_board + 6 * j + 3 : off_board + 6 * j + 6] = T_ref_board0[f][:3, 3]
    for i, k in intr_idx.items():
        x0[off_intr + n_intr * k : off_intr + n_intr * (k + 1)] = intr0[i]

    free_rows = np.array(sorted(free_idx), dtype=int)
    free_cols = np.array([free_idx[i] for i in free_rows], dtype=int)
    intr_rows = np.array(sorted(intr_idx), dtype=int)
    intr_cols = np.array([intr_idx[i] for i in intr_rows], dtype=int)

    def unpack(x: np.ndarray):
        cr = cam_r0.copy()
        ct = cam_t0.copy()
        if free_rows.size:
            blk = x[off_cam : off_board].reshape(-1, 6)
            cr[free_rows] = blk[free_cols, :3]
            ct[free_rows] = blk[free_cols, 3:]
        b = x[off_board:off_intr].reshape(nF, 6)
        intr = intr0.copy()
        if intr_rows.size:
            intr[intr_rows] = x[off_intr:].reshape(-1, n_intr)[intr_cols]
        return cr, ct, b[:, :3], b[:, 3:], intr

    def predict(x: np.ndarray) -> np.ndarray:
        cr, ct, br, bt, intr = unpack(x)
        Rc = rodrigues_batch(cr)
        Rb = rodrigues_batch(br)
        Xr = np.einsum("nij,nj->ni", Rb[obs.frame], obs.X) + bt[obs.frame]
        Xc = np.einsum("nij,nj->ni", Rc[obs.cam], Xr) + ct[obs.cam]
        return _project_batch(Xc, intr[obs.cam], n_dist)

    history: List[dict] = []

    def residuals(x: np.ndarray) -> np.ndarray:
        return (predict(x) - obs.uv).ravel()

    # Jacobian sparsity: each observation's two rows touch its camera, its board and its intrinsics.
    N = obs.cam.size
    cam_col = np.full(nC, -1)
    for i, k in free_idx.items():
        cam_col[i] = k
    int_col = np.full(nC, -1)
    for i, k in intr_idx.items():
        int_col[i] = k
    rr: List[np.ndarray] = []
    cc: List[np.ndarray] = []
    obs_rows = np.arange(N)
    has_cam = cam_col[obs.cam] >= 0
    has_int = int_col[obs.cam] >= 0
    for r2 in (2 * obs_rows, 2 * obs_rows + 1):
        for k in range(6):
            rr.append(r2)
            cc.append(off_board + 6 * obs.frame + k)
            rr.append(r2[has_cam])
            cc.append(off_cam + 6 * cam_col[obs.cam[has_cam]] + k)
        for k in range(n_intr):
            rr.append(r2[has_int])
            cc.append(off_intr + n_intr * int_col[obs.cam[has_int]] + k)
    ri = np.concatenate(rr)
    S = coo_matrix((np.ones(ri.size, dtype=np.int8), (ri, np.concatenate(cc))), shape=(2 * N, n_params))

    r0 = residuals(x0).reshape(-1, 2)
    initial_mean = float(np.mean(np.linalg.norm(r0, axis=1)))
    if progress:
        progress({"stage": "bundle_adjustment", "iteration": 0, "mean_px": initial_mean})

    # Every few hundred evaluations report progress; least_squares has no callback.
    counter = {"n": 0}

    def residuals_logged(x: np.ndarray) -> np.ndarray:
        r = residuals(x)
        counter["n"] += 1
        if progress and counter["n"] % 200 == 0:
            e = float(np.mean(np.linalg.norm(r.reshape(-1, 2), axis=1)))
            msg = {"stage": "bundle_adjustment", "evaluations": counter["n"], "mean_px": e}
            history.append(msg)
            progress(msg)
        return r

    res = least_squares(
        residuals_logged,
        x0,
        jac_sparsity=S.tocsr(),
        method="trf",
        loss="huber",
        f_scale=huber_px,
        x_scale="jac",
        max_nfev=max_nfev,
        verbose=0,
    )

    cr, ct, br, bt, intr = unpack(res.x)
    Rc = rodrigues_batch(cr)
    Rb = rodrigues_batch(br)
    T_cam_ref = {c: make_T(Rc[i], ct[i]) for i, c in enumerate(cams)}
    T_ref_board = {f: make_T(Rb[j], bt[j]) for j, f in enumerate(frames)}
    out_intr: Dict[str, Intrinsics] = {}
    for i, c in enumerate(cams):
        src = intrinsics[c]
        if i in intr_idx:
            K = np.array([[intr[i, 0], src.K[0, 1], intr[i, 2]], [0, intr[i, 1], intr[i, 3]], [0, 0, 1]])
            out_intr[c] = Intrinsics(
                K=K,
                dist=intr[i, 4 : 4 + src.dist.size],
                image_size=src.image_size,
                model=src.model,
                rms_px=src.rms_px,
                std_intrinsics=src.std_intrinsics,
                n_views=src.n_views,
            )
        else:
            out_intr[c] = src

    err = np.linalg.norm(residuals(res.x).reshape(-1, 2), axis=1)
    stats: Dict[str, CameraStats] = {}
    for i, c in enumerate(cams):
        e = err[obs.cam == i]
        if e.size:
            stats[c] = CameraStats(float(e.mean()), float(np.percentile(e, 95)), float(np.sqrt(np.mean(e**2))), int(e.size))
        else:
            stats[c] = CameraStats(float("nan"), float("nan"), float("nan"), 0)

    return BAResult(
        T_cam_ref=T_cam_ref,
        T_ref_board=T_ref_board,
        intrinsics=out_intr,
        camera_stats=stats,
        mean_px=float(err.mean()),
        p95_px=float(np.percentile(err, 95)),
        initial_mean_px=initial_mean,
        cost=float(res.cost),
        nfev=int(res.nfev),
        success=bool(res.success),
        message=str(res.message),
        seconds=time.time() - t0,
        n_params=n_params,
        n_residuals=2 * N,
        history=history,
    )


def reprojection_errors(
    detections: Mapping[str, Sequence[Detection]],
    intrinsics: Mapping[str, Intrinsics],
    board: BoardSpec,
    T_cam_ref: Mapping[str, np.ndarray],
    T_ref_board: Mapping[int, np.ndarray],
) -> Dict[str, np.ndarray]:
    """Per-camera pixel errors for every corner, given fixed poses."""
    from .camera_model import project
    from .transforms import transform_points

    corners = board.corner_points()
    out: Dict[str, np.ndarray] = {}
    for c, dets in detections.items():
        if c not in T_cam_ref:
            continue
        errs = []
        for d in dets:
            if d.frame not in T_ref_board:
                continue
            T = T_cam_ref[c] @ T_ref_board[d.frame]
            uv = project(transform_points(T, corners[d.ids]), intrinsics[c].K, intrinsics[c].dist)
            errs.append(np.linalg.norm(uv - d.corners, axis=1))
        out[c] = np.concatenate(errs) if errs else np.zeros(0)
    return out
