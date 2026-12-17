"""Boards, sessions, import, extraction, detection and QC review (spec 7, 11)."""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

import cv2
from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from fastapi.responses import Response
from sqlalchemy import select

from ..acquisition import qc as qcmod
from ..acquisition.sessions import IMAGE_EXT, VIDEO_EXT, SessionType, atomic_write_json
from ..calibration.charuco import BoardSpec, CameraDetections
from ..db import models as m
from ..db import repository as repo
from .auth import Principal, require
from .routes_cameras import _client
from .schemas import BoardBody, DetectBody, ExtractBody, ImportBody, TakeFetchBody, TakeImportBody, QCPatch, SessionBody
from .state import AppState, get_state

router = APIRouter(tags=["sessions"])


# -- boards ----------------------------------------------------------------------
@router.get("/api/boards")
def list_boards(st: AppState = Depends(get_state), _p: Principal = Depends(require("viewer"))) -> List[Dict[str, Any]]:
    with st.db.session() as s:
        return [repo.board_dict(b) for b in s.scalars(select(m.Board).order_by(m.Board.board_key, m.Board.version))]


@router.post("/api/boards")
def register_board(body: BoardBody, st: AppState = Depends(get_state), p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    """FR-10: a reprinted or re-measured board becomes a new version, never an edit."""
    spec = BoardSpec(body.board_id, body.squares_x, body.squares_y, body.square_mm, body.marker_mm, body.dictionary,
                     marker_id_offset=body.marker_id_offset, material=body.material,
                     measured_on=body.measured_on or "", measured_by=body.measured_by or "")
    try:
        spec.make_cv_board()
    except Exception as e:  # noqa: BLE001 - bad dictionary or geometry
        raise repo.DomainError("BAD_BOARD", f"OpenCV rejects this board: {e}")
    with st.db.session() as s:
        row = repo.board_row_from_spec(s, spec)
        repo.audit(s, p.id, "board_registered", "board", row.id, None, repo.board_dict(row))
        return repo.board_dict(row)


@router.get("/api/boards/{board_id}/image.png")
def board_image(board_id: int, px_per_square: int = Query(200, le=600), st: AppState = Depends(get_state)) -> Response:
    """Printable board image (print at 100% and measure the squares afterwards)."""
    with st.db.session() as s:
        b = s.get(m.Board, board_id)
        if b is None:
            raise repo.DomainError("NOT_FOUND", "board not found", 404)
        img = repo.board_spec(b).render(px_per_square, margin_px=px_per_square // 2)
    ok, buf = cv2.imencode(".png", img)
    return Response(buf.tobytes(), media_type="image/png")


# -- sessions ----------------------------------------------------------------------
def _session_dict(s: Any, row: m.Session, st: AppState) -> Dict[str, Any]:
    info = None
    try:
        info = st.sessions.load(row.id)
    except FileNotFoundError:
        pass
    board = s.get(m.Board, row.board_id)
    return {
        "id": row.id,
        "type": row.type,
        "board": repo.board_dict(board) if board else None,
        "target_board_ids": row.target_board_ids or [],
        "operator": repo.user_name(s, row.operator_id),
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "synced": row.synced,
        "notes": row.notes,
        "status": row.status,
        "cameras": [
            {"camera_id": c.camera_id, "frames_total": c.frames_total, "frames_kept": c.frames_kept, "resolution": c.resolution, "fps": c.fps}
            for c in sorted(row.cameras, key=lambda c: c.camera_id)
        ],
        "sync": info.sync if info else {},
        "alignment": info.alignment if info else {},
    }


@router.get("/api/sessions")
def list_sessions(type: Optional[str] = None, st: AppState = Depends(get_state), _p: Principal = Depends(require("viewer"))) -> List[Dict[str, Any]]:
    with st.db.session() as s:
        q = select(m.Session).order_by(m.Session.started_at.desc())
        if type:
            q = q.where(m.Session.type == type)
        return [_session_dict(s, r, st) for r in s.scalars(q)]


@router.post("/api/sessions")
async def create_session(body: SessionBody, st: AppState = Depends(get_state), p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    """FR-06: unique id, type, operator, board and cameras. Records each camera's format, lens and sync state."""
    known = {c.id for c in st.inventory.cameras}
    bad = [c for c in body.camera_ids if c not in known]
    if bad or not body.camera_ids:
        raise repo.DomainError("BAD_CAMERAS", f"unknown or no cameras: {', '.join(bad) or '(none)'}")
    with st.db.session() as s:
        board = s.get(m.Board, body.board_id)
        if board is None:
            raise repo.DomainError("NOT_FOUND", "board not found", 404)
        targets = [s.get(m.Board, t) for t in body.target_board_ids]
        if any(t is None for t in targets):
            raise repo.DomainError("NOT_FOUND", "target board not found", 404)
        board_key = board.board_key
        target_keys = [t.board_key for t in targets if t is not None]
    info = st.sessions.create(SessionType(body.type), body.camera_ids, board_key, p.name, body.notes, target_keys)
    if body.capture_metadata:
        metas = await asyncio.gather(*(_safe_meta(st, c) for c in body.camera_ids))
        info.camera_metadata = {c: md for c, md in zip(body.camera_ids, metas) if md}
        info.sync = {c: {"reference_locked": md.get("reference_locked"), "timecode_source": md.get("timecode_source")} for c, md in info.camera_metadata.items()}
        locks = [v.get("reference_locked") for v in info.sync.values()]
        info.synced = bool(locks) and len(locks) == len(body.camera_ids) and all(locks)
        st.sessions.save(info)
    with st.db.session() as s:
        row = m.Session(id=info.id, type=body.type, board_id=body.board_id, operator_id=p.id, notes=body.notes,
                        synced=info.synced, target_board_ids=body.target_board_ids or None)
        for c in body.camera_ids:
            md = info.camera_metadata.get(c) or {}
            row.cameras.append(m.SessionCamera(camera_id=c, resolution=md.get("resolution"), metadata_json=md or None,
                                               fps=float(md["frame_rate"]) if md.get("frame_rate") else None))
        s.add(row)
        s.flush()
        repo.audit(s, p.id, "session_created", "session", info.id, None, {"type": body.type, "cameras": body.camera_ids})
        return _session_dict(s, row, st)


async def _safe_meta(st: AppState, cam: str) -> Dict[str, Any]:
    try:
        return await _client(st, cam).session_metadata()
    except Exception:  # noqa: BLE001 - an offline camera just has no metadata
        return {}


def _get_session(s: Any, sid: str) -> m.Session:
    row = s.get(m.Session, sid)
    if row is None:
        raise repo.DomainError("NOT_FOUND", f"session {sid} not found", 404)
    return row


@router.get("/api/sessions/{sid}")
def session_detail(sid: str, st: AppState = Depends(get_state), _p: Principal = Depends(require("viewer"))) -> Dict[str, Any]:
    with st.db.session() as s:
        return _session_dict(s, _get_session(s, sid), st)


SESSION_JOBS = ("import", "take_import", "take_fetch", "extract", "detect")


def _not_busy(st: AppState, sid: str) -> None:
    """One import / fetch / extract / detect per session at a time: two would write the same files."""
    with st.db.session() as s:
        for j in s.scalars(select(m.Job).where(m.Job.state.in_(["queued", "running"]), m.Job.type.in_(SESSION_JOBS))):
            if (j.params or {}).get("session_id") == sid:
                raise repo.DomainError(
                    "SESSION_BUSY", f"{j.type} job {j.id} is already {j.state} for {sid}: wait for it or cancel it", 409,
                    {"job_id": j.id})


@router.delete("/api/sessions/{sid}")
def delete_session(sid: str, st: AppState = Depends(get_state), p: Principal = Depends(require("admin"))) -> Dict[str, Any]:
    """Delete a session: its database rows and its folder (frames, clips, detections).

    Refused while a job works on it, and for a session a calibration profile or a movement
    check was made from: those records must keep pointing at their inputs (spec 5)."""
    import shutil

    _not_busy(st, sid)
    with st.db.session() as s:
        row = _get_session(s, sid)
        used = [pr.rig_version for pr in s.scalars(select(m.Profile)) if sid in (pr.sessions or [])]
        if used:
            raise repo.DomainError("SESSION_IN_USE", f"{sid} is an input of calibration {', '.join(used)}: it is kept as its record", 409,
                                   {"profiles": used})
        if s.scalars(select(m.Verification).where(m.Verification.session_id == sid)).first() is not None:
            raise repo.DomainError("SESSION_IN_USE", f"{sid} holds a movement verification: it is kept as its record", 409)
        before = {"type": row.type, "status": row.status, "notes": row.notes, "cameras": [c.camera_id for c in row.cameras]}
        s.delete(row)
        repo.audit(s, p.id, "session_delete", "sessions", sid, before, None)
    folder = st.sessions.path(sid)
    left: List[str] = []
    if folder.exists():
        shutil.rmtree(folder, onerror=lambda fn, path, exc: left.append(str(path)))
    return {"deleted": sid, "files_left": left[:20]}


@router.post("/api/sessions/{sid}/import")
def import_files(sid: str, body: ImportBody, st: AppState = Depends(get_state), p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    """FR-07: file a folder of images or clips under the session (job)."""
    with st.db.session() as s:
        _get_session(s, sid)
    _not_busy(st, sid)
    return st.runner.submit("import", {"session_id": sid, **body.model_dump()}, p.id)


@router.post("/api/sessions/{sid}/import-take")
def import_take_files(sid: str, body: TakeImportBody, st: AppState = Depends(get_state),
                      p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    """Find one take's clips in a folder (any layout), file them under the session and extract
    frames matched by the clocks VRCS measured for that take (job)."""
    with st.db.session() as s:
        _get_session(s, sid)
    _not_busy(st, sid)
    return st.runner.submit("take_import", {"session_id": sid, **body.model_dump()}, p.id)


@router.post("/api/sessions/{sid}/fetch-take")
def fetch_take(sid: str, body: TakeFetchBody, st: AppState = Depends(get_state),
               p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    """Download one take's clips from the cameras over the network and extract matched frames (job)."""
    with st.db.session() as s:
        _get_session(s, sid)
    _not_busy(st, sid)
    return st.runner.submit("take_fetch", {"session_id": sid, **body.model_dump()}, p.id)


@router.post("/api/sessions/{sid}/upload")
async def upload_files(
    sid: str,
    camera_id: str = Form(...),
    files: List[UploadFile] = File(...),
    st: AppState = Depends(get_state),
    p: Principal = Depends(require("operator")),
) -> Dict[str, Any]:
    """Upload images or clips for one camera from the browser (small sets; use import for whole cards)."""
    info = st.sessions.load(sid)
    if camera_id not in info.cameras:
        raise repo.DomainError("BAD_CAMERAS", f"{camera_id} is not in session {sid}")
    sp = st.sessions.path(sid)
    nxt = max([f for f, _ in st.sessions.frames(sid, camera_id)], default=0) + 1
    saved = 0
    for uf in sorted(files, key=lambda f: f.filename or ""):
        ext = Path(uf.filename or "").suffix.lower()
        if ext in IMAGE_EXT:
            dest = sp / "frames" / camera_id / f"{nxt:06d}{ext}"
            nxt += 1
        elif ext in VIDEO_EXT:
            dest = sp / "raw" / camera_id / Path(uf.filename or "clip").name
        else:
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(dest, "wb") as f:
            shutil.copyfileobj(uf.file, f)
        saved += 1
    with st.db.session() as s:
        row = _get_session(s, sid)
        for sc in row.cameras:
            sc.frames_total = len(st.sessions.frames(sid, sc.camera_id))
        repo.audit(s, p.id, "files_uploaded", "session", sid, None, {"camera_id": camera_id, "files": saved})
    return {"session_id": sid, "camera_id": camera_id, "saved": saved}


@router.post("/api/sessions/{sid}/extract")
def extract(sid: str, body: ExtractBody, st: AppState = Depends(get_state), p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    """FR-08: extract frames by interval, or by a frame list shared across cameras (job)."""
    with st.db.session() as s:
        _get_session(s, sid)
    _not_busy(st, sid)
    return st.runner.submit("extract", {"session_id": sid, **body.model_dump(exclude_none=True)}, p.id)


@router.post("/api/sessions/{sid}/detect")
def detect(sid: str, body: DetectBody, st: AppState = Depends(get_state), p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    """FR-11, FR-09: ChArUco detection and quality checks (job)."""
    with st.db.session() as s:
        _get_session(s, sid)
    _not_busy(st, sid)
    return st.runner.submit("detect", {"session_id": sid, **body.model_dump(exclude_none=True)}, p.id)


@router.get("/api/sessions/{sid}/qc")
def qc_review(sid: str, st: AppState = Depends(get_state), _p: Principal = Depends(require("viewer"))) -> Dict[str, Any]:
    """Kept and rejected frames with reasons; coverage heat maps (FR-13)."""
    info = st.sessions.load(sid)
    sp = st.sessions.path(sid)
    summary = {}
    if (sp / "qc" / "summary.json").exists():
        summary = json.loads((sp / "qc" / "summary.json").read_text(encoding="utf-8"))
    cams = {}
    for c in info.cameras:
        qp = st.sessions.qc_path(sid, c)
        cams[c] = {"rows": qcmod.read_csv(qp) if qp.exists() else [], **(summary.get(c) or {})}
    return {"session_id": sid, "cameras": cams}


@router.patch("/api/sessions/{sid}/qc")
def qc_override(sid: str, body: QCPatch, st: AppState = Depends(get_state), p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    """Force-keep or reject frames; every override is logged."""
    path = st.sessions.overrides_path(sid)
    ov = qcmod.load_overrides(path)
    cam = ov.setdefault(body.camera_id, {})
    for f in body.frames:
        if body.decision == "auto":
            cam.pop(f, None)
        else:
            cam[f] = body.decision
    atomic_write_json(path, {c: {str(k): v for k, v in d.items()} for c, d in ov.items()})
    qp = st.sessions.qc_path(sid, body.camera_id)
    if qp.exists():
        rows = qcmod.read_csv(qp)
        q = qcmod.CameraQC(body.camera_id, [])
        for r in rows:
            o = cam.get(r["frame"])
            auto_kept = not r["reasons"]
            q.rows.append(qcmod.QCRow(frame=r["frame"], kept=(o == "keep") if o else auto_kept, reasons=r["reasons"],
                                      n_corners=r["n_corners"], blur=r["blur"], clipped=r["clipped"], tilt_deg=r["tilt_deg"], override=o))
        qcmod.write_csv(q, qp)
    with st.db.session() as s:
        row = _get_session(s, sid)
        for sc in row.cameras:
            if sc.camera_id == body.camera_id and qp.exists():
                sc.frames_kept = sum(1 for r in qcmod.read_csv(qp) if r["kept"])
        repo.audit(s, p.id, "qc_override", "session", sid, None, body.model_dump())
    return {"session_id": sid, "camera_id": body.camera_id, "overrides": {str(k): v for k, v in cam.items()}}


@router.get("/api/sessions/{sid}/frames")
def frame_index(sid: str, st: AppState = Depends(get_state), _p: Principal = Depends(require("viewer"))) -> Dict[str, Any]:
    """Frame numbers per camera, and the session frames every camera has (for the frame-match view)."""
    with st.db.session() as s:
        row = _get_session(s, sid)
        cams = sorted(c.camera_id for c in row.cameras)
    per = {c: [f for f, _ in st.sessions.frames(sid, c)] for c in cams}
    sets = [set(v) for v in per.values() if v]
    common = sorted(set.intersection(*sets)) if sets else []
    corners: Dict[str, Dict[int, int]] = {}
    for c in cams:
        dp = st.sessions.detections_path(sid, c)
        if dp.exists():
            corners[c] = {d.frame: len(d) for d in CameraDetections.load(dp).detections}
    return {"cameras": cams, "frames": per, "common": common, "all": sorted(set().union(*sets)) if sets else [],
            "corners": corners}


@router.get("/api/sessions/{sid}/frames/{cam}/{frame}.jpg")
def frame_thumbnail(sid: str, cam: str, frame: int, w: int = Query(480, le=2000), overlay: bool = True,
                    st: AppState = Depends(get_state), _p: Principal = Depends(require("viewer"))) -> Response:
    """Thumbnail for QC review, with detected corners drawn on it."""
    frames = dict(st.sessions.frames(sid, cam))
    if frame not in frames:
        raise repo.DomainError("NOT_FOUND", "frame not found", 404)
    img = cv2.imread(str(frames[frame]), cv2.IMREAD_COLOR)
    if img is None:
        raise repo.DomainError("NOT_FOUND", "frame unreadable", 404)
    scale = w / img.shape[1]
    small = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    dp = st.sessions.detections_path(sid, cam)
    if overlay and dp.exists():
        d = CameraDetections.load(dp).by_frame().get(frame)
        if d is not None:
            for uv in d.corners * scale:
                cv2.circle(small, (int(round(uv[0])), int(round(uv[1]))), 2, (0, 200, 255), -1)
    ok, buf = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 80])
    return Response(buf.tobytes(), media_type="image/jpeg", headers={"Cache-Control": "max-age=300"})

