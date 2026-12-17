"""Initial poses and the camera connectivity graph (spec 8.4, FR-14, FR-15)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Optional, Sequence, Set, Tuple

import cv2
import numpy as np

from .camera_model import Intrinsics, project
from .charuco import BoardSpec, Detection
from .intrinsic import CalibrationError
from .transforms import T_from_rvec_tvec, average_transforms, inv_T, transform_points

# camera_id -> frame -> T_cam_board
BoardPoses = Dict[str, Dict[int, np.ndarray]]


def solve_board_pose(det: Detection, board: BoardSpec, intr: Intrinsics) -> Tuple[np.ndarray, float]:
    """Board-to-camera pose with IPPE, refined by Levenberg-Marquardt. Returns (T_cam_board, rms px)."""
    obj = det.object_points(board).astype(np.float64)
    img = det.corners.astype(np.float64)
    ok, rvec, tvec = cv2.solvePnP(obj, img, intr.K, intr.dist, flags=cv2.SOLVEPNP_IPPE)
    if not ok:
        raise CalibrationError("PNP_FAILED", f"solvePnP failed on frame {det.frame}")
    rvec, tvec = cv2.solvePnPRefineLM(obj, img, intr.K, intr.dist, rvec, tvec)
    T = T_from_rvec_tvec(rvec, tvec)
    uv = project(transform_points(T, obj), intr.K, intr.dist)
    rms = float(np.sqrt(np.mean(np.sum((uv - img) ** 2, axis=1))))
    return T, rms


def board_poses(
    detections: Mapping[str, Sequence[Detection]],
    intrinsics: Mapping[str, Intrinsics],
    board: BoardSpec,
    min_corners: int = 12,
    max_rms_px: float = 5.0,
) -> BoardPoses:
    out: BoardPoses = defaultdict(dict)
    for cam, dets in detections.items():
        if cam not in intrinsics:
            continue
        for d in dets:
            if len(d) < min_corners:
                continue
            try:
                T, rms = solve_board_pose(d, board, intrinsics[cam])
            except (CalibrationError, cv2.error):
                continue
            if rms <= max_rms_px and T[2, 3] > 0:
                out[cam][d.frame] = T
    return dict(out)


@dataclass
class CameraGraph:
    cameras: List[str]
    edges: Dict[Tuple[str, str], int]  # (a, b) with a < b -> shared frame count
    components: List[List[str]] = field(default_factory=list)
    reference: Optional[str] = None
    tree: List[Tuple[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "cameras": self.cameras,
            "edges": [{"a": a, "b": b, "shared_frames": w} for (a, b), w in sorted(self.edges.items())],
            "components": self.components,
            "reference": self.reference,
            "tree": [list(e) for e in self.tree],
        }


def build_graph(poses: BoardPoses, cameras: Optional[Sequence[str]] = None) -> CameraGraph:
    cams = sorted(cameras if cameras is not None else poses.keys())
    frames_of = {c: set(poses.get(c, {}).keys()) for c in cams}
    edges: Dict[Tuple[str, str], int] = {}
    for i, a in enumerate(cams):
        for b in cams[i + 1 :]:
            n = len(frames_of[a] & frames_of[b])
            if n > 0:
                edges[(a, b)] = n
    g = CameraGraph(cams, edges)
    g.components = _components(cams, edges)
    strength = {c: 0 for c in cams}
    for (a, b), w in edges.items():
        strength[a] += w
        strength[b] += w
    # Reference: the camera with the most shared frames (spec 8.4).
    g.reference = max(cams, key=lambda c: (strength[c], -cams.index(c))) if cams else None
    g.tree = _max_spanning_tree(cams, edges)
    return g


def _components(cams: Sequence[str], edges: Mapping[Tuple[str, str], int]) -> List[List[str]]:
    adj: Dict[str, Set[str]] = {c: set() for c in cams}
    for a, b in edges:
        adj[a].add(b)
        adj[b].add(a)
    seen: Set[str] = set()
    comps: List[List[str]] = []
    for c in cams:
        if c in seen:
            continue
        stack, comp = [c], []
        seen.add(c)
        while stack:
            x = stack.pop()
            comp.append(x)
            for y in adj[x]:
                if y not in seen:
                    seen.add(y)
                    stack.append(y)
        comps.append(sorted(comp))
    comps.sort(key=len, reverse=True)
    return comps


def _max_spanning_tree(cams: Sequence[str], edges: Mapping[Tuple[str, str], int]) -> List[Tuple[str, str]]:
    parent = {c: c for c in cams}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    tree = []
    for (a, b), _w in sorted(edges.items(), key=lambda kv: (-kv[1], kv[0])):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb
            tree.append((a, b))
    return tree


def relative_pose(poses: BoardPoses, a: str, b: str) -> Tuple[np.ndarray, int]:
    """Robust T_a_b from every frame both cameras saw: T_a_b = T_a_board @ inv(T_b_board)."""
    shared = sorted(set(poses[a]) & set(poses[b]))
    Ts = [poses[a][f] @ inv_T(poses[b][f]) for f in shared]
    return average_transforms(Ts), len(shared)


def check_connected(g: CameraGraph, required: Optional[Sequence[str]] = None) -> None:
    """Stop with GRAPH_DISCONNECTED naming the cut-off cameras (spec 8.4, 11)."""
    if len(g.components) <= 1:
        return
    main = g.components[0]
    cut = [c for comp in g.components[1:] for c in comp]
    if required is not None:
        cut = [c for c in cut if c in required]
        if not cut:
            return
    raise CalibrationError(
        "GRAPH_DISCONNECTED",
        f"cameras {', '.join(cut)} share no board views with the main group ({len(main)} cameras)",
        {
            "components": g.components,
            "cut_off": cut,
            "advice": "Add board positions seen at the same time by a cut-off camera and at least one camera of the main group.",
        },
    )


def chain_poses(poses: BoardPoses, g: CameraGraph) -> Dict[str, np.ndarray]:
    """Walk the maximum spanning tree from the reference: returns T_cam_ref per camera."""
    if g.reference is None:
        raise CalibrationError("NO_CAMERAS", "no cameras with board poses")
    adj: Dict[str, List[str]] = defaultdict(list)
    for a, b in g.tree:
        adj[a].append(b)
        adj[b].append(a)
    T_cam_ref: Dict[str, np.ndarray] = {g.reference: np.eye(4)}
    stack = [g.reference]
    while stack:
        a = stack.pop()
        for b in adj[a]:
            if b in T_cam_ref:
                continue
            T_b_a, _ = relative_pose(poses, b, a)
            T_cam_ref[b] = T_b_a @ T_cam_ref[a]
            stack.append(b)
    return T_cam_ref


def initial_board_poses(poses: BoardPoses, T_cam_ref: Mapping[str, np.ndarray]) -> Dict[int, np.ndarray]:
    """T_ref_board per frame, averaged over every camera that saw it."""
    per_frame: Dict[int, List[np.ndarray]] = defaultdict(list)
    for cam, fr in poses.items():
        if cam not in T_cam_ref:
            continue
        T_ref_cam = inv_T(T_cam_ref[cam])
        for f, T_cam_board in fr.items():
            per_frame[f].append(T_ref_cam @ T_cam_board)
    return {f: (Ts[0] if len(Ts) == 1 else average_transforms(Ts)) for f, Ts in per_frame.items()}


def suggest_link_positions(
    T_cam_world: Mapping[str, np.ndarray],
    intrinsics: Mapping[str, Intrinsics],
    group_a: Sequence[str],
    group_b: Sequence[str],
    volume_m: Tuple[float, float, float],
    n_grid: int = 9,
    max_view_angle_deg: float = 60.0,
) -> List[dict]:
    """Points in the capture volume where a board would be seen by both groups.

    Needs earlier poses (for example the active baseline) for both groups;
    used to tell the operator where to carry the board (spec 8.4).
    """
    xs = np.linspace(-volume_m[0] / 2, volume_m[0] / 2, n_grid)
    ys = np.linspace(-volume_m[1] / 2, volume_m[1] / 2, n_grid)
    zs = np.linspace(0.3, volume_m[2] - 0.3, max(3, n_grid // 2))
    P = np.array(np.meshgrid(xs, ys, zs, indexing="ij")).reshape(3, -1).T

    def sees(cam: str) -> np.ndarray:
        T = T_cam_world[cam]
        K = intrinsics[cam].K
        w, h = intrinsics[cam].image_size
        Xc = transform_points(T, P)
        ok = Xc[:, 2] > 0.2
        uv = np.zeros((len(P), 2))
        uv[ok] = (Xc[ok, :2] / Xc[ok, 2:3]) @ K[:2, :2].T + K[:2, 2]
        inside = ok & (uv[:, 0] > 0.1 * w) & (uv[:, 0] < 0.9 * w) & (uv[:, 1] > 0.1 * h) & (uv[:, 1] < 0.9 * h)
        return inside

    va = {c: sees(c) for c in group_a if c in T_cam_world}
    vb = {c: sees(c) for c in group_b if c in T_cam_world}
    out = []
    for i, p in enumerate(P):
        sa = [c for c, v in va.items() if v[i]]
        sb = [c for c, v in vb.items() if v[i]]
        if sa and sb:
            out.append({"point_m": p.round(3).tolist(), "cameras_a": sa, "cameras_b": sb, "score": len(sa) + len(sb)})
    out.sort(key=lambda d: -d["score"])
    return out[:10]
