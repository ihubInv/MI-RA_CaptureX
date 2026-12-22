"""Background jobs for spatial sync (registered by ``vrcs.jobs.runner``).

spatial_update  draft rig profile from a movement check: moved cameras re-posed,
                every other camera unchanged. Never approved automatically.
spatial_check   frames of the reference targets from the live streams, then the
                standard ``detect`` and ``verify`` jobs, then (optionally) spatial_update.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict

from ..acquisition.sessions import SessionStore, SessionType
from ..calibration.intrinsic import CalibrationError
from ..camera import livestream as ls
from ..config import load_inventory
from ..db import models as m
from ..db import repository as repo
from ..jobs import handlers as core
from ..jobs.runner import JobContext, handler
from . import service
from .live_check import grab_all, rescale_detections


def _make_draft(ctx: JobContext, vid: int, camera_ids: Any = None, include_watch: bool = False,
                min_targets: Any = None) -> Dict[str, Any]:
    with ctx.db.session() as s:
        plan = service.plan_for_check(s, vid, ctx.cfg, camera_ids, include_watch,
                                      None if min_targets is None else int(min_targets))
        for c, why in plan.skipped.items():
            ctx.log(f"{c}: keeps its baseline pose: {why}")
        for why in plan.blocked:
            ctx.log(f"blocked: {why}")
        p = service.create_update_draft(s, vid, plan, ctx.user_id, ctx.job_id)
        pid, ver = p.id, p.rig_version
        text = (f"Draft v{ver} has updated poses for {', '.join(sorted(plan.updated))} "
                f"(check #{vid}); the other cameras are unchanged. Review and approve it to make it the baseline.")
        a = repo.create_alert(s, "low", "spatial", text, None, vid)
        alert = {"type": "alert", "severity": "low", "camera_id": None, "text": text, "id": a.id, "verification_id": vid}
    for c, u in sorted(plan.updated.items()):
        ctx.log(f"{c}: new pose ({u['d_trans_mm']:.1f} mm, {u['d_rot_deg']:.2f} deg from baseline, {u['reproj_px']:.2f} px)")
    ctx.hub.publish(alert)
    ctx.hub.publish({"type": "spatial_update", "profile_id": pid, "rig_version": ver, "verification_id": vid,
                     "updated": sorted(plan.updated)})
    return {"profile_id": pid, "rig_version": ver, "verification_id": vid, **plan.to_dict()}


@handler("spatial_update")
def job_spatial_update(ctx: JobContext) -> Dict[str, Any]:
    """New draft with the moved cameras' re-solved poses (spec: automatic coordinate update)."""
    vid = int(ctx.params["verification_id"])
    ctx.progress(0.2, "plan", force=True)
    return _make_draft(ctx, vid, ctx.params.get("camera_ids"), bool(ctx.params.get("include_watch")),
                       ctx.params.get("min_targets"))


def _sub(ctx: JobContext, params: Dict[str, Any]) -> JobContext:
    """Same job (progress, log, cancel), other parameters: runs a standard handler as a step."""
    return JobContext(ctx.job_id, ctx.db, ctx.hub, params, ctx.user_id, ctx.root, _log=ctx._log)


@handler("spatial_check")
def job_spatial_check(ctx: JobContext) -> Dict[str, Any]:
    """Live spatial check: grab, detect the fixed targets, verify every camera, optionally draft an update."""
    sp = ctx.cfg.get("spatial") or {}
    lc = sp.get("live_check") or {}
    with ctx.db.session() as s:
        active = repo.active_profile(s)
        if active is None:
            raise CalibrationError("NO_BASELINE", "approve a rig profile before running spatial checks")
        base_res = {c.camera_id: c.resolution for c in active.cameras}
        boards = service.reference_target_boards(s, active.id, list(lc.get("reference_targets") or []))
        if not boards:
            raise CalibrationError("NO_TARGETS", "no reference targets known: run one movement check with the fixed "
                                   "targets first, or list them in settings.yaml spatial.live_check.reference_targets")
        board_ids = [b.id for b in boards]
        target_keys = [b.board_key for b in boards]
    inv = load_inventory()
    known = {c.id for c in inv.cameras}
    cams = [c for c in (ctx.params.get("camera_ids") or sorted(base_res)) if c in known and c in base_res]
    live = ctx.cfg.get("live") or {}
    mtx = asyncio.run(ls.mediamtx_state(live.get("mediamtx_api", "http://127.0.0.1:9997")))
    if not mtx.get("running"):
        raise CalibrationError("MEDIAMTX_DOWN", "the live-view receiver is not running: start live view first")
    urls, offline = {}, []
    for c in cams:
        v = ls.camera_view(c, inv.get(c).ip, mtx)
        if v["online"] and v["path"]:
            urls[c] = f"rtmp://127.0.0.1:{live.get('rtmp_port', 1935)}/{v['path']}"
        else:
            offline.append(c)
    if not urls:
        raise CalibrationError("NO_LIVE_CAMERAS", "no camera is streaming: start live view first")

    st = SessionStore(ctx.root)
    info = st.create(SessionType.VERIFICATION, list(urls), target_keys[0], "spatial-check",
                     "spatial check from live streams", target_keys)
    with ctx.db.session() as s:
        row = m.Session(id=info.id, type="verification", board_id=board_ids[0], operator_id=ctx.user_id,
                        notes="spatial check from live streams", target_board_ids=board_ids)
        for c in urls:
            row.cameras.append(m.SessionCamera(camera_id=c, resolution=[1920, 1080]))
        s.add(row)
    sid = info.id
    ctx.log(f"session {sid}: grabbing {lc.get('frames', 5)} frames from {len(urls)} live stream(s)")
    ctx.progress(0.05, "grab", force=True)
    got = grab_all(urls, st.path(sid) / "frames", int(lc.get("frames", 5)), float(lc.get("fps", 2.0)), float(lc.get("timeout_s", 25)))
    failed = {c: err for c, (n, err) in got.items() if not n}
    for c, err in failed.items():
        ctx.log(f"{c}: {err}")
    if len(failed) == len(got):
        raise CalibrationError("GRAB_FAILED", "no frames could be read from the live streams", {"cameras": failed})
    ctx.check_cancel()

    core.job_detect(_sub(ctx, {"session_id": sid}))
    scale_errors: Dict[str, str] = {}
    for c in urls:
        size = base_res.get(c)
        if not size:
            continue
        for key in target_keys:
            err = rescale_detections(st.detections_path(sid, c, key), size)
            if err:
                scale_errors[c] = err
    for c, err in scale_errors.items():
        ctx.log(f"{c}: {err}")
    ctx.check_cancel()

    res = core.job_verify(_sub(ctx, {"session_id": sid}))
    vid = int(res["verification_id"])
    counts = res.get("counts") or {}
    out: Dict[str, Any] = {"session_id": sid, "verification_id": vid, "counts": counts, "rig_action": res.get("rig_action"),
                           "rig_message": res.get("rig_message"), "offline": offline, "grab_failed": failed,
                           "scale_errors": scale_errors, "draft": None}
    auto = ctx.params.get("auto_update")
    if auto is None:
        auto = bool((sp.get("watch") or {}).get("auto_draft", True))
    if auto and counts.get("moved"):
        try:
            out["draft"] = _make_draft(ctx, vid)
        except (repo.DomainError, CalibrationError) as e:
            ctx.log(f"no update draft: {e.message}")
            out["draft_error"] = {"code": e.code, "message": e.message}
    ctx.progress(1.0, "done", force=True)
    return out
