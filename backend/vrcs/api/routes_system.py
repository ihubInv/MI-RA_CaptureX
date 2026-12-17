"""Auth, jobs, settings and the live WebSocket (spec 11)."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect
from sqlalchemy import select

from ..config import settings
from ..db import models as m
from ..db import repository as repo
from .auth import Principal, current_principal, decode_token, issue_token, require
from .schemas import LoginBody
from .state import AppState, get_state

router = APIRouter(tags=["system"])


@router.post("/api/auth/login")
def login(body: LoginBody, st: AppState = Depends(get_state)) -> Dict[str, Any]:
    """Get a token (JWT, 12 h)."""
    with st.db.session() as s:
        u = repo.authenticate(s, body.name, body.password)
        if u is None:
            raise repo.DomainError("BAD_LOGIN", "wrong name or password", 401)
        repo.audit(s, u.id, "login", "user", u.id)
        return issue_token(u)


@router.get("/api/auth/me")
def me(p: Principal = Depends(current_principal)) -> Dict[str, Any]:
    return {"id": p.id, "name": p.name, "role": p.role, "anonymous": p.id is None}


@router.get("/api/jobs/{job_id}")
def job(job_id: str, st: AppState = Depends(get_state), _p: Principal = Depends(require("viewer"))) -> Dict[str, Any]:
    """Job status, progress, log tail and result."""
    with st.db.session() as s:
        j = s.get(m.Job, job_id)
        if j is None:
            raise repo.DomainError("NOT_FOUND", f"job {job_id} not found", 404)
        return repo.job_dict(j)


@router.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str, st: AppState = Depends(get_state), p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    """Stop a job: a queued one never starts, a running one stops at its next check."""
    from ..jobs.runner import request_cancel

    with st.db.session() as s:
        j = s.get(m.Job, job_id)
        if j is None:
            raise repo.DomainError("NOT_FOUND", f"job {job_id} not found", 404)
        if j.state not in ("queued", "running"):
            raise repo.DomainError("NOT_RUNNING", f"job {job_id} is already {j.state}", 409)
        request_cancel(job_id)
        if j.state == "queued":
            j.state, j.stage, j.finished_at = "cancelled", "cancelled", repo.now()
            j.error = {"code": "CANCELLED", "message": "stopped by the operator before it started", "details": {}}
        return repo.job_dict(j)


@router.get("/api/jobs")
def jobs(limit: int = 50, st: AppState = Depends(get_state), _p: Principal = Depends(require("viewer"))) -> List[Dict[str, Any]]:
    with st.db.session() as s:
        return [repo.job_dict(j) for j in s.scalars(select(m.Job).order_by(m.Job.created_at.desc()).limit(min(limit, 500)))]


@router.get("/api/settings")
def get_settings(_p: Principal = Depends(require("viewer"))) -> Dict[str, Any]:
    """Thresholds and processing settings in force (read-only; edit config/settings.yaml)."""
    cfg = settings()
    return {k: cfg[k] for k in ("polling", "calibration", "acquisition", "world", "monitoring")}


@router.get("/api/health")
def health(st: AppState = Depends(get_state)) -> Dict[str, Any]:
    return {"ok": True, "poller": st.poller is not None, "ws_clients": st.hub.subscribers}


@router.websocket("/ws")
async def ws(websocket: WebSocket) -> None:
    """Push events: camera_status, job_progress, alert, verification, profile_approved."""
    st: AppState = websocket.app.state.vrcs
    token = websocket.query_params.get("token")
    if settings()["auth"].get("require_login_for_read", False):
        try:
            if not token:
                raise repo.DomainError("LOGIN_REQUIRED", "login required", 401)
            decode_token(token)
        except repo.DomainError:
            await websocket.close(code=4401)
            return
    await websocket.accept()
    q = st.hub.subscribe()
    try:
        with st.db.session() as s:
            snapshot = list(repo.latest_status(s).values())
        await websocket.send_json({"type": "hello", "camera_status": snapshot})
        while True:
            try:
                ev = await asyncio.wait_for(q.get(), timeout=25.0)
                await websocket.send_json(ev)
            except asyncio.TimeoutError:
                await websocket.send_json({"type": "ping"})
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        st.hub.unsubscribe(q)
