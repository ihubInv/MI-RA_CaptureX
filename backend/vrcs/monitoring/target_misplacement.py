"""Telling camera movement from target movement (spec 9.1).

If the verification target was set down in the wrong place, every camera
appears to move by the same rigid transform D of the world:

    T_cam_world_apparent_i = T_cam_world_baseline_i @ D

RANSAC over the per-camera candidates D_i finds the transform most cameras
agree with. Cameras that fit it are the inliers used to place the target in
world coordinates; cameras that do not fit really moved.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Mapping

import numpy as np

from ..calibration.transforms import average_transforms, inv_T, pose_delta


@dataclass
class Consensus:
    D: np.ndarray  # world correction: T_apparent = T_baseline @ D
    inliers: List[str]
    outliers: List[str]
    residuals: Dict[str, tuple] = field(default_factory=dict)  # camera -> (mm, deg) misfit to D


def rigid_consensus(
    T_baseline: Mapping[str, np.ndarray],
    T_apparent: Mapping[str, np.ndarray],
    tol_mm: float,
    tol_deg: float,
    include_identity: bool = True,
) -> Consensus:
    """Find the world shift D most cameras agree with.

    Hypotheses are each camera's own D_i plus (``include_identity``) D = I,
    "the target is where it was placed". Most inliers wins; a tie goes to
    the identity, then to the smaller misfit. So with two cameras on a target
    and one of them bumped, the target is not declared moved on a coin flip.
    """
    cams = sorted(set(T_baseline) & set(T_apparent))
    if not cams:
        return Consensus(np.eye(4), [], [])
    cand = {c: inv_T(T_baseline[c]) @ T_apparent[c] for c in cams}

    def fit(D: np.ndarray) -> Dict[str, tuple]:
        return {c: pose_delta(T_baseline[c] @ D, T_apparent[c]) for c in cams}

    def inliers_of(r: Dict[str, tuple]) -> List[str]:
        return [k for k, (mm, deg) in r.items() if mm <= tol_mm and deg <= tol_deg]

    hyps: List[tuple] = [(cand[c], False) for c in cams]
    if include_identity:
        hyps.append((np.eye(4), True))
    best_key: tuple = (-1, -1, 0.0)
    best: List[str] = []
    best_is_identity = False
    for D, is_identity in hyps:
        r = fit(D)
        inl = inliers_of(r)
        cost = sum(min(mm / tol_mm, 1.0) + min(deg / tol_deg, 1.0) for mm, deg in r.values())
        key = (len(inl), int(is_identity), -cost)
        if key > best_key:
            best_key, best, best_is_identity = key, inl, is_identity
    if not best:
        return Consensus(np.eye(4), [], sorted(cams), fit(np.eye(4)))
    if best_is_identity:
        D = np.eye(4)
    else:
        D = average_transforms([cand[c] for c in best])
        r = fit(D)
        inl = inliers_of(r)
        if len(inl) >= len(best):
            best = inl
            D = average_transforms([cand[c] for c in best])
    r = fit(D)
    return Consensus(D=D, inliers=sorted(best), outliers=sorted(set(cams) - set(best)), residuals=r)


def transform_magnitude(D: np.ndarray, T_baseline: Mapping[str, np.ndarray], cams: List[str]) -> tuple:
    """Largest apparent camera shift (mm, deg) that D causes across the given cameras."""
    if not cams:
        return 0.0, 0.0
    deltas = [pose_delta(T_baseline[c], T_baseline[c] @ D) for c in cams]
    return max(d[0] for d in deltas), max(d[1] for d in deltas)
