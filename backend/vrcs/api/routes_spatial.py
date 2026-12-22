"""Spatial sync: camera poses in the common world frame, camera-pair transforms,
baseline-vs-current comparison and automatic coordinate updates (Spatial page).

Temporal sync (/api/sync, record, clocks) is separate and unchanged.
"""

from __future__ import annotations

import csv
import io
from typing import Any, Dict, List, Optional, Union

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from sqlalchemy import select

from ..calibration.charuco import CHESSBOARD, BoardSpec
from ..config import settings
from ..db import models as m
from ..db import repository as repo
from ..spatial import service
from ..spatial.watch import WatchState
from .auth import Principal, require
from .schemas import CheckerboardBody, SpatialCheckBody, SpatialUpdateBody, SpatialWatchBody
from .state import AppState, get_state

router = APIRouter(prefix="/api/spatial", tags=["spatial"])


def _profile(s: Any, profile_id: Optional[int]) -> m.Profile:
    if profile_id is not None:
        p = repo.get_profile(s, profile_id)
        if p.kind != "rig":
            raise repo.DomainError("NOT_A_RIG_PROFILE", f"profile {p.rig_version} is an intrinsic profile; it has no camera poses")
        return p
    p = repo.active_profile(s)
    if p is None:
        raise repo.DomainError("NO_BASELINE", "no approved rig profile yet: calibrate and approve one first", 404)
    return p


def watch_state(st: AppState) -> WatchState:
    if st.spatial_watch is None:
        w = (settings().get("spatial") or {}).get("watch") or {}
        st.spatial_watch = WatchState(bool(w.get("enabled", False)), float(w.get("interval_min", 30)))
    return st.spatial_watch  # type: ignore[no-any-return]


def _checkerboard_dict(row: m.Board) -> Dict[str, Any]:
    spec = repo.board_spec(row)
    c, r = spec.inner_corners
    return {**repo.board_dict(row), "inner_cols": c, "inner_rows": r,
            "orientation_ambiguous": spec.orientation_ambiguous,
            "size_mm": [spec.squares_x * spec.square_mm, spec.squares_y * spec.square_mm]}


@router.get("/checkerboards")
def list_checkerboards(st: AppState = Depends(get_state), _p: Principal = Depends(require("viewer"))) -> List[Dict[str, Any]]:
    """Registered plain checkerboards (dictionary CHESSBOARD), counted by inner corners."""
    with st.db.session() as s:
        return [_checkerboard_dict(b) for b in s.scalars(select(m.Board).where(m.Board.dictionary == CHESSBOARD).order_by(m.Board.id))]


@router.post("/checkerboards")
def register_checkerboard(body: CheckerboardBody, st: AppState = Depends(get_state),
                          p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    """Register a checkerboard from its inner-corner counts and measured square size.

    A changed size becomes a new board version; earlier calibrations keep theirs."""
    spec = BoardSpec.chessboard(body.board_id, body.inner_cols, body.inner_rows, body.square_mm,
                                material=body.material or "", measured_on=body.measured_on or "",
                                measured_by=body.measured_by or "")
    try:
        spec.validate()
    except ValueError as e:
        raise repo.DomainError("BAD_BOARD", str(e)) from e
    with st.db.session() as s:
        row = repo.board_row_from_spec(s, spec)
        repo.audit(s, p.id, "board_registered", "board", row.id, None, repo.board_dict(row))
        out = _checkerboard_dict(row)
    if spec.orientation_ambiguous:
        out["warning"] = (f"{body.inner_cols} x {body.inner_rows} inner corners looks the same turned 180 degrees: "
                          "fine for intrinsic calibration, refused for extrinsic calibration, world reference and verification.")
    return out


@router.get("/rig")
def rig(profile_id: Optional[int] = None, st: AppState = Depends(get_state), _p: Principal = Depends(require("viewer"))) -> Dict[str, Any]:
    """Every camera's position (mm), orientation and viewing direction in the world frame (default: the baseline)."""
    with st.db.session() as s:
        out = service.rig_view(s, _profile(s, profile_id), settings())
        out["latest_movement"] = repo.latest_movement(s)
    have = {c["camera_id"] for c in out["cameras"]}
    out["missing_cameras"] = sorted(c.id for c in st.inventory.cameras if c.id not in have)
    return out


@router.get("/pairs", response_model=None)
def pairs(profile_id: Optional[int] = None, format: str = "json", st: AppState = Depends(get_state),
          _p: Principal = Depends(require("viewer"))) -> Union[List[Dict[str, Any]], Response]:
    """All N(N-1)/2 camera pairs: T_a_b (4x4, camera b into camera a), baseline length and angles."""
    with st.db.session() as s:
        p = _profile(s, profile_id)
        rows, ver = service.rig_pairs(p), p.rig_version
    if format != "csv":
        return rows
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["a", "b", "baseline_mm", "rotation_deg", "axis_angle_deg", "confidence", "shared_frames"]
               + [f"T_a_b_{i}{j}" for i in range(4) for j in range(4)] + [f"T_b_a_{i}{j}" for i in range(4) for j in range(4)])
    for r in rows:
        w.writerow([r["a"], r["b"], f"{r['baseline_mm']:.3f}", f"{r['rotation_deg']:.4f}", f"{r['axis_angle_deg']:.4f}",
                    r["confidence"]["level"], r["confidence"]["shared_frames"]]
                   + [f"{v:.9g}" for row in r["T_a_b"] for v in row] + [f"{v:.9g}" for row in r["T_b_a"] for v in row])
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="camera_pairs_v{ver}.csv"'})


@router.get("/checks/{vid}")
def check(vid: int, st: AppState = Depends(get_state), _p: Principal = Depends(require("viewer"))) -> Dict[str, Any]:
    """Baseline poses next to the poses this movement check measured, per camera and per pair."""
    with st.db.session() as s:
        return service.compare_check(s, vid)


@router.post("/plan")
def plan(body: SpatialUpdateBody, st: AppState = Depends(get_state), _p: Principal = Depends(require("viewer"))) -> Dict[str, Any]:
    """Dry run of an update: which cameras would get a new pose, which keep theirs and why. Writes nothing."""
    with st.db.session() as s:
        return service.plan_for_check(s, body.verification_id, settings(), body.camera_ids, body.include_watch,
                                      body.min_targets).to_dict()


@router.post("/update")
def update(body: SpatialUpdateBody, st: AppState = Depends(get_state), p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    """Draft rig profile with the moved cameras re-posed (job). Approval stays a separate, manual step."""
    with st.db.session() as s:
        service.get_verification(s, body.verification_id)
    return st.runner.submit("spatial_update", body.model_dump(), p.id)


@router.post("/check")
def start_check(body: SpatialCheckBody, st: AppState = Depends(get_state), p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    """Spatial check from the live streams of the fixed reference targets (job)."""
    with st.db.session() as s:
        if repo.active_profile(s) is None:
            raise repo.DomainError("NO_BASELINE", "approve a rig profile before running spatial checks", 409)
    return st.runner.submit("spatial_check", body.model_dump(exclude_none=True), p.id)


@router.get("/watch")
def get_watch(st: AppState = Depends(get_state), _p: Principal = Depends(require("viewer"))) -> Dict[str, Any]:
    return watch_state(st).to_dict()


@router.post("/watch")
def set_watch(body: SpatialWatchBody, st: AppState = Depends(get_state), p: Principal = Depends(require("admin"))) -> Dict[str, Any]:
    """Switch the periodic spatial check on or off until the next restart (settings.yaml is the default)."""
    w = watch_state(st)
    before = w.to_dict()
    w.enabled = body.enabled
    if body.interval_min is not None:
        w.interval_min = float(body.interval_min)
    with st.db.session() as s:
        repo.audit(s, p.id, "spatial_watch", "settings", "spatial.watch", before, w.to_dict())
    return w.to_dict()
