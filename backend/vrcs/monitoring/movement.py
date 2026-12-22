"""Movement check against the approved baseline (spec 9.1, FR-21..FR-23).

Network status never counts as evidence of movement: every geometric claim
comes from images of the verification target.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence, Union

import numpy as np

import cv2

from ..calibration.camera_model import Intrinsics, project
from ..calibration.charuco import BoardSpec, Detection
from ..calibration.graph import solve_board_pose
from ..calibration.intrinsic import CalibrationError
from ..calibration.transforms import (
    T_from_rvec_tvec,
    average_transforms,
    camera_center,
    inv_T,
    pose_delta,
    rvec_tvec,
    transform_points,
)
from .target_misplacement import rigid_consensus, transform_magnitude
from .thresholds import (
    Action,
    RigAction,
    Status,
    Thresholds,
    camera_action,
    classify_pose,
    optics_changed,
    rig_action,
)


@dataclass
class BaselineCamera:
    camera_id: str
    T_cam_world: np.ndarray
    intrinsics: Intrinsics
    rms_px: Optional[float] = None  # reprojection error recorded with the baseline
    lens: Optional[Dict[str, Optional[float]]] = None  # focus_normalised, zoom_mm at baseline time


@dataclass
class CameraMovement:
    camera_id: str
    status: Status
    action: Action
    d_trans_mm: Optional[float] = None
    d_rot_deg: Optional[float] = None
    reproj_px: Optional[float] = None
    d_reproj_px: Optional[float] = None
    reasons: List[str] = field(default_factory=list)
    n_frames: int = 0
    n_targets: int = 0
    consensus_inlier: Optional[bool] = None
    T_cam_world_current: Optional[np.ndarray] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "camera_id": self.camera_id,
            "status": self.status.value,
            "action": self.action.value,
            "d_trans_mm": self.d_trans_mm,
            "d_rot_deg": self.d_rot_deg,
            "reproj_px": self.reproj_px,
            "d_reproj_px": self.d_reproj_px,
            "reasons": self.reasons,
            "n_frames": self.n_frames,
            "n_targets": self.n_targets,
            "consensus_inlier": self.consensus_inlier,
            "center_now_m": None if self.T_cam_world_current is None else camera_center(self.T_cam_world_current).tolist(),
        }


@dataclass
class TargetObservation:
    """One verification target (a board on its floor-marked spot) and what each camera saw of it."""

    target_id: str
    board: BoardSpec
    detections: Mapping[str, Sequence[Detection]]
    expected_T_world_target: Optional[np.ndarray] = None


@dataclass
class TargetResult:
    target_id: str
    seen_by: List[str]
    inliers: List[str]
    misplaced: Optional[bool]
    shift_mm: float
    shift_deg: float
    T_world_target: Optional[np.ndarray]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "target_id": self.target_id,
            "seen_by": self.seen_by,
            "inliers": self.inliers,
            "misplaced": self.misplaced,
            "shift_mm": self.shift_mm,
            "shift_deg": self.shift_deg,
            "T_world_target": None if self.T_world_target is None else self.T_world_target.tolist(),
        }


@dataclass
class VerificationResult:
    cameras: Dict[str, CameraMovement]
    targets: Dict[str, TargetResult]
    rig_action: RigAction
    rig_message: str

    @property
    def target_misplaced(self) -> Optional[bool]:
        flags = [t.misplaced for t in self.targets.values() if t.misplaced is not None]
        return any(flags) if flags else None

    @property
    def inliers(self) -> List[str]:
        return sorted({c for t in self.targets.values() for c in t.inliers})

    def counts(self) -> Dict[str, int]:
        out = {s.value: 0 for s in Status}
        for m in self.cameras.values():
            out[m.status.value] += 1
        return out

    def summary(self) -> Dict[str, Any]:
        return {
            "counts": self.counts(),
            "target_misplaced": self.target_misplaced,
            "targets": {k: t.to_dict() for k, t in self.targets.items()},
            "rig_action": self.rig_action.value,
            "rig_message": self.rig_message,
        }


def median_detection(dets: Sequence[Detection]) -> Optional[Detection]:
    """Per-corner median over the 5-10 still frames of a verification take (cuts noise)."""
    if not dets:
        return None
    by_id: Dict[int, List[np.ndarray]] = {}
    for d in dets:
        for i, uv in zip(d.ids, d.corners):
            by_id.setdefault(int(i), []).append(uv)
    need = max(1, len(dets) // 2)
    ids = sorted(i for i, v in by_id.items() if len(v) >= need)
    if not ids:
        return None
    corners = np.array([np.median(np.array(by_id[i]), axis=0) for i in ids])
    return Detection(dets[0].frame, np.array(ids), corners)


def target_pose_in_camera(
    dets: Sequence[Detection], board: BoardSpec, intr: Intrinsics, min_corners: int = 12
) -> Optional[tuple]:
    """(T_cam_target, rms px, frames used) using the baseline intrinsics, or None if not seen."""
    usable = [d for d in dets if len(d) >= min_corners]
    md = median_detection(usable)
    if md is None or len(md) < min_corners:
        return None
    try:
        T, rms = solve_board_pose(md, board, intr)
    except (CalibrationError, cv2.error):  # a failed PnP means "not seen"
        return None
    return T, rms, len(usable), md


def _joint_pose(X_world: np.ndarray, uv: np.ndarray, intr: Intrinsics, T0: np.ndarray) -> tuple:
    """T_cam_world from world points and pixels, LM-refined from an initial pose. Returns (T, rms px)."""
    rvec, tvec = rvec_tvec(T0)
    rvec, tvec = cv2.solvePnPRefineLM(
        X_world.astype(np.float64), uv.astype(np.float64), intr.K, intr.dist, rvec.reshape(3, 1), tvec.reshape(3, 1)
    )
    T = T_from_rvec_tvec(rvec, tvec)
    r = project(transform_points(T, X_world), intr.K, intr.dist) - uv
    return T, float(np.sqrt(np.mean(np.sum(r**2, axis=1))))


def verify(
    baseline: Mapping[str, BaselineCamera],
    targets: Sequence[TargetObservation],
    thresholds: Union[Mapping[str, Thresholds], Thresholds],
    lens_now: Optional[Mapping[str, Mapping[str, Optional[float]]]] = None,
    offline: Sequence[str] = (),
    hardware_changed: Sequence[str] = (),
    optics_tolerance: Optional[Mapping[str, float]] = None,
    reproj_jump_factor: float = 2.0,
    min_corners: int = 12,
    misplaced_min_fraction: float = 0.5,
    max_observation_px: Optional[float] = None,
) -> VerificationResult:
    """Compare every camera's current pose with the baseline and classify it (spec 9.1).

    Each target's ``expected_T_world_target`` is where it should be (fixed by
    the first check made against this baseline). Without it the target's pose
    comes from the consensus alone and misplacement is not judged.

    ``max_observation_px``: a camera whose target corners fit its solved pose
    worse than this is Not verified, never Moved: the observation (blur,
    glare, a mis-detected board) is not trusted to measure anything.
    """
    def th_for(c: str) -> Thresholds:
        return thresholds if isinstance(thresholds, Thresholds) else thresholds.get(c, Thresholds())

    optics_tolerance = optics_tolerance or {"focus_normalised": 0.005, "zoom_mm": 0.5}
    offline_set = set(offline)
    online = [c for c in baseline if c not in offline_set]
    tol_mm = max((th_for(c).moved_mm for c in baseline), default=3.0)
    tol_deg = max((th_for(c).moved_deg for c in baseline), default=0.2)

    target_results: Dict[str, TargetResult] = {}
    # camera -> list of (T_cam_world_now, rms, frames, inlier?) from each target it saw
    per_cam: Dict[str, List[tuple]] = {}

    for tgt in targets:
        # 1-2. Target pose in each camera, using the baseline intrinsics.
        seen: Dict[str, tuple] = {}
        for cam in online:
            r = target_pose_in_camera(tgt.detections.get(cam, []), tgt.board, baseline[cam].intrinsics, min_corners)
            if r is not None:
                seen[cam] = r
        if not seen:
            target_results[tgt.target_id] = TargetResult(tgt.target_id, [], [], None, 0.0, 0.0, None)
            continue

        # 3. Put the target into the world using the cameras that agree with the baseline.
        expected = tgt.expected_T_world_target
        judge = expected is not None
        if expected is None:
            expected = average_transforms([inv_T(baseline[c].T_cam_world) @ seen[c][0] for c in seen])
        T_base = {c: baseline[c].T_cam_world for c in seen}
        T_apparent = {c: seen[c][0] @ inv_T(expected) for c in seen}
        # The "target still in place" hypothesis only makes sense when we know where it was placed.
        cons = rigid_consensus(T_base, T_apparent, tol_mm, tol_deg, include_identity=judge)
        shift_mm, shift_deg = transform_magnitude(cons.D, T_base, cons.inliers)
        T_world_target = _target_from_D(cons.D, expected)
        misplaced: Optional[bool] = None
        if judge:
            # Below the loosest Stable limit any shift is measurement noise.
            st_mm = max((th_for(c).stable_mm for c in cons.inliers), default=1.0)
            st_deg = max((th_for(c).stable_deg for c in cons.inliers), default=0.05)
            enough = len(cons.inliers) >= max(2, int(np.ceil(misplaced_min_fraction * len(seen))))
            misplaced = bool(enough and (shift_mm >= st_mm or shift_deg >= st_deg))
        target_results[tgt.target_id] = TargetResult(
            tgt.target_id, sorted(seen), cons.inliers, misplaced, float(shift_mm), float(shift_deg), T_world_target
        )
        for cam, (T_cam_target, rms, n, md) in seen.items():
            Xw = transform_points(T_world_target, md.object_points(tgt.board))
            per_cam.setdefault(cam, []).append((Xw, md.corners, n, cam in cons.inliers, T_cam_target @ inv_T(T_world_target)))

    # 4-6. Current world pose, compare, classify, recommend.
    results: Dict[str, CameraMovement] = {}
    for cam, base in baseline.items():
        if cam in offline_set:
            results[cam] = CameraMovement(cam, Status.NOT_VERIFIED, Action.NETWORK_CHECK, reasons=["camera offline"])
            continue
        if cam not in per_cam:
            results[cam] = CameraMovement(cam, Status.NOT_VERIFIED, Action.RECHECK, reasons=["target not seen"])
            continue
        est = per_cam[cam]
        # Solve the camera pose once from every target corner it sees, in world
        # coordinates. Several boards make the problem non-planar and far better
        # conditioned than averaging one pose per board.
        T_now, rms = _joint_pose(
            np.concatenate([e[0] for e in est]),
            np.concatenate([e[1] for e in est]),
            base.intrinsics,
            average_transforms([e[4] for e in est]) if len(est) > 1 else est[0][4],
        )
        n = int(sum(e[2] for e in est))
        n_targets = len(est)
        d_mm, d_deg = pose_delta(base.T_cam_world, T_now)
        if max_observation_px is not None and rms > max_observation_px:
            results[cam] = CameraMovement(
                cam, Status.NOT_VERIFIED, Action.RECHECK, d_trans_mm=d_mm, d_rot_deg=d_deg, reproj_px=rms,
                reasons=[f"target observation unreliable: {rms:.2f} px reprojection error (limit {max_observation_px:g} px)"],
                n_frames=n, n_targets=n_targets,
            )
            continue
        status = classify_pose(d_mm, d_deg, th_for(cam))
        reasons: List[str] = []
        lens_reasons = optics_changed((lens_now or {}).get(cam), base.lens, optics_tolerance)
        rms_jump = bool(base.rms_px and rms > reproj_jump_factor * base.rms_px)
        reasons += lens_reasons
        if rms_jump and status == Status.STABLE:
            reasons.append(f"reprojection error {rms:.2f} px is more than {reproj_jump_factor:g}x baseline {base.rms_px:.2f} px")
        if (lens_reasons or (rms_jump and status == Status.STABLE)) and status != Status.MOVED:
            status = Status.OPTICS_CHANGED
        if status in (Status.MOVED, Status.WATCH):
            reasons.insert(0, f"{d_mm:.1f} mm, {d_deg:.2f} deg vs baseline")
        if n_targets < 2:
            reasons.append(
                "only one target in view: a single planar board gives a poorly conditioned pose "
                "(several mm of noise); place a second target in this camera's view"
            )
        results[cam] = CameraMovement(
            camera_id=cam,
            status=status,
            action=camera_action(status, hardware_changed=cam in hardware_changed, rms_drift=rms_jump),
            d_trans_mm=d_mm,
            d_rot_deg=d_deg,
            reproj_px=rms,
            d_reproj_px=None if base.rms_px is None else rms - base.rms_px,
            reasons=reasons,
            n_frames=n,
            n_targets=n_targets,
            consensus_inlier=all(e[3] for e in est),
            T_cam_world_current=T_now,
        )

    any_misplaced = any(t.misplaced for t in target_results.values())
    ra, msg = rig_action(
        {c: m.status for c, m in results.items()},
        any_misplaced,
        offline=[c for c in offline_set if c in baseline],
    )
    if any_misplaced:
        bad = [t.target_id for t in target_results.values() if t.misplaced]
        msg = f"Target(s) {', '.join(bad)}: " + msg
    return VerificationResult(cameras=results, targets=target_results, rig_action=ra, rig_message=msg)


def _target_from_D(D: np.ndarray, expected: np.ndarray) -> np.ndarray:
    """T_apparent_i = T_cam_target_i @ inv(expected) = T_base_i @ D for stable cameras,
    and T_cam_target_i = T_base_i @ T_world_target, so T_world_target = D @ expected."""
    return D @ expected


def alert_text(m: CameraMovement, baseline_version: str) -> Optional[Dict[str, Any]]:
    """WebSocket alert payload for a camera that needs attention (spec 11)."""
    if m.status == Status.MOVED:
        sev = "high"
        text = f"Moved: {m.d_trans_mm:.1f} mm, {m.d_rot_deg:.2f}° vs baseline v{baseline_version}"
    elif m.status == Status.OPTICS_CHANGED:
        sev = "high"
        text = f"Optics changed: {'; '.join(m.reasons)}"
    elif m.status == Status.WATCH:
        sev = "medium"
        text = f"Watch: {m.d_trans_mm:.1f} mm, {m.d_rot_deg:.2f}° vs baseline v{baseline_version}. Check again before the next capture"
    elif m.status == Status.NOT_VERIFIED:
        sev = "medium"
        text = f"Not verified: {', '.join(m.reasons)}"
    else:
        return None
    return {"type": "alert", "severity": sev, "camera_id": m.camera_id, "text": text}
