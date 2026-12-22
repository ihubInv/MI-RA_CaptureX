"""Automatic coordinate update after a movement check (pure planning, no database).

A movement check re-solves every camera's pose from the fixed reference
targets, in the baseline's world frame: each target is placed in the world
by the cameras that still agree with the baseline (``rigid_consensus``), so
the world frame is held by the unmoved cameras and the targets, never by the
camera that moved. That makes the re-solved pose of a moved camera directly
usable as its new extrinsics.

``plan_update`` decides which cameras get a new pose and checks the result:

* only cameras with an accepted status (default Moved) are re-posed;
  every other camera keeps its baseline pose bit for bit;
* the update is refused when a target was misplaced, when fewer than
  ``min_anchor_cameras`` Stable cameras agree on the targets, or when the
  new rig fails ``geometry.validate_rig``;
* a camera is left out (with the reason) when its optics changed, it was
  not verified, it saw fewer than ``min_targets`` targets, or its pose fits
  the targets worse than ``max_reproj_px``.

The plan never writes anything; ``service.create_update_draft`` turns it
into a draft profile that a person must approve.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence

import numpy as np

from ..calibration.transforms import pose_delta
from .geometry import compare_rigs, validate_rig

NEVER_UPDATE = {"optics_changed": "optics changed: recalibrate intrinsics first, then extrinsics",
                "not_verified": "camera was not verified (offline or no target in view)"}


@dataclass
class MeasuredCamera:
    """One camera's row of a movement check."""
    camera_id: str
    status: str
    T_cam_world_current: Optional[np.ndarray]
    reproj_px: Optional[float] = None
    n_targets: int = 0
    n_frames: int = 0
    consensus_inlier: Optional[bool] = None


@dataclass
class UpdatePlan:
    ok: bool
    updated: Dict[str, Dict[str, Any]]           # camera -> {T_cam_world, d_trans_mm, d_rot_deg, reproj_px, ...}
    skipped: Dict[str, str]                      # camera -> why it keeps its baseline pose
    unchanged: List[str]
    anchors: List[str]
    blocked: List[str] = field(default_factory=list)  # reasons the whole update is refused
    validation: Dict[str, Any] = field(default_factory=dict)
    comparison: Dict[str, Any] = field(default_factory=dict)

    @property
    def new_poses(self) -> Dict[str, np.ndarray]:
        return {c: np.asarray(u["T_cam_world"]) for c, u in self.updated.items()}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "updated": {c: {k: (np.asarray(v).tolist() if isinstance(v, np.ndarray) else v) for k, v in u.items()}
                        for c, u in self.updated.items()},
            "skipped": self.skipped,
            "unchanged": self.unchanged,
            "anchors": self.anchors,
            "blocked": self.blocked,
            "validation": self.validation,
            "comparison": self.comparison,
        }


def plan_update(
    baseline: Mapping[str, np.ndarray],
    measured: Sequence[MeasuredCamera],
    target_misplaced: bool = False,
    camera_ids: Optional[Sequence[str]] = None,
    statuses: Sequence[str] = ("moved",),
    min_targets: int = 2,
    max_reproj_px: float = 1.5,
    min_anchor_cameras: int = 2,
    volume_mm: Sequence[float] = (4000.0, 4000.0, 2500.0),
    min_separation_mm: float = 50.0,
) -> UpdatePlan:
    """Which cameras to re-pose from a movement check, and is the result trustworthy?

    ``camera_ids`` (operator's choice) overrides ``statuses``; the per-camera
    quality checks apply either way.
    """
    rows = {m.camera_id: m for m in measured}
    anchors = sorted(c for c, m in rows.items() if m.status == "stable" and m.consensus_inlier is not False and c in baseline)
    blocked: List[str] = []
    if target_misplaced:
        blocked.append("a reference target is out of place: re-place it and re-run the check before updating any camera")
    if len(anchors) < min_anchor_cameras:
        blocked.append(f"only {len(anchors)} Stable camera(s) agree on the targets; at least {min_anchor_cameras} "
                       "are needed to hold the world frame")

    if camera_ids is not None:
        candidates = [c for c in camera_ids if c in baseline]
        unknown = [c for c in camera_ids if c not in baseline]
    else:
        candidates = sorted(c for c, m in rows.items() if m.status in set(statuses) and c in baseline)
        unknown = []
    updated: Dict[str, Dict[str, Any]] = {}
    skipped: Dict[str, str] = {c: "not in the baseline profile" for c in unknown}
    for c in candidates:
        m = rows.get(c)
        if m is None:
            skipped[c] = "not in this movement check"
        elif m.status in NEVER_UPDATE:
            skipped[c] = NEVER_UPDATE[m.status]
        elif m.T_cam_world_current is None:
            skipped[c] = "no re-solved pose stored for this check (re-run the check)"
        elif m.n_targets < min_targets:
            skipped[c] = (f"saw {m.n_targets} target(s); {min_targets} are needed for a well-conditioned pose. "
                          "Place another target in its view, or recalibrate it selectively")
        elif m.reproj_px is None or m.reproj_px > max_reproj_px:
            skipped[c] = f"new pose fits the targets at {m.reproj_px if m.reproj_px is not None else float('nan'):.2f} px (limit {max_reproj_px} px)"
        else:
            T = np.asarray(m.T_cam_world_current, dtype=float)
            d_mm, d_deg = pose_delta(np.asarray(baseline[c]), T)
            updated[c] = {"T_cam_world": T, "d_trans_mm": d_mm, "d_rot_deg": d_deg, "reproj_px": m.reproj_px,
                          "n_targets": m.n_targets, "n_frames": m.n_frames, "status": m.status}

    new_rig = {c: np.asarray(T, dtype=float) for c, T in baseline.items() if T is not None}
    new_rig.update({c: u["T_cam_world"] for c, u in updated.items()})
    validation = validate_rig(new_rig, volume_mm, min_separation_mm)
    # Problems the baseline already had are not this update's doing.
    errors = [x for x in validation["checks"] if x["level"] == "error" and set(x["cameras"]) & set(updated)]
    if errors:
        blocked.append("the updated rig fails geometry checks: " + "; ".join(f"{x['code']} ({', '.join(x['cameras'])})" for x in errors))
    comparison = compare_rigs(baseline, new_rig, focus=list(updated))
    unchanged = sorted(c for c in baseline if c not in updated)
    ok = not blocked and bool(updated)
    return UpdatePlan(ok, updated, skipped, unchanged, anchors, blocked, validation, comparison)
