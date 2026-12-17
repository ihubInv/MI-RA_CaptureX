"""Calibration jobs, profile versions, approval, exports and reports (spec 11)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select

from ..db import models as m
from ..db import repository as repo
from ..reports import exporters
from ..reports.pdf import render_pdf, report_json
from .auth import Principal, require
from .schemas import ExtrinsicBody, IntrinsicBody, RejectBody
from .state import AppState, get_state

router = APIRouter(tags=["calibration"])


@router.post("/api/calibrate/intrinsic")
def calibrate_intrinsic(body: IntrinsicBody, st: AppState = Depends(get_state), p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    """FR-12: K and distortion per camera (job) -> draft intrinsic profile."""
    with st.db.session() as s:
        if s.get(m.Session, body.session_id) is None:
            raise repo.DomainError("NOT_FOUND", f"session {body.session_id} not found", 404)
    return st.runner.submit("intrinsic_calibration", body.model_dump(exclude_none=True), p.id)


@router.post("/api/calibrate/extrinsic")
def calibrate_extrinsic(body: ExtrinsicBody, st: AppState = Depends(get_state), p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    """FR-14..FR-17; with fixed_camera_ids, selective recalibration (FR-24). Job -> draft rig profile."""
    with st.db.session() as s:
        for sid in filter(None, [body.session_id, body.world_ref_session_id]):
            if s.get(m.Session, sid) is None:
                raise repo.DomainError("NOT_FOUND", f"session {sid} not found", 404)
    return st.runner.submit("extrinsic_calibration", body.model_dump(exclude_none=True), p.id)


@router.get("/api/profiles")
def list_profiles(kind: Optional[str] = None, st: AppState = Depends(get_state), _p: Principal = Depends(require("viewer"))) -> List[Dict[str, Any]]:
    """Versions with status and quality."""
    with st.db.session() as s:
        q = select(m.Profile).order_by(m.Profile.created_at.desc())
        if kind:
            q = q.where(m.Profile.kind == kind)
        return [repo.profile_summary(s, p) for p in s.scalars(q)]


def _full(s: Any, p: m.Profile) -> Dict[str, Any]:
    return {**repo.profile_summary(s, p), "document": repo.profile_document(s, p), "extra": p.extra or {}}


@router.get("/api/profiles/active")
def active(st: AppState = Depends(get_state), _p: Principal = Depends(require("viewer"))) -> Any:
    """The current approved baseline (null when none is approved yet)."""
    with st.db.session() as s:
        p = repo.active_profile(s)
        return _full(s, p) if p else None


@router.get("/api/profiles/{pid}")
def get_profile(pid: int, st: AppState = Depends(get_state), _p: Principal = Depends(require("viewer"))) -> Dict[str, Any]:
    with st.db.session() as s:
        return _full(s, repo.get_profile(s, pid))


@router.post("/api/profiles/{pid}/approve")
def approve(pid: int, st: AppState = Depends(get_state), p: Principal = Depends(require("approver"))) -> Dict[str, Any]:
    """FR-20: make this draft the baseline; the old one becomes superseded (never changed or deleted)."""
    assert p.id is not None
    with st.db.session() as s:
        prof = repo.approve_profile(s, pid, p.id, st.profiles_root)
        out = repo.profile_summary(s, prof)
    st.hub.publish({"type": "profile_approved", "profile_id": pid, "rig_version": out["rig_version"]})
    return out


@router.post("/api/profiles/{pid}/reject")
def reject(pid: int, body: RejectBody, st: AppState = Depends(get_state), p: Principal = Depends(require("approver"))) -> Dict[str, Any]:
    assert p.id is not None
    with st.db.session() as s:
        return repo.profile_summary(s, repo.reject_profile(s, pid, p.id, body.reason))


@router.get("/api/profiles/{pid}/export")
def export(pid: int, format: str = Query("json", pattern="^(json|opencv|colmap)$"), st: AppState = Depends(get_state),
           _p: Principal = Depends(require("viewer"))) -> Response:
    """FR-29: JSON, OpenCV YAML (one file per camera, zipped) or COLMAP text files (zipped)."""
    with st.db.session() as s:
        prof = repo.get_profile(s, pid)
        doc = repo.profile_document(s, prof)
    files = exporters.export(doc, format)
    if format == "json":
        return JSONResponse(doc, headers={"Content-Disposition": f'attachment; filename="vrcs_rig_v{doc["rig_version"]}.json"'})
    data = exporters.zip_files(files)
    name = f"vrcs_rig_v{doc['rig_version']}_{format}.zip"
    return Response(data, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/api/reports/{pid}.pdf")
def report_pdf(pid: int, st: AppState = Depends(get_state), _p: Principal = Depends(require("viewer"))) -> Response:
    """FR-28: calibration report per profile version."""
    with st.db.session() as s:
        prof = repo.get_profile(s, pid)
        doc = repo.profile_document(s, prof)
        extra = prof.extra or {}
    pdf = render_pdf(doc, extra)
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="vrcs_rig_v{doc["rig_version"]}.pdf"'})


@router.get("/api/reports/{pid}.json")
def report_json_route(pid: int, st: AppState = Depends(get_state), _p: Principal = Depends(require("viewer"))) -> Dict[str, Any]:
    with st.db.session() as s:
        prof = repo.get_profile(s, pid)
        return report_json(repo.profile_document(s, prof), {"summary": repo.profile_summary(s, prof), "extra": prof.extra or {}})
