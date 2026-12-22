"""Camera poses in the common world frame, all camera-pair transforms, rig checks.

Plain NumPy: no web or database imports, so it runs the same from the API,
the CLI or a notebook. See ``vrcs.spatial`` for the conventions.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from ..calibration.transforms import camera_center, inv_T, pose_delta, rotation_angle_deg

Z_UP = np.array([0.0, 0.0, 1.0])


def quaternion_wxyz(R: np.ndarray) -> List[float]:
    """Unit quaternion (w, x, y, z) of a rotation matrix, with w >= 0."""
    R = np.asarray(R, dtype=float)
    tr = np.trace(R)
    if tr > 0:
        s = 2.0 * np.sqrt(tr + 1.0)
        q = [0.25 * s, (R[2, 1] - R[1, 2]) / s, (R[0, 2] - R[2, 0]) / s, (R[1, 0] - R[0, 1]) / s]
    elif R[0, 0] > R[1, 1] and R[0, 0] > R[2, 2]:
        s = 2.0 * np.sqrt(1.0 + R[0, 0] - R[1, 1] - R[2, 2])
        q = [(R[2, 1] - R[1, 2]) / s, 0.25 * s, (R[0, 1] + R[1, 0]) / s, (R[0, 2] + R[2, 0]) / s]
    elif R[1, 1] > R[2, 2]:
        s = 2.0 * np.sqrt(1.0 + R[1, 1] - R[0, 0] - R[2, 2])
        q = [(R[0, 2] - R[2, 0]) / s, (R[0, 1] + R[1, 0]) / s, 0.25 * s, (R[1, 2] + R[2, 1]) / s]
    else:
        s = 2.0 * np.sqrt(1.0 + R[2, 2] - R[0, 0] - R[1, 1])
        q = [(R[1, 0] - R[0, 1]) / s, (R[0, 2] + R[2, 0]) / s, (R[1, 2] + R[2, 1]) / s, 0.25 * s]
    qa = np.asarray(q)
    qa /= np.linalg.norm(qa)
    return (qa if qa[0] >= 0 else -qa).tolist()


def viewing_direction(T_cam_world: np.ndarray) -> np.ndarray:
    """The optical axis (camera +z) in world coordinates."""
    return np.asarray(T_cam_world)[:3, :3].T @ np.array([0.0, 0.0, 1.0])


def heading_pitch_roll(T_cam_world: np.ndarray) -> Dict[str, float]:
    """Camera aim in the Z-up world, in degrees.

    heading: direction of the optical axis in the floor plane, from +X towards +Y.
    pitch:   elevation of the optical axis, positive looking up.
    roll:    rotation of the image about the optical axis, positive when the
             image's right side is lower (clockwise as seen from behind the camera).
    """
    R = np.asarray(T_cam_world)[:3, :3]
    d = R.T @ np.array([0.0, 0.0, 1.0])
    x_w = R.T @ np.array([1.0, 0.0, 0.0])
    heading = float(np.degrees(np.arctan2(d[1], d[0])))
    pitch = float(np.degrees(np.arcsin(np.clip(d[2], -1.0, 1.0))))
    r0 = np.cross(d, Z_UP)
    if np.linalg.norm(r0) < 1e-9:  # looking straight up or down: roll is not defined
        return {"heading_deg": heading, "pitch_deg": pitch, "roll_deg": 0.0}
    r0 /= np.linalg.norm(r0)
    up0 = np.cross(r0, d)
    roll = float(np.degrees(np.arctan2(-np.dot(x_w, up0), np.dot(x_w, r0))))
    return {"heading_deg": heading, "pitch_deg": pitch, "roll_deg": roll}


def camera_pose(camera_id: str, T_cam_world: np.ndarray) -> Dict[str, Any]:
    """Everything the UI and exports need about one camera's place in the world."""
    T = np.asarray(T_cam_world, dtype=float)
    C = camera_center(T)
    T_world_cam = inv_T(T)
    return {
        "camera_id": camera_id,
        "position_mm": (C * 1000.0).tolist(),
        "quaternion_wxyz": quaternion_wxyz(T_world_cam[:3, :3]),
        **heading_pitch_roll(T),
        "viewing_direction": viewing_direction(T).tolist(),
        "up_direction": (T[:3, :3].T @ np.array([0.0, -1.0, 0.0])).tolist(),
        "T_cam_world": T.tolist(),
        "T_world_cam": T_world_cam.tolist(),
    }


def relative_transform(T_a_world: np.ndarray, T_b_world: np.ndarray) -> np.ndarray:
    """T_a_b: maps points from camera b's frame into camera a's frame."""
    return np.asarray(T_a_world, float) @ inv_T(np.asarray(T_b_world, float))


def pair_confidence(shared_frames: int, rms_px: Optional[float]) -> Dict[str, Any]:
    """How far a pair transform can be trusted.

    ``direct``: the two cameras saw the board in the same frames, so the
    transform is measured; ``indirect``: it only follows through other
    cameras (still valid after bundle adjustment, but errors add up along
    the chain). ``level`` is high (>= 10 shared frames, RMS <= 1 px),
    medium (>= 3 shared frames) or low.
    """
    rms_ok = rms_px is None or rms_px <= 1.0
    level = "high" if shared_frames >= 10 and rms_ok else "medium" if shared_frames >= 3 and rms_ok else "low"
    return {"link": "direct" if shared_frames > 0 else "indirect", "shared_frames": int(shared_frames),
            "rms_px": rms_px, "level": level}


def pair_entry(a: str, b: str, T_a: np.ndarray, T_b: np.ndarray, shared_frames: int = 0,
               rms_px: Optional[float] = None) -> Dict[str, Any]:
    T_ab = relative_transform(T_a, T_b)
    T_ba = inv_T(T_ab)
    Ca, Cb = camera_center(T_a), camera_center(T_b)
    da, db = viewing_direction(T_a), viewing_direction(T_b)
    return {
        "a": a,
        "b": b,
        "T_a_b": T_ab.tolist(),
        # T_cam_a_to_cam_b = T_world_to_cam_b @ T_cam_a_to_world: maps camera a points into camera b
        "T_b_a": T_ba.tolist(),
        "R_b_a": T_ba[:3, :3].tolist(),
        "t_b_a_mm": (T_ba[:3, 3] * 1000.0).tolist(),
        "baseline_mm": float(np.linalg.norm(Ca - Cb) * 1000.0),
        "rotation_deg": rotation_angle_deg(np.eye(3), T_ab[:3, :3]),
        "axis_angle_deg": float(np.degrees(np.arccos(np.clip(np.dot(da, db), -1.0, 1.0)))),
        "confidence": pair_confidence(shared_frames, rms_px),
    }


def all_pairs(T_cam_world: Mapping[str, np.ndarray], shared_frames: Optional[Mapping[Tuple[str, str], int]] = None,
              rms_px: Optional[Mapping[str, Optional[float]]] = None) -> List[Dict[str, Any]]:
    """Every unordered pair (a < b): 120 for 16 cameras. T_b_a is inv(T_a_b).

    ``shared_frames``: calibration graph edges (a, b) -> frames both saw;
    ``rms_px``: per-camera reprojection error. Both feed the pair confidence.
    """
    cams = sorted(c for c, T in T_cam_world.items() if T is not None)
    sf = shared_frames or {}
    rms = rms_px or {}

    def pair_rms(a: str, b: str) -> Optional[float]:
        vals = [v for v in (rms.get(a), rms.get(b)) if v is not None]
        return float(max(vals)) if vals else None

    return [pair_entry(a, b, T_cam_world[a], T_cam_world[b], int(sf.get((a, b), sf.get((b, a), 0))), pair_rms(a, b))
            for i, a in enumerate(cams) for b in cams[i + 1:]]


def compare_rigs(
    baseline: Mapping[str, np.ndarray],
    current: Mapping[str, np.ndarray],
    focus: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    """Per-camera and per-pair change from ``baseline`` to ``current`` (both T_cam_world).

    Pairs are listed when either camera is in ``focus`` (default: every
    camera whose pose changed by more than 1 um / 1e-6 deg).
    """
    cams = sorted(c for c in baseline if c in current and baseline[c] is not None and current[c] is not None)
    per_cam: Dict[str, Dict[str, Any]] = {}
    changed = set()
    for c in cams:
        d_mm, d_deg = pose_delta(baseline[c], current[c])
        dC = (camera_center(current[c]) - camera_center(baseline[c])) * 1000.0
        per_cam[c] = {"d_trans_mm": d_mm, "d_rot_deg": d_deg, "d_position_mm": dC.tolist()}
        if d_mm > 1e-3 or d_deg > 1e-6:
            changed.add(c)
    focus_set = set(focus) if focus is not None else changed
    pairs = []
    for i, a in enumerate(cams):
        for b in cams[i + 1:]:
            if a not in focus_set and b not in focus_set:
                continue
            T0 = relative_transform(baseline[a], baseline[b])
            T1 = relative_transform(current[a], current[b])
            pairs.append({
                "a": a, "b": b,
                "d_trans_mm": float(np.linalg.norm(T1[:3, 3] - T0[:3, 3]) * 1000.0),
                "d_rot_deg": rotation_angle_deg(T0[:3, :3], T1[:3, :3]),
                "d_baseline_mm": float((np.linalg.norm(T1[:3, 3]) - np.linalg.norm(T0[:3, 3])) * 1000.0),
            })
    return {"cameras": per_cam, "changed": sorted(changed), "pairs": pairs}


def validate_rig(
    T_cam_world: Mapping[str, np.ndarray],
    volume_mm: Sequence[float] = (4000.0, 4000.0, 2500.0),
    min_separation_mm: float = 50.0,
    max_distance_factor: float = 3.0,
) -> Dict[str, Any]:
    """Geometric sanity of a rig: errors block a profile, warnings are for a person to judge."""
    checks: List[Dict[str, Any]] = []

    def add(level: str, code: str, msg: str, cams: Sequence[str]) -> None:
        checks.append({"level": level, "code": code, "message": msg, "cameras": list(cams)})

    cams = sorted(c for c, T in T_cam_world.items() if T is not None)
    T = {c: np.asarray(T_cam_world[c], dtype=float) for c in cams}
    bad = [c for c in cams if T[c].shape != (4, 4) or not np.all(np.isfinite(T[c]))]
    if bad:
        add("error", "NON_FINITE", "pose is not a finite 4x4 matrix", bad)
    cams = [c for c in cams if c not in bad]
    not_rot = [c for c in cams if np.abs(T[c][:3, :3].T @ T[c][:3, :3] - np.eye(3)).max() > 1e-6
               or abs(np.linalg.det(T[c][:3, :3]) - 1.0) > 1e-6 or np.abs(T[c][3] - [0, 0, 0, 1]).max() > 1e-9]
    if not_rot:
        add("error", "NOT_A_RIGID_TRANSFORM", "rotation is not orthonormal with determinant +1", not_rot)
    C = {c: camera_center(T[c]) for c in cams}
    for i, a in enumerate(cams):
        for b in cams[i + 1:]:
            d = float(np.linalg.norm(C[a] - C[b]) * 1000.0)
            if d < min_separation_mm:
                add("error", "CAMERAS_COINCIDE", f"{a} and {b} are only {d:.0f} mm apart", [a, b])
    vol = np.asarray(volume_mm, dtype=float) / 1000.0
    centre = np.array([0.0, 0.0, vol[2] / 2.0])
    reach = max_distance_factor * float(np.linalg.norm(vol / 2.0))
    far = [c for c in cams if np.linalg.norm(C[c] - centre) > reach]
    if far:
        add("warning", "FAR_FROM_VOLUME", f"more than {reach:.1f} m from the centre of the capture volume", far)
    away = [c for c in cams if np.dot(viewing_direction(T[c]), centre - C[c]) <= 0.0]
    if away:
        add("warning", "NOT_FACING_VOLUME", "looks away from the centre of the capture volume", away)
    return {"ok": not any(x["level"] == "error" for x in checks), "checks": checks}
