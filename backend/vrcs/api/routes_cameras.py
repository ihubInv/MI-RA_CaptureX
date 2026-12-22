"""Cameras: inventory, live status, recording and clips (spec 11; FR-01..FR-05)."""

from __future__ import annotations

import asyncio
import datetime as dt
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select

from ..acquisition import record_timing
from ..acquisition.take_import import scan_folder
from ..acquisition.takes import TakeStore
from ..camera import clock_sync
from ..camera.blackmagic_api import BlackmagicCamera, CameraAPIError, NotSupported, record_many
from ..camera.sync_check import evaluate as evaluate_sync
from ..config import settings
from ..db import models as m
from ..db import repository as repo
from .auth import Principal, require
from .schemas import CameraPatch, ClipDownloadBody, RecordBody, TakeScanBody
from .state import AppState, get_state

router = APIRouter(prefix="/api/cameras", tags=["cameras"])
sync_router = APIRouter(tags=["sync"])


def _client(st: AppState, cam_id: str) -> BlackmagicCamera:
    if st.poller is not None and cam_id in st.poller.cameras:
        return st.poller.client(cam_id)
    cfg = st.inventory.get(cam_id)
    return BlackmagicCamera(cam_id, cfg.ip, float(settings()["polling"]["timeout_s"]), base_url=cfg.base_url)


def _camera_or_404(s: Any, cam_id: str) -> m.Camera:
    c = s.get(m.Camera, cam_id)
    if c is None:
        raise repo.DomainError("NOT_FOUND", f"camera {cam_id} not found", 404)
    return c


@router.get("")
def list_cameras(st: AppState = Depends(get_state), _p: Principal = Depends(require("viewer"))) -> List[Dict[str, Any]]:
    """Inventory with the latest status and latest movement check."""
    with st.db.session() as s:
        status = repo.latest_status(s)
        moves = repo.latest_movement(s)
        out = []
        for c in s.scalars(select(m.Camera).where(m.Camera.active.is_(True)).order_by(m.Camera.id)):
            out.append({**repo.camera_dict(c), "status": status.get(c.id), "movement": moves.get(c.id)})
        return out


@router.get("/{cam_id}")
def camera_detail(cam_id: str, st: AppState = Depends(get_state), _p: Principal = Depends(require("viewer"))) -> Dict[str, Any]:
    """Detail, status history and calibration history."""
    with st.db.session() as s:
        c = _camera_or_404(s, cam_id)
        cals = []
        q = (
            select(m.CameraCalibration, m.Profile)
            .join(m.Profile, m.CameraCalibration.profile_id == m.Profile.id)
            .where(m.CameraCalibration.camera_id == cam_id)
            .order_by(m.Profile.created_at.desc())
        )
        for cc, p in s.execute(q):
            cals.append({
                "profile_id": p.id, "kind": p.kind, "version": p.rig_version, "status": p.status,
                "created_at": p.created_at.isoformat() if p.created_at else None,
                "K": cc.K, "dist": cc.dist, "center_mm": cc.center_mm, "rms_px": cc.rms_px, "p95_px": cc.p95_px, "n_obs": cc.n_obs,
            })
        moves = []
        q2 = (
            select(m.MovementResult, m.Verification)
            .join(m.Verification, m.MovementResult.verification_id == m.Verification.id)
            .where(m.MovementResult.camera_id == cam_id)
            .order_by(m.Verification.ts.desc())
            .limit(200)
        )
        for r, v in s.execute(q2):
            moves.append({"verification_id": v.id, "ts": v.ts.isoformat(), "status": r.status, "action": r.action,
                          "d_trans_mm": r.d_trans_mm, "d_rot_deg": r.d_rot_deg, "reasons": r.reasons})
        return {
            **repo.camera_dict(c),
            "status_history": repo.status_history(s, cam_id, 360),
            "calibrations": cals,
            "movement_history": moves,
        }


@router.patch("/{cam_id}")
def patch_camera(cam_id: str, body: CameraPatch, st: AppState = Depends(get_state), p: Principal = Depends(require("admin"))) -> Dict[str, Any]:
    """Edit IP, lens or mount label (logged). Keep cameras.yaml in step: it is re-synced on restart."""
    with st.db.session() as s:
        c = _camera_or_404(s, cam_id)
        before = repo.camera_dict(c)
        for k, v in body.model_dump(exclude_none=True).items():
            setattr(c, k, v)
        after = repo.camera_dict(c)
        action = "camera_body_swap" if before["serial"] and before["serial"] != after["serial"] else "camera_updated"
        repo.audit(s, p.id, action, "camera", cam_id, before, after)
        return after


@router.post("/refresh")
async def refresh(st: AppState = Depends(get_state), _p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    """Poll every camera now."""
    if st.poller is None:
        raise repo.DomainError("NO_POLLER", "camera polling is disabled on this server", 409)
    out = await st.poller.poll_all()
    return {"polled": len(out), "states": {c: v.state.value for c, v in out.items()}}


@router.post("/record")
async def record(body: RecordBody, st: AppState = Depends(get_state), p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    """FR-04: start or stop recording on the chosen cameras at once; each camera's answer time is logged."""
    unknown = [c for c in body.camera_ids if c not in {x.id for x in st.inventory.cameras}]
    if unknown:
        raise repo.DomainError("NOT_FOUND", f"unknown cameras {', '.join(unknown)}", 404)
    sync = None
    if body.recording:
        # Spec 6: check frame-level sync before starting a multi-camera take.
        sync = await sync_report(st, body.camera_ids)
        blocked = settings()["sync"].get("block_unsynced_record", True) and not sync["ok_to_record"]
        if blocked and not body.force:
            raise repo.DomainError(
                "SYNC_NOT_READY",
                "Cameras are not frame-synchronised: " + "; ".join(sync["summary"]) + ". Fix sync, or record anyway (force) "
                "for a still-board take and align the clips afterwards with a flash.",
                409,
                {"sync": sync},
            )
    cfg_sync = settings()["sync"]
    soft = bool(cfg_sync.get("software_sync", True))
    stream: Optional[Dict[str, Any]] = None
    if body.recording and len(body.camera_ids) > 1 and cfg_sync.get("uniform_stream_state", True):
        # Streaming and non-streaming cameras start ~150 ms and stop 0.3-0.5 s apart
        # (acquisition/record_timing.py), so every camera gets the same stream state first.
        stream = await _uniform_streams(st, body.camera_ids)
        if stream["mixed"] and not body.force:
            raise repo.DomainError(
                "STREAM_STATE_MIXED",
                "Live stream could not be started on " + ", ".join(stream["still_idle"]) + ". Cameras that stream and "
                "cameras that do not start and stop recording at different times (up to half a second). Start their "
                "live view (Live page) and press Record again, or record anyway (force).",
                409,
                {"stream": stream},
            )
    takes = TakeStore(st.root)
    take: Optional[Dict[str, Any]] = None
    secs = float(cfg_sync.get("clock_measure_seconds", 1.0))
    before_ids: Dict[str, set] = {}
    if not body.recording and soft:
        take = takes.open_take(body.camera_ids)
        if take is not None:
            # Clips already on each drive, so the new one can be told apart after the stop.
            before_ids = await _clip_ids(st, take["camera_ids"])
    fps = (sync or {}).get("fps") if body.recording else None
    start_readings: Dict[str, Any] = {}
    if body.recording and soft and fps:
        # Timecode runs free, so the start reading is taken just before the start, while the
        # cameras are idle: in the first second of a recording they answer unevenly (+-40 ms).
        start_readings = await clock_sync.measure_rig([_client(st, c) for c in body.camera_ids], float(fps), secs)
    stop_wait = 0.0
    if (not body.recording and take is not None and cfg_sync.get("align_stop", True)
            and (take.get("stream") or {}).get("mode") == "streaming" and take.get("record_sent_at")):
        # Streaming cameras end their clip on a whole second of clip time: send Stop where that
        # second is the same for every camera (acquisition/record_timing.py).
        stop_wait = record_timing.stop_wait_s(float(take["record_sent_at"]), time.time())
        await asyncio.sleep(stop_wait)
    results = await record_many([_client(st, c) for c in body.camera_ids], body.recording, body.clip_name)
    sent_at = min((r["requested_at"] for r in results), default=time.time())
    if body.recording and soft:
        ok_ids = [r["camera_id"] for r in results if r["ok"]]
        if fps and ok_ids:
            readings = {c: start_readings[c] for c in ok_ids if c in start_readings}
            take = {
                "take_id": takes.new_id(),
                "camera_ids": ok_ids,
                "clip_name": body.clip_name,
                "fps": float(fps),
                "started_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                "stopped_at": None,
                "operator": p.name,
                "sync_state": (sync or {}).get("state"),
                "clocks": {"start": {c: r.to_dict() for c, r in readings.items()}},
                "clips": {},
                "record_sent_at": sent_at,
                "stream": stream,
            }
            take["clock_summary"] = clock_sync.rig_summary(readings)
            takes.save(take)
    elif take is not None:
        take["stopped_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        take["clips"] = await _last_clips(st, take["camera_ids"], before_ids)
        # Timecode runs free, so the stop reading is taken once the cameras have stopped and
        # closed their clips: a camera that is writing to its drive answers slowly (about
        # +-16 ms on the rig while recording, +-50 ms while closing the file, +-0.5 ms idle).
        ids = [c for c in take["camera_ids"] if c in body.camera_ids]
        readings = await clock_sync.measure_rig([_client(st, c) for c in ids], float(take["fps"]), secs)
        take["clocks"]["stop"] = {c: r.to_dict() for c, r in readings.items()}
        take["clock_summary_stop"] = clock_sync.rig_summary(readings)
        take["stop_sent_at"] = sent_at
        take["stop_wait_ms"] = round(stop_wait * 1000.0, 1)
        take["alignment"] = record_timing.alignment(take)
        takes.save(take)
    with st.db.session() as s:
        target = body.camera_ids[0] if len(body.camera_ids) == 1 else f"{len(body.camera_ids)} cameras"
        repo.audit(s, p.id, "record_start" if body.recording else "record_stop", "cameras", target, None,
                   {"camera_ids": body.camera_ids, "clip_name": body.clip_name, "results": results,
                    "forced_unsynced": bool(sync and not sync["ok_to_record"]),
                    "sync_state": sync["state"] if sync else None,
                    "take_id": take["take_id"] if take else None})
    if st.poller is not None:
        st.poller.poll_now()
    spread = [r["offset_ms"] for r in results if r["ok"]]
    return {"results": results, "spread_ms": (max(spread) - min(spread)) if spread else None,
            "sync": sync, "take": _take_brief(take)}


def _take_brief(take: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if take is None:
        return None
    brief = {k: take.get(k) for k in ("take_id", "camera_ids", "fps", "started_at", "stopped_at", "clock_summary",
                                      "clock_summary_stop", "stream", "stop_wait_ms")}
    brief["clips"] = take.get("clips") or {}
    # Older takes were saved before the start/end check existed: work it out from their clocks.
    brief["alignment"] = take.get("alignment") or (record_timing.alignment(take) if take.get("stopped_at") else None)
    return brief


async def _uniform_streams(st: AppState, camera_ids: List[str], wait_s: float = 25.0) -> Dict[str, Any]:
    """Give every camera the same live-stream state before Record.

    The firmware refuses to stop a stream over the API, so when some cameras stream and some do not,
    the idle ones are started (towards CaptureX's own receiver) and waited for.
    """
    from ..camera import livestream as ls
    from . import routes_live

    stat = await asyncio.gather(*(ls.status(_client(st, c)) for c in camera_ids))
    states = {s["camera_id"]: s.get("status") for s in stat}
    streaming = [c for c in camera_ids if states.get(c) in ls.ACTIVE_STATES]
    out: Dict[str, Any] = {"mode": "streaming" if streaming else "idle", "started": [], "still_idle": [],
                           "mixed": False, "states": states}
    if not streaming or len(streaming) == len(camera_ids):
        return out
    idle = [c for c in camera_ids if c not in streaming]
    cfg = routes_live.live_cfg(st)
    try:
        mtx = await routes_live.ensure_mediamtx(cfg, st.root) if cfg.get("autostart_mediamtx", True) \
            else await ls.mediamtx_state(cfg["mediamtx_api"])
    except Exception as e:  # noqa: BLE001 - reported as cameras still idle
        mtx = {"running": False, "error": str(e)}
    if mtx.get("running"):
        res = await asyncio.gather(*(ls.start(_client(st, c), cfg["server_ip"], int(cfg["rtmp_port"])) for c in idle))
        out["started"] = [r["camera_id"] for r in res if r.get("ok")]
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            now = await asyncio.gather(*(ls.status(_client(st, c)) for c in idle))
            states.update({s["camera_id"]: s.get("status") for s in now})
            if all(states.get(c) == "Streaming" for c in idle):
                break
            await asyncio.sleep(1.0)
    out["still_idle"] = [c for c in idle if states.get(c) not in ls.ACTIVE_STATES]
    out["mixed"] = bool(out["still_idle"])
    return out


async def _clip_ids(st: AppState, camera_ids: List[str]) -> Dict[str, set]:
    """The clip ids on each camera's drive; a camera that cannot be read is left out."""

    async def one(cid: str) -> Optional[set]:
        try:
            return {k.get("clipUniqueId") for k in await _client(st, cid).clips()}
        except CameraAPIError:
            return None

    got = await asyncio.gather(*(one(c) for c in camera_ids))
    return {c: g for c, g in zip(camera_ids, got) if g is not None}


async def _last_clips(st: AppState, camera_ids: List[str], before: Optional[Dict[str, set]] = None,
                      wait_s: float = 8.0, poll_s: float = 0.5) -> Dict[str, Any]:
    """Each camera's clip of this take (name and start timecode), read after stopping.

    A camera lists the new clip only once it has closed the file, a moment after the stop,
    so a camera whose clip ids were read before the stop is polled until a new id shows up.
    Without that list the newest id is taken (a drive can hold older clips with higher ids)."""
    before = before or {}

    async def one(cid: str) -> Optional[Dict[str, Any]]:
        known = before.get(cid)
        deadline = time.monotonic() + (wait_s if known is not None else 0.0)
        while True:
            try:
                clips = await _client(st, cid).clips()
            except CameraAPIError:
                clips = []
            fresh = [k for k in clips if known is None or k.get("clipUniqueId") not in known]
            if fresh or time.monotonic() >= deadline:
                break
            await asyncio.sleep(poll_s)
        if not fresh:
            return None
        c = max(fresh, key=lambda k: (k.get("clipUniqueId") or 0))
        return {"name": c.get("filePath") or c.get("name"), "start_timecode": c.get("startTimecode"),
                "frames": c.get("frameCount"), "clip_id": c.get("clipUniqueId")}

    got = await asyncio.gather(*(one(c) for c in camera_ids))
    return {c: g for c, g in zip(camera_ids, got) if g}


@sync_router.get("/api/takes")
def list_takes(st: AppState = Depends(get_state), _p: Principal = Depends(require("viewer"))) -> List[Dict[str, Any]]:
    """Recent takes with their clock measurements (software sync, spec 6)."""
    return [t for t in (_take_brief(x) for x in TakeStore(st.root).list(100)) if t]


@sync_router.get("/api/takes/{take_id}/remote")
def take_remote(take_id: str, st: AppState = Depends(get_state),
                _p: Principal = Depends(require("viewer"))) -> Dict[str, Any]:
    """Where each camera of a take keeps its clip and proxy now (camera web file manager); reads only."""
    from concurrent.futures import ThreadPoolExecutor

    from ..camera import file_manager as fm

    try:
        take = TakeStore(st.root).load(take_id)
    except (FileNotFoundError, ValueError):
        raise repo.DomainError("NOT_FOUND", f"take {take_id} not found", 404)
    clips = take.get("clips") or {}

    def one(cam: str) -> Dict[str, Any]:
        try:
            got = fm.locate(fm.root_url(st.inventory.get(cam).base_url), str(clips[cam].get("name") or ""), timeout=3.0)
            return {k: ({"name": v["name"], "size": v.get("size")} if v else None) for k, v in got.items()}
        except (fm.FileManagerError, KeyError) as e:
            return {"braw": None, "proxy": None, "error": str(e)}

    cams = sorted(clips)
    with ThreadPoolExecutor(max_workers=16) as ex:
        found = dict(zip(cams, ex.map(one, cams)))
    size = {k: sum(int((v.get(k) or {}).get("size") or 0) for v in found.values()) for k in ("braw", "proxy")}
    count = {k: sum(1 for v in found.values() if v.get(k)) for k in ("braw", "proxy")}
    return {"take_id": take_id, "recording": take.get("stopped_at") is None, "cameras": found,
            "bytes": size, "count": count}


@sync_router.post("/api/takes/scan")
def scan_takes(body: TakeScanBody, st: AppState = Depends(get_state),
               _p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    """Which takes' clips are in a folder (copied drives or renders, any layout); reads only."""
    takes = TakeStore(st.root)
    if body.take_id:
        try:
            listed = [takes.load(body.take_id)]
        except (FileNotFoundError, ValueError):
            raise repo.DomainError("NOT_FOUND", f"take {body.take_id} not found", 404)
    else:
        listed = takes.list(500)
    try:
        return scan_folder(Path(body.source.strip().strip('"')), listed, body.take_id)
    except FileNotFoundError:
        raise repo.DomainError("BAD_SOURCE", f"{body.source} is not a folder the server can read", 422)


async def sync_report(st: AppState, camera_ids: Optional[List[str]] = None) -> Dict[str, Any]:
    """Read lock, timecode, frame rate and shutter from every camera at once and judge them together."""
    ids = camera_ids or [c.id for c in st.inventory.cameras]
    probes = await asyncio.gather(*(_client(st, c).sync_probe() for c in ids))
    return evaluate_sync(probes, settings()["sync"]).to_dict()


@sync_router.get("/api/sync")
async def get_sync(camera_ids: Optional[str] = Query(None, description="Comma-separated; default all cameras"),
                   st: AppState = Depends(get_state), _p: Principal = Depends(require("viewer"))) -> Dict[str, Any]:
    """Frame-level sync status of the rig: genlock, shared timecode, frame rate and shutter (spec 6)."""
    ids = [c.strip() for c in camera_ids.split(",") if c.strip()] if camera_ids else None
    known = {c.id for c in st.inventory.cameras}
    if ids and any(c not in known for c in ids):
        raise repo.DomainError("NOT_FOUND", "unknown camera id", 404)
    return await sync_report(st, ids)


@router.get("/{cam_id}/clips")
async def clips(cam_id: str, st: AppState = Depends(get_state), _p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    """FR-05: clips on the camera's active disk."""
    try:
        return {"camera_id": cam_id, "clips": await _client(st, cam_id).clips()}
    except NotSupported as e:
        raise repo.DomainError("NOT_SUPPORTED", str(e), 501)
    except CameraAPIError as e:
        raise repo.DomainError("CAMERA_UNREACHABLE", str(e), 502)


@router.post("/{cam_id}/clips/download")
def download_clips(cam_id: str, body: ClipDownloadBody, _p: Principal = Depends(require("operator"))) -> Dict[str, Any]:
    """Not available yet: the Camera Control REST API has no media download endpoint.

    Copy the clips from the CFexpress card (or a network share) and use
    POST /api/sessions/{id}/import instead.
    """
    raise repo.DomainError(
        "CLIP_DOWNLOAD_UNAVAILABLE",
        "The camera's REST API (firmware docs in docs/camera_api) has no clip download endpoint. "
        "Pull the CFexpress card or use a network share, then import the folder into the session.",
        501,
        {"camera_id": cam_id, "session_id": body.session_id},
    )
