"""Rig extrinsic calibration pipeline (spec 8.4-8.6, FR-14..FR-17, FR-24).

Plain Python: no web or database imports (NFR-12). Callable from the API
worker, the CLI or a notebook.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Mapping, Optional, Sequence

import numpy as np

from .bundle_adjustment import BAResult, bundle_adjust
from .camera_model import Intrinsics
from .charuco import BoardSpec, Detection
from .graph import (
    CameraGraph,
    board_poses,
    build_graph,
    chain_poses,
    check_connected,
    initial_board_poses,
)
from .intrinsic import CalibrationError
from .transforms import average_transforms, camera_center, inv_T
from .validation import board_world_pose
from .world_frame import T_world_ref_from_board, to_world

Progress = Callable[[dict], None]


@dataclass
class CameraExtrinsics:
    camera_id: str
    T_cam_world: np.ndarray
    intrinsics: Intrinsics
    mean_px: float
    p95_px: float
    rms_px: float
    n_obs: int
    fixed: bool = False

    @property
    def R(self) -> np.ndarray:
        return self.T_cam_world[:3, :3]

    @property
    def t(self) -> np.ndarray:
        return self.T_cam_world[:3, 3]

    @property
    def center_m(self) -> np.ndarray:
        return camera_center(self.T_cam_world)

    @property
    def viewing_direction(self) -> np.ndarray:
        return self.R.T @ np.array([0.0, 0.0, 1.0])


@dataclass
class ExtrinsicResult:
    cameras: Dict[str, CameraExtrinsics]
    graph: CameraGraph
    ba: BAResult
    T_world_board: Dict[int, np.ndarray]  # board positions, for the 3D view (FR-27)
    world_defined_by: str  # "world_ref" | "fixed_cameras" | "reference_camera"
    world_ref_rms_px: Optional[float] = None
    consistency: Dict[str, object] = field(default_factory=dict)
    pose_graph: Optional[Dict[str, object]] = None  # vrcs.spatial.pose_graph summary, when it ran
    world_ref_T_world_board: Optional[np.ndarray] = None  # the reference board's known world pose
    world_ref_T_cam_board: Dict[str, np.ndarray] = field(default_factory=dict)  # per camera that saw it

    @property
    def mean_px(self) -> float:
        return self.ba.mean_px

    @property
    def p95_px(self) -> float:
        return self.ba.p95_px


def _emit(progress: Optional[Progress], stage: str, frac: float, **kw: object) -> None:
    if progress:
        progress({"stage": stage, "progress": frac, **kw})


def calibrate_extrinsics(
    detections: Mapping[str, Sequence[Detection]],
    intrinsics: Mapping[str, Intrinsics],
    board: BoardSpec,
    world_ref_detections: Optional[Mapping[str, Sequence[Detection]]] = None,
    world_ref_board: Optional[BoardSpec] = None,
    world_z_offset_m: float = 0.0,
    fixed_T_cam_world: Optional[Mapping[str, np.ndarray]] = None,
    refine_intrinsics: bool = False,
    min_corners: int = 12,
    huber_px: float = 1.5,
    max_nfev: int = 200,
    progress: Optional[Progress] = None,
    pose_graph: bool = False,
    world_ref_T_world_board: Optional[np.ndarray] = None,
) -> ExtrinsicResult:
    """Full rig calibration, or selective recalibration when ``fixed_T_cam_world`` is given.

    Full: poses are chained from the best-connected camera, refined by bundle
    adjustment, then moved into the lab frame using the world_ref session.

    Selective (spec 9.4): the given (Stable) cameras keep their world poses;
    only the other cameras and the board poses are solved, so the world
    frame cannot drift. Each recalibrated camera must share board views
    with at least two fixed cameras.

    ``pose_graph``: refine the chained poses over every camera-pair link
    (not only the spanning tree) before bundle adjustment.

    ``world_ref_T_world_board``: the measured world pose of the world_ref
    board (``world_frame.T_world_board_from_pose``). When omitted the board
    is taken to lie face up at the origin.

    A checkerboard that looks the same turned 180 degrees is refused: two
    cameras could number its corners in opposite orders.
    """
    for b in (board, world_ref_board):
        if b is not None and b.orientation_ambiguous:
            c, r = b.inner_corners
            raise CalibrationError(
                "AMBIGUOUS_BOARD",
                f"checkerboard {b.board_id} ({c} x {r} inner corners) looks the same turned 180 degrees",
                {"board_id": b.board_id, "advice": "Use a board whose inner corner counts are one odd, one even (e.g. 9 x 6)."},
            )
    cams = sorted(c for c in detections if c in intrinsics)
    if not cams:
        raise CalibrationError("NO_CAMERAS", "no camera has both detections and intrinsics")
    _emit(progress, "initial_poses", 0.05)
    poses = board_poses({c: detections[c] for c in cams}, intrinsics, board, min_corners)
    # A session camera with no usable views is an isolated node, so it is
    # reported as cut off instead of silently left out of the profile.
    graph = build_graph(poses, cams)
    check_connected(graph)
    _emit(progress, "camera_graph", 0.15, reference=graph.reference)

    T_cam_ref = chain_poses(poses, graph)
    pg_summary: Optional[Dict[str, object]] = None
    if pose_graph:
        from ..spatial.pose_graph import refine_chain

        pg = refine_chain(poses, graph, T_cam_ref)
        if pg is not None:
            T_cam_ref = pg.T_cam_ref
            pg_summary = pg.summary()
            _emit(progress, "pose_graph", 0.2, evaluations=pg.nfev)
    selective = bool(fixed_T_cam_world)
    fixed: List[str] = []
    if selective:
        assert fixed_T_cam_world is not None
        fixed = [c for c in cams if c in fixed_T_cam_world]
        if len(fixed) < 2:
            raise CalibrationError(
                "INSUFFICIENT_OVERLAP",
                "selective recalibration needs at least two fixed (Stable) cameras in the session",
                {"fixed_in_session": fixed},
            )
        moved = [c for c in cams if c not in fixed]
        short = []
        for m in moved:
            linked = {f: [c for c in fixed if f in poses.get(c, {})] for f in poses.get(m, {})}
            if not any(len(v) >= 2 for v in linked.values()):
                short.append(m)
        if short:
            raise CalibrationError(
                "INSUFFICIENT_OVERLAP",
                f"cameras {', '.join(short)} never saw the board together with two Stable cameras",
                {"cameras": short, "advice": "Hold the board where each moved camera and two Stable cameras see it at once."},
            )
        # Express the chained frame in world coordinates using the fixed cameras.
        T_world_ref = average_transforms([inv_T(fixed_T_cam_world[c]) @ T_cam_ref[c] for c in fixed])
        T_cam_ref = to_world(T_cam_ref, T_world_ref)
        for c in fixed:
            T_cam_ref[c] = np.asarray(fixed_T_cam_world[c], dtype=float)
    else:
        assert graph.reference is not None
        fixed = [graph.reference]

    T_ref_board0 = initial_board_poses(poses, T_cam_ref)
    _emit(progress, "bundle_adjustment", 0.25, unknowns=6 * (len(cams) - len(fixed)) + 6 * len(T_ref_board0))

    def ba_progress(msg: dict) -> None:
        _emit(progress, "bundle_adjustment", 0.5, **{k: v for k, v in msg.items() if k != "stage"})

    ba = bundle_adjust(
        {c: detections[c] for c in cams},
        intrinsics,
        board,
        T_cam_ref,
        T_ref_board0,
        fixed_cameras=fixed,
        refine_intrinsics=refine_intrinsics,
        huber_px=huber_px,
        max_nfev=max_nfev,
        progress=ba_progress,
    )
    _emit(progress, "world_frame", 0.85)

    world_rms: Optional[float] = None
    wr_T_cam_board: Dict[str, np.ndarray] = {}
    if selective:
        T_cam_world = dict(ba.T_cam_ref)
        T_world_ref = np.eye(4)
        defined_by = "fixed_cameras"
    elif world_ref_detections:
        wr_board = world_ref_board or board
        T_wr_list = []
        rms_list = []
        frames: Dict[int, Dict[str, Detection]] = {}
        for c, dets in world_ref_detections.items():
            for d in dets:
                frames.setdefault(d.frame, {})[c] = d
        for f, by_cam in frames.items():
            usable = {c: d for c, d in by_cam.items() if c in ba.T_cam_ref and len(d) >= min_corners}
            if not usable:
                continue
            T_ref_wrboard, rms, _ = board_world_pose(usable, ba.intrinsics, ba.T_cam_ref, wr_board)
            T_wr_list.append(T_ref_wrboard)
            rms_list.append(rms)
        if not T_wr_list:
            raise CalibrationError("WORLD_REF_NOT_SEEN", "no calibrated camera saw the world_ref board")
        T_ref_wrboard = average_transforms(T_wr_list)
        world_rms = float(np.mean(rms_list))
        T_world_ref = T_world_ref_from_board(T_ref_wrboard, wr_board, world_z_offset_m, world_ref_T_world_board)
        T_cam_world = to_world(ba.T_cam_ref, T_world_ref)
        world_ref_T_world_board = T_world_ref @ T_ref_wrboard
        wr_seen_by = sorted({c for by_cam in frames.values() for c in by_cam if c in ba.T_cam_ref})
        wr_T_cam_board = {c: ba.T_cam_ref[c] @ T_ref_wrboard for c in wr_seen_by}
        defined_by = "world_ref"
    else:
        T_world_ref = np.eye(4)
        T_cam_world = dict(ba.T_cam_ref)
        defined_by = "reference_camera"

    cameras: Dict[str, CameraExtrinsics] = {}
    for c in cams:
        s = ba.camera_stats[c]
        cameras[c] = CameraExtrinsics(
            camera_id=c,
            T_cam_world=T_cam_world[c],
            intrinsics=ba.intrinsics[c],
            mean_px=s.mean_px,
            p95_px=s.p95_px,
            rms_px=s.rms_px,
            n_obs=s.n_obs,
            fixed=c in fixed,
        )
    T_world_board = {f: T_world_ref @ T for f, T in ba.T_ref_board.items()}

    consistency: Dict[str, object] = {}
    if selective:
        fixed_err = [ba.camera_stats[c].mean_px for c in fixed]
        consistency = {
            "fixed_cameras": fixed,
            "fixed_mean_px": float(np.mean(fixed_err)),
            "fixed_max_mean_px": float(np.max(fixed_err)),
        }
    _emit(progress, "done", 1.0, mean_px=ba.mean_px)
    return ExtrinsicResult(
        cameras=cameras,
        graph=graph,
        ba=ba,
        T_world_board=T_world_board,
        world_defined_by=defined_by,
        world_ref_rms_px=world_rms,
        consistency=consistency,
        pose_graph=pg_summary,
        world_ref_T_world_board=world_ref_T_world_board if defined_by == "world_ref" else None,
        world_ref_T_cam_board=wr_T_cam_board,
    )


def check_selective_consistency(
    result: ExtrinsicResult,
    baseline_rms_px: Mapping[str, float],
    factor: float = 1.5,
) -> Dict[str, object]:
    """Did the Stable cameras' residuals go up after selective recalibration? (spec 9.4)

    If any fixed camera's error grew by more than ``factor`` over its
    baseline value, the stable cameras do not agree with each other any
    more and the whole rig needs recalibrating.
    """
    worse = []
    for c, ext in result.cameras.items():
        if not ext.fixed or c not in baseline_rms_px or not baseline_rms_px[c]:
            continue
        if ext.rms_px > factor * baseline_rms_px[c]:
            worse.append({"camera_id": c, "baseline_px": baseline_rms_px[c], "now_px": ext.rms_px})
    return {"consistent": not worse, "worse_cameras": worse, "recommend_full_recalibration": bool(worse)}
