"""SE(3) pose-graph optimisation of the camera graph.

Each edge (a, b) of the camera graph carries a measured relative pose
``T_a_b`` (robust average over every board view the two cameras shared)
and a weight from the number of shared views. Chaining poses along the
spanning tree (``graph.chain_poses``) uses only N-1 of those edges; the
pose graph uses all of them, spreading the error over every loop so no
camera far from the reference inherits the drift of a long chain. The
result is a better starting point for bundle adjustment and a per-edge
consistency report: an edge whose measurement disagrees with the optimised
poses points to a bad board view or a camera that moved mid-session.

Residual of edge (a, b), with E = inv(T_a_b_meas) @ T_a_ref @ inv(T_b_ref):
    [w_rot * log(E_R), E_t] * sqrt(n_shared)
The reference camera is held at the identity (gauge).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Optional, Tuple

import numpy as np
from scipy.optimize import least_squares
from scipy.sparse import lil_matrix

from ..calibration.graph import BoardPoses, CameraGraph, relative_pose
from ..calibration.transforms import inv_T, make_T, rodrigues, rotvec

Edge = Tuple[str, str]


@dataclass
class EdgeResidual:
    a: str
    b: str
    n_shared: int
    trans_mm: float
    rot_deg: float

    def to_dict(self) -> dict:
        return {"a": self.a, "b": self.b, "n_shared": self.n_shared,
                "trans_mm": round(self.trans_mm, 3), "rot_deg": round(self.rot_deg, 4)}


@dataclass
class PoseGraphResult:
    T_cam_ref: Dict[str, np.ndarray]
    reference: str
    edges_before: List[EdgeResidual]
    edges_after: List[EdgeResidual]
    nfev: int = 0
    converged: bool = True
    inconsistent: List[EdgeResidual] = field(default_factory=list)

    def summary(self) -> dict:
        def stats(es: List[EdgeResidual]) -> dict:
            if not es:
                return {"median_mm": None, "max_mm": None, "median_deg": None, "max_deg": None}
            mm = np.array([e.trans_mm for e in es])
            dg = np.array([e.rot_deg for e in es])
            return {"median_mm": round(float(np.median(mm)), 3), "max_mm": round(float(mm.max()), 3),
                    "median_deg": round(float(np.median(dg)), 4), "max_deg": round(float(dg.max()), 4)}

        return {
            "reference": self.reference,
            "edges": len(self.edges_after),
            "before": stats(self.edges_before),
            "after": stats(self.edges_after),
            "nfev": self.nfev,
            "converged": self.converged,
            "inconsistent_edges": [e.to_dict() for e in self.inconsistent],
        }


def edge_measurements(poses: BoardPoses, graph: CameraGraph, min_shared: int = 1) -> Dict[Edge, Tuple[np.ndarray, int]]:
    """Measured T_a_b and shared-view count for every edge of the camera graph."""
    out: Dict[Edge, Tuple[np.ndarray, int]] = {}
    for (a, b), n in graph.edges.items():
        if n >= min_shared and a in poses and b in poses:
            out[(a, b)] = relative_pose(poses, a, b)
    return out


def edge_residuals(T_cam_ref: Mapping[str, np.ndarray], meas: Mapping[Edge, Tuple[np.ndarray, int]]) -> List[EdgeResidual]:
    out = []
    for (a, b), (T_ab, n) in meas.items():
        if a not in T_cam_ref or b not in T_cam_ref:
            continue
        E = inv_T(T_ab) @ T_cam_ref[a] @ inv_T(T_cam_ref[b])
        out.append(EdgeResidual(a, b, int(n), float(np.linalg.norm(E[:3, 3]) * 1000.0),
                                float(np.degrees(np.linalg.norm(rotvec(E[:3, :3]))))))
    return out


def optimise_pose_graph(
    T_cam_ref0: Mapping[str, np.ndarray],
    meas: Mapping[Edge, Tuple[np.ndarray, int]],
    reference: str,
    rot_weight_m: float = 2.0,
    huber_m: float = 0.01,
    max_nfev: int = 100,
    inconsistent_mm: float = 10.0,
    inconsistent_deg: float = 0.5,
) -> PoseGraphResult:
    """Optimise T_cam_ref for every camera except ``reference`` (held at its initial pose).

    ``rot_weight_m`` turns radians into metres so rotation and translation
    errors are comparable (1 mrad at 2 m is 2 mm). ``huber_m`` is where the
    robust loss starts down-weighting an edge.
    """
    cams = sorted(T_cam_ref0)
    free = [c for c in cams if c != reference]
    idx = {c: i for i, c in enumerate(free)}
    edges = [(a, b, T_ab, n) for (a, b), (T_ab, n) in meas.items() if a in T_cam_ref0 and b in T_cam_ref0]
    before = edge_residuals(T_cam_ref0, meas)
    if not free or not edges:
        return PoseGraphResult({c: np.asarray(T, float) for c, T in T_cam_ref0.items()}, reference, before, before)

    T_fixed = np.asarray(T_cam_ref0[reference], dtype=float)
    inv_meas = [inv_T(T_ab) for _a, _b, T_ab, _n in edges]
    sw = np.sqrt(np.array([max(n, 1) for *_x, n in edges], dtype=float))
    x0 = np.concatenate([np.r_[rotvec(T_cam_ref0[c][:3, :3]), T_cam_ref0[c][:3, 3]] for c in free])

    def unpack(x: np.ndarray) -> Dict[str, np.ndarray]:
        T = {reference: T_fixed}
        for c, i in idx.items():
            p = x[6 * i: 6 * i + 6]
            T[c] = make_T(rodrigues(p[:3]), p[3:])
        return T

    def fun(x: np.ndarray) -> np.ndarray:
        T = unpack(x)
        r = np.empty(6 * len(edges))
        for k, (a, b, _T_ab, _n) in enumerate(edges):
            E = inv_meas[k] @ T[a] @ inv_T(T[b])
            r[6 * k: 6 * k + 3] = rot_weight_m * rotvec(E[:3, :3]) * sw[k]
            r[6 * k + 3: 6 * k + 6] = E[:3, 3] * sw[k]
        return r

    sparsity = lil_matrix((6 * len(edges), 6 * len(free)), dtype=int)
    for k, (a, b, _T, _n) in enumerate(edges):
        for c in (a, b):
            if c in idx:
                sparsity[6 * k: 6 * k + 6, 6 * idx[c]: 6 * idx[c] + 6] = 1
    sol = least_squares(fun, x0, jac_sparsity=sparsity, loss="huber", f_scale=huber_m * float(np.median(sw)), x_scale="jac",
                        method="trf", max_nfev=max_nfev)
    T_opt = unpack(sol.x)
    after = edge_residuals(T_opt, meas)
    bad = [e for e in after if e.trans_mm > inconsistent_mm or e.rot_deg > inconsistent_deg]
    return PoseGraphResult(T_opt, reference, before, after, int(sol.nfev), bool(sol.success), bad)


def refine_chain(poses: BoardPoses, graph: CameraGraph, T_cam_ref0: Mapping[str, np.ndarray],
                 **kw: float) -> Optional[PoseGraphResult]:
    """Pose graph over the calibration's camera graph; None when it has no loops to use."""
    if graph.reference is None or len(graph.edges) <= len(graph.tree):
        return None
    meas = edge_measurements(poses, graph)
    return optimise_pose_graph(T_cam_ref0, meas, graph.reference, **kw)  # type: ignore[arg-type]
