"""Movement status thresholds and recommended actions (spec 9.2, 9.3; FR-22, FR-23)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import Enum
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import numpy as np


class Status(str, Enum):
    STABLE = "stable"
    WATCH = "watch"
    MOVED = "moved"
    OPTICS_CHANGED = "optics_changed"
    NOT_VERIFIED = "not_verified"


# Higher = worse. Used to pick "the worse of the two measures" and rig summaries.
SEVERITY = {Status.STABLE: 0, Status.WATCH: 1, Status.OPTICS_CHANGED: 2, Status.MOVED: 3, Status.NOT_VERIFIED: 1}


class Action(str, Enum):
    NONE = "none"
    EXTRINSIC = "extrinsic_recalibration"
    INTRINSIC_CHECK = "intrinsic_check"
    INTRINSIC_EXTRINSIC = "intrinsic_and_extrinsic"
    NETWORK_CHECK = "network_check"
    RECHECK = "recheck"


class RigAction(str, Enum):
    NONE = "none"
    SELECTIVE_EXTRINSIC = "selective_extrinsic_recalibration"
    FULL_EXTRINSIC = "full_extrinsic_recalibration"
    INTRINSIC_CHECK = "intrinsic_check"
    REPLACE_TARGET = "replace_target_and_recheck"
    NETWORK_CHECK = "network_check"


@dataclass(frozen=True)
class Thresholds:
    stable_mm: float = 1.0
    moved_mm: float = 3.0
    stable_deg: float = 0.05
    moved_deg: float = 0.20

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "Thresholds":
        return cls(**{k: float(d[k]) for k in ("stable_mm", "moved_mm", "stable_deg", "moved_deg") if k in d})

    def to_dict(self) -> Dict[str, float]:
        return asdict(self)


def thresholds_for(camera_id: str, monitoring_cfg: Mapping[str, Any]) -> Thresholds:
    """Rig-wide thresholds, overridden per camera where configured (spec 9.2)."""
    base = dict(monitoring_cfg.get("thresholds", {}))
    base.update((monitoring_cfg.get("per_camera_thresholds") or {}).get(camera_id, {}))
    return Thresholds.from_dict(base)


def classify_pose(d_mm: float, d_deg: float, th: Thresholds) -> Status:
    """The worse of translation and rotation decides the status."""

    def level(v: float, lo: float, hi: float) -> Status:
        if v > hi:
            return Status.MOVED
        if v >= lo:
            return Status.WATCH
        return Status.STABLE

    a = level(d_mm, th.stable_mm, th.moved_mm)
    b = level(d_deg, th.stable_deg, th.moved_deg)
    return a if SEVERITY[a] >= SEVERITY[b] else b


def optics_changed(
    lens_now: Optional[Mapping[str, Optional[float]]],
    lens_baseline: Optional[Mapping[str, Optional[float]]],
    tolerance: Mapping[str, float],
) -> List[str]:
    """Reasons the lens readouts no longer match the baseline (spec 6, 9.2)."""
    reasons: List[str] = []
    if not lens_now or not lens_baseline:
        return reasons
    pairs = (("focus_normalised", "focus_normalised", "focus"), ("zoom_mm", "zoom_mm", "zoom"))
    for key, tol_key, label in pairs:
        a, b = lens_now.get(key), lens_baseline.get(key)
        if a is None or b is None:
            continue
        tol = float(tolerance.get(tol_key, 0.0))
        if abs(float(a) - float(b)) > tol:
            reasons.append(f"{label} readout {float(a):.4g} differs from baseline {float(b):.4g}")
    return reasons


def camera_action(status: Status, offline: bool = False, hardware_changed: bool = False, rms_drift: bool = False) -> Action:
    if offline:
        return Action.NETWORK_CHECK
    if hardware_changed:
        return Action.INTRINSIC_EXTRINSIC
    if status == Status.MOVED:
        return Action.EXTRINSIC
    if status == Status.OPTICS_CHANGED:
        return Action.INTRINSIC_EXTRINSIC if rms_drift else Action.INTRINSIC_CHECK
    if status == Status.NOT_VERIFIED:
        return Action.RECHECK
    return Action.NONE


def rig_action(statuses: Mapping[str, Status], target_misplaced: bool, offline: Iterable[str] = ()) -> Tuple[RigAction, str]:
    """Rig-level recommendation following the table in spec 9.3."""
    moved = sorted(c for c, s in statuses.items() if s == Status.MOVED)
    optics = sorted(c for c, s in statuses.items() if s == Status.OPTICS_CHANGED)
    off = sorted(offline)
    if target_misplaced:
        return RigAction.REPLACE_TARGET, (
            "Most cameras moved by one rigid transform: the target was misplaced (or the whole rig moved as one). "
            "Re-place the target on its floor marks and run the check again; if it repeats, the rig frame moved."
        )
    if len(moved) > 3:
        return RigAction.FULL_EXTRINSIC, f"{len(moved)} cameras moved ({', '.join(moved)}): full extrinsic recalibration."
    if moved:
        return RigAction.SELECTIVE_EXTRINSIC, f"Selective extrinsic recalibration of {', '.join(moved)}; other cameras held fixed."
    if optics:
        return RigAction.INTRINSIC_CHECK, f"Optics changed on {', '.join(optics)}: run an intrinsic check."
    if off:
        return RigAction.NETWORK_CHECK, f"Not verified (offline): {', '.join(off)}. No geometry claim is made."
    return RigAction.NONE, "All verified cameras are within thresholds."


def tune_thresholds(
    repeat_deltas: Mapping[str, Sequence[Tuple[float, float]]],
    defaults: Thresholds,
) -> Dict[str, Thresholds]:
    """Per-camera thresholds from back-to-back checks with nothing moved (spec 9.2, Phase 6).

    Each stable threshold becomes the larger of the default and 3x the
    observed standard deviation; the moved threshold is never below it.
    """
    out: Dict[str, Thresholds] = {}
    for cam, deltas in repeat_deltas.items():
        arr = np.asarray(deltas, dtype=float).reshape(-1, 2)
        sd_mm = float(np.std(arr[:, 0], ddof=1)) if len(arr) > 1 else 0.0
        sd_deg = float(np.std(arr[:, 1], ddof=1)) if len(arr) > 1 else 0.0
        s_mm = max(defaults.stable_mm, 3 * sd_mm)
        s_deg = max(defaults.stable_deg, 3 * sd_deg)
        out[cam] = Thresholds(s_mm, max(defaults.moved_mm, s_mm), s_deg, max(defaults.moved_deg, s_deg))
    return out
