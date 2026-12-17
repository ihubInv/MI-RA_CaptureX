"""Verification checks, movement history, alerts and the overview (spec 9, 11, 12)."""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends
from sqlalchemy import func, select

from ..config import settings
from ..db import models as m
from ..db import repository as repo
from .auth import Principal, require
from ..monitoring.thresholds import thresholds_for, tune_thresholds
from .schemas import TuneBody, VerifyBody
from .state import AppState, get_state

router = APIRouter(tags=["monitoring"])


@router.post("/api/verify")
def start_verify(body: VerifyBody, st: AppState = Depends(get_state), p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    """FR-21: movement check of every camera against the active baseline (job)."""
    with st.db.session() as s:
        row = s.get(m.Session, body.session_id)
        if row is None:
            raise repo.DomainError("NOT_FOUND", f"session {body.session_id} not found", 404)
        if row.type != "verification":
            raise repo.DomainError("BAD_SESSION", f"session {body.session_id} is a {row.type} session, not a verification session")
        if repo.active_profile(s) is None:
            raise repo.DomainError("NO_BASELINE", "approve a rig profile before running movement checks", 409)
    return st.runner.submit("verify", body.model_dump(), p.id)


@router.get("/api/verifications")
def list_verifications(
    camera_id: Optional[str] = None,
    since: Optional[str] = None,
    until: Optional[str] = None,
    limit: int = 100,
    st: AppState = Depends(get_state),
    _p: Principal = Depends(require("viewer")),
) -> List[Dict[str, Any]]:
    """FR-25: check history, filterable by camera and date (ISO dates)."""
    with st.db.session() as s:
        q = select(m.Verification).order_by(m.Verification.ts.desc()).limit(min(limit, 1000))
        if since:
            q = q.where(m.Verification.ts >= dt.datetime.fromisoformat(since))
        if until:
            q = q.where(m.Verification.ts <= dt.datetime.fromisoformat(until))
        if camera_id:
            q = q.where(m.Verification.id.in_(select(m.MovementResult.verification_id).where(m.MovementResult.camera_id == camera_id)))
        out = []
        for v in s.scalars(q):
            d = repo.verification_dict(s, v, with_results=True)
            if camera_id:
                d["results"] = [r for r in d["results"] if r["camera_id"] == camera_id]
            out.append(d)
        return out


@router.get("/api/verifications/{vid}")
def get_verification(vid: int, st: AppState = Depends(get_state), _p: Principal = Depends(require("viewer"))) -> Dict[str, Any]:
    """Per-camera results and recommended actions."""
    with st.db.session() as s:
        v = s.get(m.Verification, vid)
        if v is None:
            raise repo.DomainError("NOT_FOUND", f"verification {vid} not found", 404)
        return repo.verification_dict(s, v)


@router.post("/api/thresholds/tune")
def tune(body: TuneBody, st: AppState = Depends(get_state), _p: Principal = Depends(require("approver"))) -> Dict[str, Any]:
    """Spec 9.2 / Phase 6: suggest per-camera thresholds from back-to-back checks with nothing moved.

    Returns a suggestion only; an admin copies it into settings.yaml (per_camera_thresholds).
    """
    if len(body.verification_ids) < 3:
        raise repo.DomainError("TOO_FEW_CHECKS", "select at least 3 (ideally 5) back-to-back checks taken with nothing moved")
    mon = settings()["monitoring"]
    deltas: Dict[str, List[Any]] = {}
    with st.db.session() as s:
        for vid in body.verification_ids:
            if s.get(m.Verification, vid) is None:
                raise repo.DomainError("NOT_FOUND", f"verification {vid} not found", 404)
        rows = s.scalars(select(m.MovementResult).where(m.MovementResult.verification_id.in_(body.verification_ids)))
        for r in rows:
            if r.d_trans_mm is not None and r.d_rot_deg is not None:
                deltas.setdefault(r.camera_id, []).append((r.d_trans_mm, r.d_rot_deg))
    out = {}
    for cam, d in sorted(deltas.items()):
        cur = thresholds_for(cam, mon)
        new = tune_thresholds({cam: d}, cur)[cam]
        out[cam] = {
            "n": len(d),
            "max_mm": round(max(x[0] for x in d), 3),
            "max_deg": round(max(x[1] for x in d), 4),
            "current": cur.to_dict(),
            "suggested": {k: round(v, 4) for k, v in new.to_dict().items()},
            "changed": new != cur,
        }
    return {"cameras": out, "per_camera_thresholds": {c: v["suggested"] for c, v in out.items() if v["changed"]}}


@router.get("/api/alerts")
def list_alerts(open_only: bool = True, camera_id: Optional[str] = None, limit: int = 200, st: AppState = Depends(get_state),
                _p: Principal = Depends(require("viewer"))) -> List[Dict[str, Any]]:
    with st.db.session() as s:
        q = select(m.Alert).order_by(m.Alert.ts.desc()).limit(min(limit, 2000))
        if open_only:
            q = q.where(m.Alert.acknowledged_at.is_(None))
        if camera_id:
            q = q.where(m.Alert.camera_id == camera_id)
        return [repo.alert_dict(s, a) for a in s.scalars(q)]


@router.post("/api/alerts/{aid}/ack")
def ack_alert(aid: int, st: AppState = Depends(get_state), p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    assert p.id is not None
    with st.db.session() as s:
        a = repo.acknowledge_alert(s, aid, p.id)
        out = repo.alert_dict(s, a)
    st.hub.publish({"type": "alert_ack", "id": aid})
    return out


@router.get("/api/overview")
def overview(st: AppState = Depends(get_state), _p: Principal = Depends(require("viewer"))) -> Dict[str, Any]:
    """Everything the Overview page needs in one call (FR-26)."""
    with st.db.session() as s:
        status = repo.latest_status(s)
        moves = repo.latest_movement(s)
        cams = list(s.scalars(select(m.Camera).where(m.Camera.active.is_(True)).order_by(m.Camera.id)))
        active = repo.active_profile(s)
        last_v = s.scalar(select(m.Verification).order_by(m.Verification.ts.desc()).limit(1))
        open_alerts = s.scalar(select(func.count()).select_from(m.Alert).where(m.Alert.acknowledged_at.is_(None))) or 0
        now = dt.datetime.now(dt.timezone.utc)

        def age_days(t: Optional[dt.datetime]) -> Optional[float]:
            if t is None:
                return None
            if t.tzinfo is None:
                t = t.replace(tzinfo=dt.timezone.utc)
            return round((now - t).total_seconds() / 86400.0, 2)

        states: Dict[str, int] = {}
        cards = []
        for c in cams:
            stt = status.get(c.id) or {}
            state = stt.get("state", "unknown")
            states[state] = states.get(state, 0) + 1
            cards.append({**repo.camera_dict(c), "status": stt or None, "movement": moves.get(c.id)})
        overdue = float(settings()["monitoring"].get("verification_overdue_days", 7))
        since_check = age_days(last_v.ts) if last_v else None
        return {
            "cameras": cards,
            "totals": {"cameras": len(cams), "states": states, "open_alerts": int(open_alerts)},
            "active_profile": repo.profile_summary(s, active) if active else None,
            "active_profile_age_days": age_days(active.approved_at) if active else None,
            "last_verification": repo.verification_dict(s, last_v, with_results=False) if last_v else None,
            "days_since_check": since_check,
            "check_overdue": since_check is None or since_check > overdue,
            "overdue_after_days": overdue,
        }
