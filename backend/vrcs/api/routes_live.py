"""Live view of every camera in the dashboard (Live page).

Cameras push a 1080p preview over RTMP to MediaMTX on the workstation; the
browser plays each one over WebRTC straight from MediaMTX. See
camera/livestream.py for what the camera firmware allows.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

from fastapi import APIRouter, Depends
from fastapi.concurrency import run_in_threadpool

from ..acquisition.live_capture import CaptureConfig, LiveCapture
from ..camera import livestream as ls
from ..db import models as m
from ..config import REPO_ROOT, settings
from ..db import repository as repo
from .auth import Principal, require
from .routes_cameras import _client
from .schemas import AutoBody, CaptureStartBody, LiveBody, SnapBody
from .state import AppState, get_state

log = logging.getLogger("vrcs.live")
router = APIRouter(prefix="/api/live", tags=["live"])


def live_cfg(st: AppState) -> Dict[str, Any]:
    cfg = dict(settings().get("live") or {})
    cfg["server_ip"] = cfg.get("server_ip") or (st.inventory.network or {}).get("workstation_ip") or "127.0.0.1"
    return cfg


def _path(p: str) -> Path:
    q = Path(p)
    return q if q.is_absolute() else REPO_ROOT / q


async def ensure_mediamtx(cfg: Dict[str, Any], root: Path) -> Dict[str, Any]:
    """Start MediaMTX if its API does not answer. It is left running when VRCS stops,
    so cameras that are streaming keep a receiver (they cannot be restarted remotely)."""
    state = await ls.mediamtx_state(cfg["mediamtx_api"])
    if state["running"]:
        return state
    exe, conf = _path(cfg["mediamtx_exe"]), _path(cfg["mediamtx_config"])
    if not exe.exists():
        state["error"] = f"MediaMTX not found at {exe}"
        return state
    logs = root / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    out = open(logs / "mediamtx.log", "ab")  # noqa: SIM115 - handed to the child process
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    args = [str(exe)] + ([str(conf)] if conf.exists() else [])
    subprocess.Popen(args, cwd=str(exe.parent), stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                     creationflags=flags, close_fds=True, start_new_session=(os.name != "nt"))
    log.info("started MediaMTX: %s", " ".join(args))
    for _ in range(20):
        await asyncio.sleep(0.25)
        state = await ls.mediamtx_state(cfg["mediamtx_api"])
        if state["running"]:
            break
    return state


def _check_ids(st: AppState, ids: List[str]) -> None:
    known = {c.id for c in st.inventory.cameras}
    bad = [c for c in ids if c not in known]
    if bad or not ids:
        raise repo.DomainError("NOT_FOUND", f"unknown or no cameras: {', '.join(bad) or '(none)'}", 404)


@router.get("")
async def live_overview(st: AppState = Depends(get_state), _p: Principal = Depends(require("viewer"))) -> Dict[str, Any]:
    """Every camera's stream state and where its picture is on MediaMTX."""
    cfg = live_cfg(st)
    cams = st.inventory.cameras
    mtx, statuses = await asyncio.gather(ls.mediamtx_state(cfg["mediamtx_api"]),
                                         ls.gather_status([_client(st, c.id) for c in cams]))
    out = []
    for c, s in zip(cams, statuses):
        out.append({**s, "ip": c.ip, "mount_label": c.mount_label, **ls.camera_view(c.id, c.ip, mtx)})
    return {
        "config": {"server_ip": cfg["server_ip"], "webrtc_port": cfg["webrtc_port"], "hls_port": cfg["hls_port"],
                   "rtmp_port": cfg["rtmp_port"]},
        "mediamtx": {"running": mtx["running"], "error": mtx["error"], "paths": len(mtx["paths"])},
        "cameras": out,
    }


@router.post("/start")
async def live_start(body: LiveBody, st: AppState = Depends(get_state), p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    """Point the chosen cameras at VRCS and start their preview streams."""
    _check_ids(st, body.camera_ids)
    cfg = live_cfg(st)
    mtx = await ensure_mediamtx(cfg, st.root) if cfg.get("autostart_mediamtx", True) else await ls.mediamtx_state(cfg["mediamtx_api"])
    if not mtx["running"]:
        raise repo.DomainError("MEDIAMTX_DOWN", "The live-view receiver (MediaMTX) is not running: "
                               + (mtx.get("error") or "start tools/mediamtx/mediamtx.exe"), 503)
    results = await asyncio.gather(*(ls.start(_client(st, c), cfg["server_ip"], int(cfg["rtmp_port"])) for c in body.camera_ids))
    with st.db.session() as s:
        repo.audit(s, p.id, "live_start", "cameras", f"{len(body.camera_ids)} cameras", None,
                   {"camera_ids": body.camera_ids, "results": [{k: r.get(k) for k in ("camera_id", "ok", "message")} for r in results]})
    return {"results": results}


@router.post("/stop")
async def live_stop(body: LiveBody, st: AppState = Depends(get_state), p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    """Ask the chosen cameras to stop streaming (the firmware may refuse: then stop on the camera)."""
    _check_ids(st, body.camera_ids)
    results = await asyncio.gather(*(ls.stop(_client(st, c)) for c in body.camera_ids))
    with st.db.session() as s:
        repo.audit(s, p.id, "live_stop", "cameras", f"{len(body.camera_ids)} cameras", None,
                   {"camera_ids": body.camera_ids, "results": [{k: r.get(k) for k in ("camera_id", "ok", "message")} for r in results]})
    return {"results": results}


@router.post("/receiver")
async def start_receiver(st: AppState = Depends(get_state), _p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    """Start MediaMTX now if it is not running."""
    mtx = await ensure_mediamtx(live_cfg(st), st.root)
    return {"running": mtx["running"], "error": mtx["error"]}


# -- calibration capture from the live streams ---------------------------------------------
def _capture(st: AppState) -> LiveCapture:
    if st.live_capture is None:
        st.live_capture = LiveCapture(st.sessions)
    return st.live_capture  # type: ignore[no-any-return]


def _sync_counts(st: AppState, sid: str) -> None:
    """Keep the session's per-camera frame counts and resolution in the database in step with the snapshots."""
    with st.db.session() as s:
        row = s.get(m.Session, sid)
        if row is None:
            return
        for sc in row.cameras:
            sc.frames_total = len(st.sessions.frames(sid, sc.camera_id))
        if row.status in (None, "created"):
            row.status = "captured"


async def _auto_loop(st: AppState) -> None:
    cap = _capture(st)
    while cap.state is not None:
        try:
            cap.tick()
            if cap.auto_ready():
                need = cap.state.cfg.min_cameras_with_board if cap.state else 1
                r = await run_in_threadpool(cap.snap, True, need)
                if r.get("ok") and cap.state is not None:
                    _sync_counts(st, cap.state.session_id)
                    st.hub.publish({"type": "live_snap", "frame": r["frame"], "boards": r["boards"]})
        except Exception:  # noqa: BLE001 - keep capturing
            log.exception("auto capture")
        await asyncio.sleep(0.2)


@router.post("/capture/start")
async def capture_start(body: CaptureStartBody, st: AppState = Depends(get_state),
                        p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    """Start reading the live streams of a session's cameras for calibration snapshots."""
    with st.db.session() as s:
        row = s.get(m.Session, body.session_id)
        if row is None:
            raise repo.DomainError("NOT_FOUND", f"session {body.session_id} not found", 404)
        board = repo.board_spec(s.get(m.Board, row.board_id))  # type: ignore[arg-type]
        cams = body.camera_ids or [c.camera_id for c in row.cameras]
    cfg = live_cfg(st)
    mtx = await ls.mediamtx_state(cfg["mediamtx_api"])
    if not mtx["running"]:
        raise repo.DomainError("MEDIAMTX_DOWN", "The live-view receiver is not running: start live view first", 503)
    urls, missing = {}, []
    for cid in cams:
        v = ls.camera_view(cid, st.inventory.get(cid).ip, mtx)
        if v["online"] and v["path"]:
            urls[cid] = f"rtmp://127.0.0.1:{cfg['rtmp_port']}/{v['path']}"
        else:
            missing.append(cid)
    if not urls:
        raise repo.DomainError("NO_LIVE_CAMERAS", "None of the session's cameras is live: start live view first", 409)
    info = st.sessions.load(body.session_id)
    for cid in urls:
        md = info.camera_metadata.setdefault(cid, {})
        md.update({"source": "live stream", "resolution": [1920, 1080]})
    st.sessions.save(info)
    with st.db.session() as s:
        row = s.get(m.Session, body.session_id)
        for sc in row.cameras if row is not None else []:
            if sc.camera_id in urls:
                sc.resolution = [1920, 1080]
    cap = _capture(st)
    cap.start(body.session_id, urls, board, CaptureConfig.from_dict(settings().get("live_capture")))
    if st.live_task is None or st.live_task.done():
        st.live_task = asyncio.create_task(_auto_loop(st))
    with st.db.session() as s:
        repo.audit(s, p.id, "live_capture_start", "session", body.session_id, None, {"cameras": sorted(urls), "missing": missing})
    return {"cameras": sorted(urls), "missing": missing, **cap.status()}


@router.get("/capture")
def capture_status(st: AppState = Depends(get_state), _p: Principal = Depends(require("viewer"))) -> Dict[str, Any]:
    return _capture(st).status()


@router.post("/capture/stop")
def capture_stop(st: AppState = Depends(get_state), _p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    _capture(st).stop()
    return {"active": False}


@router.post("/capture/snap")
async def capture_snap(body: SnapBody, st: AppState = Depends(get_state), _p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    """Take one matched snapshot from every live camera into the session."""
    cap = _capture(st)
    if cap.state is None:
        raise repo.DomainError("NO_CAPTURE", "start a live capture first", 409)
    r = await run_in_threadpool(cap.snap, body.require_still, 0)
    if r.get("ok") and cap.state is not None:
        _sync_counts(st, cap.state.session_id)
        r = {k: v for k, v in r.items() if k != "cameras"} | {
            "cameras": {c: {k: v for k, v in x.items() if k != "arrived"} for c, x in r["cameras"].items()}}
    return r


@router.post("/capture/auto")
def capture_auto(body: AutoBody, st: AppState = Depends(get_state), _p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    """Auto capture: a snapshot every time the board is held still in a new position."""
    cap = _capture(st)
    if cap.state is None:
        raise repo.DomainError("NO_CAPTURE", "start a live capture first", 409)
    cap.state.auto = body.on
    cap.state.moved_since_snap = True
    return cap.status()


@router.post("/capture/flash-sync")
async def capture_flash_sync(st: AppState = Depends(get_state), _p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    """Measure each stream's delay from one flash fired in the last 10 s."""
    cap = _capture(st)
    if cap.state is None:
        raise repo.DomainError("NO_CAPTURE", "start a live capture first", 409)
    try:
        return await run_in_threadpool(cap.flash_sync)
    except RuntimeError as e:
        raise repo.DomainError("FLASH_NOT_FOUND", str(e), 422)


@router.get("/capture/log/{sid}")
def capture_log(sid: str, st: AppState = Depends(get_state), _p: Principal = Depends(require("viewer"))) -> List[Dict[str, Any]]:
    """Every snapshot of a session: per camera match error, corners found."""
    out = []
    for e in _capture(st)._log(sid):
        out.append({k: v for k, v in e.items() if k != "cameras"} | {
            "cameras": {c: {k: v for k, v in x.items() if k in ("corners", "match_ms")} for c, x in e["cameras"].items()}})
    return out
