"""Rigid-transform helpers.

Conventions (spec section 5 and 13), fixed for the whole project:

* Every transform is a 4x4 homogeneous matrix named ``T_<to>_<from>``.
  ``X_to = T_to_from @ X_from``.
* Camera frames follow OpenCV: x right, y down, z forward.
* A camera's extrinsics are ``T_cam_world`` (OpenCV ``R``, ``t``), so the
  camera centre in world coordinates is ``C = -R.T @ t``.
* Metres internally. Rotation vectors are only used at API edges and inside
  the optimiser parameterisation.
"""

from __future__ import annotations

from typing import Iterable, Sequence

import numpy as np
from numpy.typing import NDArray

Array = NDArray[np.float64]


def make_T(R: Array, t: Array) -> Array:
    T = np.eye(4)
    T[:3, :3] = np.asarray(R, dtype=float).reshape(3, 3)
    T[:3, 3] = np.asarray(t, dtype=float).reshape(3)
    return T


def inv_T(T: Array) -> Array:
    R = T[:3, :3]
    t = T[:3, 3]
    out = np.eye(4)
    out[:3, :3] = R.T
    out[:3, 3] = -R.T @ t
    return out


def R_t(T: Array) -> tuple[Array, Array]:
    return T[:3, :3].copy(), T[:3, 3].copy()


def rodrigues(rvec: Array) -> Array:
    """Rotation vector -> rotation matrix (single vector)."""
    return rodrigues_batch(np.asarray(rvec, dtype=float).reshape(1, 3))[0]


def rodrigues_batch(rvecs: Array) -> Array:
    """Vectorised Rodrigues: (N,3) rotation vectors -> (N,3,3) matrices."""
    rvecs = np.asarray(rvecs, dtype=float).reshape(-1, 3)
    theta = np.linalg.norm(rvecs, axis=1)
    small = theta < 1e-12
    safe = np.where(small, 1.0, theta)
    k = rvecs / safe[:, None]
    K = np.zeros((len(rvecs), 3, 3))
    K[:, 0, 1] = -k[:, 2]
    K[:, 0, 2] = k[:, 1]
    K[:, 1, 0] = k[:, 2]
    K[:, 1, 2] = -k[:, 0]
    K[:, 2, 0] = -k[:, 1]
    K[:, 2, 1] = k[:, 0]
    s = np.sin(theta)[:, None, None]
    c = (1.0 - np.cos(theta))[:, None, None]
    R = np.eye(3)[None] + s * K + c * (K @ K)
    # First-order expansion for tiny angles keeps derivatives smooth.
    if np.any(small):
        v = rvecs[small]
        Ks = np.zeros((len(v), 3, 3))
        Ks[:, 0, 1] = -v[:, 2]
        Ks[:, 0, 2] = v[:, 1]
        Ks[:, 1, 0] = v[:, 2]
        Ks[:, 1, 2] = -v[:, 0]
        Ks[:, 2, 0] = -v[:, 1]
        Ks[:, 2, 1] = v[:, 0]
        R[small] = np.eye(3)[None] + Ks
    return R


def rotvec(R: Array) -> Array:
    """Rotation matrix -> rotation vector (robust near 0 and pi)."""
    R = np.asarray(R, dtype=float).reshape(3, 3)
    w = np.array([R[2, 1] - R[1, 2], R[0, 2] - R[2, 0], R[1, 0] - R[0, 1]])
    s = np.linalg.norm(w) / 2.0
    c = (np.trace(R) - 1.0) / 2.0
    theta = float(np.arctan2(s, c))  # well conditioned at every angle
    if theta < 1e-9:
        return w / 2.0
    if np.pi - theta < 1e-4:
        # Near pi the antisymmetric part vanishes: take the axis from the symmetric part.
        A = (R + np.eye(3)) / 2.0
        i = int(np.argmax(np.diag(A)))
        axis = A[:, i] / np.sqrt(max(A[i, i], 1e-300))
        if np.dot(axis, w) < 0:
            axis = -axis
        return axis * theta
    return w * (theta / (2.0 * s))


def T_from_rvec_tvec(rvec: Array, tvec: Array) -> Array:
    return make_T(rodrigues(np.asarray(rvec).ravel()), np.asarray(tvec).ravel())


def rvec_tvec(T: Array) -> tuple[Array, Array]:
    return rotvec(T[:3, :3]), T[:3, 3].copy()


def rotation_angle_deg(R_a: Array, R_b: Array) -> float:
    """Geodesic angle between two rotations, in degrees (spec 9.1 dR)."""
    R = np.asarray(R_a).T @ np.asarray(R_b)
    return float(np.degrees(np.linalg.norm(rotvec(R))))


def camera_center(T_cam_world: Array) -> Array:
    R, t = R_t(T_cam_world)
    return -R.T @ t


def project_to_SO3(M: Array) -> Array:
    U, _, Vt = np.linalg.svd(M)
    D = np.diag([1.0, 1.0, np.sign(np.linalg.det(U @ Vt))])
    return U @ D @ Vt


def average_rotations(Rs: Sequence[Array], weights: Iterable[float] | None = None, iters: int = 10) -> Array:
    """Robust-ish mean on SO(3): chordal L2 start, then Weiszfeld-style L1 refinement.

    The L1 (geodesic median) refinement is what makes the edge estimate in
    section 8.4 robust to the occasional bad PnP solution.
    """
    Rs = [np.asarray(R, dtype=float) for R in Rs]
    w = np.ones(len(Rs)) if weights is None else np.asarray(list(weights), dtype=float)
    R_mean = project_to_SO3(sum(wi * Ri for wi, Ri in zip(w, Rs)))
    for _ in range(iters):
        vs = np.array([rotvec(R_mean.T @ R) for R in Rs])
        d = np.linalg.norm(vs, axis=1)
        wi = w / np.maximum(d, 1e-9)
        step = (wi[:, None] * vs).sum(0) / wi.sum()
        R_mean = R_mean @ rodrigues(step)
        if np.linalg.norm(step) < 1e-12:
            break
    return R_mean


def average_transforms(Ts: Sequence[Array]) -> Array:
    """Rotation geodesic median plus per-axis median translation (spec 8.4)."""
    R = average_rotations([T[:3, :3] for T in Ts])
    t = np.median(np.array([T[:3, 3] for T in Ts]), axis=0)
    return make_T(R, t)


def transform_points(T: Array, X: Array) -> Array:
    X = np.asarray(X, dtype=float).reshape(-1, 3)
    return X @ T[:3, :3].T + T[:3, 3]


def pose_delta(T_cam_world_a: Array, T_cam_world_b: Array) -> tuple[float, float]:
    """Translation change (mm) of the camera centre and rotation change (deg)."""
    dP = camera_center(T_cam_world_b) - camera_center(T_cam_world_a)
    dR = rotation_angle_deg(T_cam_world_a[:3, :3], T_cam_world_b[:3, :3])
    return float(np.linalg.norm(dP) * 1000.0), dR
