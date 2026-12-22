"""Database glue for spatial sync: rig poses of a profile, checks, update drafts.

Reads the existing tables (profiles, camera_calibrations, verifications,
movement_results); writes only new draft profiles through
``repository.create_profile``. Approved profiles are never changed.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import __version__
from ..config import git_commit
from ..db import models as m
from ..db import repository as repo
from .geometry import all_pairs, camera_pose, compare_rigs, validate_rig
from .update import MeasuredCamera, UpdatePlan, plan_update


def profile_poses(p: m.Profile) -> Dict[str, np.ndarray]:
    out = {}
    for c in p.cameras:
        T = repo.T_of(c)
        if T is not None:
            out[c.camera_id] = T
    return out


def rig_view(s: Session, p: m.Profile, cfg: Mapping[str, Any]) -> Dict[str, Any]:
    """Every camera's position and orientation in the world frame, plus geometry checks."""
    poses = profile_poses(p)
    cams = []
    for c in sorted(p.cameras, key=lambda r: r.camera_id):
        if c.camera_id not in poses:
            continue
        cams.append({**camera_pose(c.camera_id, poses[c.camera_id]), "K": c.K, "resolution": c.resolution,
                     "rms_px": c.rms_px})
    vol = (cfg.get("world") or {}).get("volume_mm") or [4000, 4000, 2500]
    extra = p.extra or {}
    graph = extra.get("graph") or {}
    return {
        "profile": repo.profile_summary(s, p),
        "world_reference": extra.get("world_reference"),
        "checkerboard": extra.get("checkerboard"),
        "graph": {"components": graph.get("components"), "reference": graph.get("reference"),
                  "edges": graph.get("edges")} if graph else None,
        "world_frame": {"origin": "centre of the capture volume, fixed by the world_ref board at its measured pose",
                        "axes": "right-handed, Z up", "units": "m",
                        "camera_axes": "OpenCV: x right, y down, z forward",
                        "transform": "T_cam_world maps world points into the camera; T_a_b maps camera b into camera a",
                        "defined_by": (p.extra or {}).get("world_defined_by")},
        "volume_mm": vol,
        "cameras": cams,
        "validation": validate_rig(poses, vol, float((cfg.get("spatial") or {}).get("min_separation_mm", 50))),
        "pose_graph": (p.extra or {}).get("pose_graph"),
        "spatial_update": (p.extra or {}).get("spatial_update"),
    }


def rig_pairs(p: m.Profile) -> List[Dict[str, Any]]:
    edges = ((p.extra or {}).get("graph") or {}).get("edges") or []
    shared = {(e["a"], e["b"]): int(e.get("shared_frames", 0)) for e in edges}
    return all_pairs(profile_poses(p), shared, {c.camera_id: c.rms_px for c in p.cameras})


def get_verification(s: Session, vid: int) -> m.Verification:
    v = s.get(m.Verification, vid)
    if v is None:
        raise repo.DomainError("NOT_FOUND", f"verification {vid} not found", 404)
    return v


def measured_cameras(s: Session, vid: int) -> List[MeasuredCamera]:
    rows = s.scalars(select(m.MovementResult).where(m.MovementResult.verification_id == vid))
    out = []
    for r in rows:
        d = r.detail or {}
        T = d.get("T_cam_world_current")
        out.append(MeasuredCamera(r.camera_id, r.status, None if T is None else np.asarray(T, dtype=float),
                                  d.get("reproj_px"), int(d.get("n_targets") or 0), int(d.get("n_frames") or 0),
                                  d.get("consensus_inlier")))
    return out


def compare_check(s: Session, vid: int) -> Dict[str, Any]:
    """Baseline poses against the poses a movement check measured (baseline vs current)."""
    v = get_verification(s, vid)
    base = repo.get_profile(s, v.baseline_profile_id)
    T_base = profile_poses(base)
    meas = {mc.camera_id: mc for mc in measured_cameras(s, vid)}
    T_now = {c: mc.T_cam_world_current for c, mc in meas.items() if mc.T_cam_world_current is not None and c in T_base}
    flagged = [c for c, mc in meas.items() if mc.status in ("moved", "watch")]
    cmp = compare_rigs(T_base, T_now, focus=flagged)
    cams = []
    for c in sorted(T_base):
        mc = meas.get(c)
        cams.append({
            "camera_id": c,
            "status": mc.status if mc else "not_verified",
            "baseline": camera_pose(c, T_base[c]),
            "current": camera_pose(c, T_now[c]) if c in T_now else None,
            "reproj_px": mc.reproj_px if mc else None,
            "n_targets": mc.n_targets if mc else 0,
            **(cmp["cameras"].get(c) or {"d_trans_mm": None, "d_rot_deg": None, "d_position_mm": None}),
        })
    active = repo.active_profile(s)
    return {
        "verification": repo.verification_dict(s, v, with_results=False),
        "baseline_profile_id": base.id,
        "baseline_version": base.rig_version,
        "baseline_is_active": active is not None and active.id == base.id,
        "has_poses": bool(T_now),
        "cameras": cams,
        "flagged": sorted(flagged),  # Moved or Watch: their pairs are listed
        "pairs": cmp["pairs"],
    }


def update_settings(cfg: Mapping[str, Any]) -> Dict[str, Any]:
    u = (cfg.get("spatial") or {}).get("update") or {}
    return {
        "statuses": list(u.get("statuses") or ["moved"]),
        "min_targets": int(u.get("min_targets", 2)),
        "max_reproj_px": float(u.get("max_reproj_px", 1.5)),
        "min_anchor_cameras": int(u.get("min_anchor_cameras", 2)),
        "volume_mm": (cfg.get("world") or {}).get("volume_mm") or [4000, 4000, 2500],
        "min_separation_mm": float((cfg.get("spatial") or {}).get("min_separation_mm", 50)),
    }


def plan_for_check(s: Session, vid: int, cfg: Mapping[str, Any], camera_ids: Optional[Sequence[str]] = None,
                   include_watch: bool = False, min_targets: Optional[int] = None) -> UpdatePlan:
    """``min_targets`` overrides spatial.update.min_targets for this plan, e.g. 1 with a single fixed
    checkerboard: the operator accepts a pose from one planar board (the draft still needs approval)."""
    v = get_verification(s, vid)
    base = repo.get_profile(s, v.baseline_profile_id)
    opts = update_settings(cfg)
    if min_targets is not None:
        opts["min_targets"] = max(1, int(min_targets))
    statuses = opts.pop("statuses") + (["watch"] if include_watch else [])
    return plan_update(profile_poses(base), measured_cameras(s, vid), bool(v.target_misplaced), camera_ids,
                       statuses=statuses, **opts)


def create_update_draft(s: Session, vid: int, plan: UpdatePlan, user_id: Optional[int], job_id: Optional[str] = None) -> m.Profile:
    """New draft rig profile: moved cameras re-posed, every other row copied from the baseline exactly."""
    v = get_verification(s, vid)
    base = repo.get_profile(s, v.baseline_profile_id)
    active = repo.active_profile(s)
    if active is None or active.id != base.id:
        raise repo.DomainError(
            "BASELINE_CHANGED",
            f"check #{vid} was made against v{base.rig_version}, which is no longer the active baseline; run a new check",
            409,
        )
    if not plan.ok:
        why = plan.blocked or ["no camera qualifies for an update"]
        raise repo.DomainError("UPDATE_NOT_POSSIBLE", "; ".join(why), 422,
                               {"skipped": plan.skipped, "blocked": plan.blocked})
    entries = []
    for c in base.cameras:
        e = {k: getattr(c, k) for k in ("camera_id", "K", "dist", "R", "t", "center_mm", "rms_px", "p95_px", "n_obs",
                                       "resolution", "lens", "std_intrinsics", "intrinsics_source_profile")}
        u = plan.updated.get(c.camera_id)
        if u is not None:
            T = np.asarray(u["T_cam_world"], dtype=float)
            R, t = T[:3, :3], T[:3, 3]
            e.update({"R": R.tolist(), "t": t.tolist(), "center_mm": ((-R.T @ t) * 1000.0).tolist(),
                      "rms_px": float(u["reproj_px"]), "p95_px": None, "n_obs": int(u.get("n_frames") or 0)})
        entries.append(e)
    rms = [e["rms_px"] for e in entries if e["rms_px"] is not None]
    bx = base.extra or {}
    extra = {k: bx[k] for k in ("graph", "world_defined_by", "world_ref_rms_px", "board_positions", "world_reference",
                                "checkerboard") if k in bx}
    extra.update({
        "job_id": job_id,
        "spatial_update": {
            "verification_id": vid,
            "baseline_profile_id": base.id,
            "baseline_version": base.rig_version,
            **plan.to_dict(),
        },
    })
    for u in extra["spatial_update"]["updated"].values():
        u.pop("T_cam_world", None)  # already in the camera rows
    sessions = list(base.sessions or []) + ([v.session_id] if v.session_id not in (base.sessions or []) else [])
    p = repo.create_profile(
        s, "rig", entries, sessions, base.board_id, user_id, git_commit(), f"vrcs {__version__}",
        {"source": "spatial_update", "verification_id": vid, "updated_cameras": sorted(plan.updated)},
        {"mean_reproj_px": float(np.mean(rms)) if rms else None, "p95_reproj_px": base.p95_reproj_px,
         "scale_error_mm": base.scale_error_mm},
        extra,
    )
    repo.audit(s, user_id, "spatial_update_draft", "profile", p.id, {"baseline": base.rig_version},
               {"rig_version": p.rig_version, "updated": sorted(plan.updated), "verification_id": vid})
    return p


def reference_target_boards(s: Session, baseline_id: int, keys: Sequence[str] = ()) -> List[m.Board]:
    """Boards to look for in a live check: configured keys, else the baseline's reference check targets."""
    if keys:
        boards = [s.scalar(select(m.Board).where(m.Board.board_key == k)) for k in keys]
        missing = [k for k, b in zip(keys, boards) if b is None]
        if missing:
            raise repo.DomainError("NOT_FOUND", f"reference target board(s) not registered: {', '.join(missing)}", 404)
        return [b for b in boards if b is not None]
    v = s.scalar(select(m.Verification).where(m.Verification.baseline_profile_id == baseline_id, m.Verification.is_reference.is_(True)))
    if v is None:
        v = s.scalar(select(m.Verification).order_by(m.Verification.ts.desc()).limit(1))
    sess = s.get(m.Session, v.session_id) if v else None
    ids = list(sess.target_board_ids or []) if sess else []
    return [b for b in (s.get(m.Board, i) for i in ids) if b is not None]
