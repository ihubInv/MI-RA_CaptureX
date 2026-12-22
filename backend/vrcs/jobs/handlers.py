"""Job handlers: thin wrappers that load inputs, call the engine and store results.

The engine (vrcs.calibration, vrcs.monitoring) never imports this module.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

import numpy as np
from .. import __version__
from ..acquisition import clip_sync
from ..acquisition import frame_extract as fx
from ..acquisition import qc as qcmod
from ..acquisition.sessions import SessionInfo, SessionStore, SessionType, atomic_write_json, import_folder
from ..calibration.charuco import BoardSpec, CameraDetections, Detection, detect_files
from ..calibration.extrinsic import calibrate_extrinsics, check_selective_consistency
from ..calibration.intrinsic import CalibrationError, calibrate_intrinsics, coverage_heatmap
from ..calibration.world_frame import T_world_board_from_pose
from ..config import git_commit
from ..db import models as m
from ..db import repository as repo
from ..monitoring.movement import TargetObservation, alert_text, verify
from ..monitoring.thresholds import Status, thresholds_for
from ..profiles.document import dist_dict
from .runner import JobContext, handler


def _store(ctx: JobContext) -> SessionStore:
    return SessionStore(ctx.root)


def _manifest(ctx: JobContext, session_id: str, kind: str, inputs: Mapping[str, Any], extra: Optional[Mapping[str, Any]] = None) -> None:
    """job_manifest.json: inputs, parameters and git commit, so any result can be traced and rerun (spec 5)."""
    p = _store(ctx).path(session_id) / "job_manifest.json"
    prev: List[Any] = []
    if p.exists():
        try:
            prev = json.loads(p.read_text(encoding="utf-8"))
            prev = prev if isinstance(prev, list) else [prev]
        except ValueError:
            prev = []
    prev.append({
        "job_id": ctx.job_id, "kind": kind, "params": ctx.params, "inputs": dict(inputs),
        "git_commit": git_commit(), "software": f"vrcs {__version__}", "settings": ctx.cfg.get("calibration"),
        **dict(extra or {}),
    })
    atomic_write_json(p, prev)


def _session_board(ctx: JobContext, session_id: str) -> tuple:
    with ctx.db.session() as s:
        row = s.get(m.Session, session_id)
        if row is None:
            raise repo.DomainError("NOT_FOUND", f"session {session_id} not found", 404)
        board = repo.board_spec(s.get(m.Board, row.board_id))  # type: ignore[arg-type]
        targets = []
        for bid in row.target_board_ids or []:
            b = s.get(m.Board, bid)
            if b is not None:
                targets.append(repo.board_spec(b))
        return row.type, board, targets


def _set_status(ctx: JobContext, session_id: str, status: str) -> None:
    with ctx.db.session() as s:
        row = s.get(m.Session, session_id)
        if row is not None:
            row.status = status


# -- acquisition ------------------------------------------------------------------
@handler("import")
def job_import(ctx: JobContext) -> Dict[str, Any]:
    sid = ctx.params["session_id"]
    src = Path(ctx.params["source"])
    if not src.is_dir():
        raise repo.DomainError("BAD_SOURCE", f"{src} is not a folder the server can read")
    ctx.log(f"importing from {src}")
    counts = import_folder(
        _store(ctx), sid, src, link=bool(ctx.params.get("link")), progress=lambda f: ctx.progress(f, "import")
    )
    _set_status(ctx, sid, "imported")
    _sync_session_counts(ctx, sid)
    return {"session_id": sid, "counts": counts}


@handler("extract")
def job_extract(ctx: JobContext) -> Dict[str, Any]:
    """FR-08: frames shared across cameras, matched frame for frame (spec 6).

    Clips are aligned automatically: by their start timecode when the cameras
    shared one timecode source, otherwise by a flash every camera saw, otherwise
    not at all (then only still-board frames are valid).
    """
    sid = ctx.params["session_id"]
    st = _store(ctx)
    info = st.load(sid)
    every = int(ctx.params.get("every", 10))
    frame_list = ctx.params.get("frames")
    start_tcs = ctx.params.get("start_timecodes") or None
    fps = ctx.params.get("fps")
    method = str(ctx.params.get("sync") or "auto")
    raw = {c: st.raw_clips(sid, c) for c in info.cameras}
    take_cams = _take_cameras(ctx, ctx.params.get("take_id"))
    if take_cams is not None:
        raw = {c: v for c, v in raw.items() if c in take_cams}  # only the cameras of that take
    clips = {c: _clip_of_take(ctx, v, c, ctx.params.get("take_id")) for c, v in raw.items() if v}
    if not clips:
        raise repo.DomainError("NO_CLIPS", "no clips under raw/ for this session; import first")
    if method == "auto" and (info.type == SessionType.INTRINSIC or len(clips) == 1):
        method = "none"  # one camera at a time: nothing to match
    ctx.progress(0.0, "sync", f"matching clips ({method})")
    take, clocks = _take_clocks(ctx, clips, start_tcs, ctx.params.get("take_id"))
    if take is not None:
        ctx.log(f"take {take['take_id']}: clocks measured for {len(clocks)} cameras")
    try:
        al = clip_sync.align_clips(clips, method, info.camera_metadata, start_tcs, fps, ctx.cfg.get("sync"),
                                   progress=lambda f, c: ctx.progress(0.3 * f, "sync", f"looking for the flash: {c}"),
                                   clocks=clocks or None, take_id=take["take_id"] if take else None,
                                   take_start_timecodes={c: (v or {}).get("start_timecode")
                                                         for c, v in ((take or {}).get("clips") or {}).items()})
    except clip_sync.SyncError as e:
        raise repo.DomainError(e.code, e.message, 422, e.details)
    except fx.ExtractError as e:
        raise repo.DomainError("EXTRACT_FAILED", str(e), 422)
    for note in al.notes:
        ctx.log(note)
    ctx.log(f"clips matched by {al.method}: {al.common_frames} common frames; offsets "
            + ", ".join(f"{c} {o:+d}" for c, o in sorted(al.offsets.items())))
    if al.method == "clock":
        ctx.log(al.to_dict()["accuracy"])
    session_frames = list(frame_list) if frame_list is not None else list(range(0, al.common_frames, max(1, every)))
    out: Dict[str, Any] = {}
    n = len(clips)
    for k, (cam, clip) in enumerate(sorted(clips.items())):
        ctx.check_cancel()
        ci = fx.probe(clip)
        offset = int(al.offsets.get(cam, 0))
        session_of = {al.clip_frame(cam, f): f for f in session_frames}
        written = fx.extract(clip, st.path(sid) / "frames" / cam, list(session_of), name_offset=offset,
                             progress=lambda f, k=k, cam=cam: ctx.progress(0.3 + 0.7 * (k + f) / n, "extract", cam),
                             session_of=session_of)
        out[cam] = {"clip": clip.name, "frames": len(written), "offset": offset, "resolution": [ci.width, ci.height], "fps": ci.fps}
        ctx.log(f"{cam}: {len(written)} frames from {clip.name} (clip frame = session frame {offset:+d})")
    info.alignment = al.to_dict()
    info.synced = al.synced
    st.save(info)
    with ctx.db.session() as s:
        row = s.get(m.Session, sid)
        if row is not None:
            row.status = "extracted"
            row.synced = info.synced
            for sc in row.cameras:
                if sc.camera_id in out:
                    sc.resolution = out[sc.camera_id]["resolution"]
                    sc.fps = out[sc.camera_id]["fps"]
    _sync_session_counts(ctx, sid)
    _manifest(ctx, sid, "extract", {c: v["clip"] for c, v in out.items()})
    return {"session_id": sid, "cameras": out, "synced": info.synced, "alignment": info.alignment}


def _take_cameras(ctx: JobContext, take_id: Optional[str]) -> Optional[set]:
    """Cameras whose clip the take recorded; None when no take is given (or it is unknown)."""
    if not take_id:
        return None
    from ..acquisition.takes import TakeStore

    try:
        return set((TakeStore(ctx.root).load(take_id).get("clips") or {}))
    except (FileNotFoundError, ValueError):
        return None


def _clip_of_take(ctx: JobContext, files: List[Path], cam: str, take_id: Optional[str]) -> Path:
    """The camera's clip under raw/: the one recorded in ``take_id`` when given, else the first."""
    if take_id:
        from ..acquisition.takes import TakeStore, clip_matches

        try:
            name = ((TakeStore(ctx.root).load(take_id).get("clips") or {}).get(cam) or {}).get("name")
        except (FileNotFoundError, ValueError):
            name = None
        for f in files:
            if clip_matches(f.name, name):
                return f
    return files[0]


@handler("take_import")
def job_take_import(ctx: JobContext) -> Dict[str, Any]:
    """Find a take's clips in a folder (any layout), file them under the session, then extract
    frames matched by the clocks measured for that take."""
    from ..acquisition.take_import import import_take, scan_folder
    from ..acquisition.takes import TakeStore

    sid = ctx.params["session_id"]
    take_id = str(ctx.params["take_id"])
    src = Path(str(ctx.params["source"]).strip().strip('"'))
    if not src.is_dir():
        raise repo.DomainError("BAD_SOURCE", f"{src} is not a folder the server can read")
    try:
        take = TakeStore(ctx.root).load(take_id)
    except (FileNotFoundError, ValueError):
        raise repo.DomainError("NOT_FOUND", f"take {take_id} not found", 404)
    ctx.progress(0.0, "scan", f"looking for the clips of {take_id} in {src}")
    scan = scan_folder(src, [take], take_id, progress=lambda f: ctx.progress(0.1 * f, "scan"))
    if not scan["takes"]:
        raise repo.DomainError("NO_CLIPS", f"no clip of {take_id} found in {src}")
    ts = scan["takes"][0]
    if not ts["ready"]:
        raise repo.DomainError("NO_CLIPS", f"{take_id}: only BRAW files found ({ts['braw_only']} cameras); "
                               "render them in DaVinci Resolve keeping the source file names, then import the renders")
    res = import_take(_store(ctx), sid, ts, link=bool(ctx.params.get("link")),
                      progress=lambda f: ctx.progress(0.1 + 0.9 * f, "copy"))
    for cam, why in sorted(res["skipped"].items()):
        ctx.log(f"{cam}: skipped, {why}")
    ctx.log(f"{take_id}: {len(res['imported'])} clips filed under raw/")
    _set_status(ctx, sid, "imported")
    _sync_session_counts(ctx, sid)
    _manifest(ctx, sid, "take_import", {"source": str(src), "take_id": take_id, "files": res["imported"]})
    if not ctx.params.get("extract", True):
        return {"session_id": sid, "import": res}
    ctx.params.update({"take_id": take_id, "sync": ctx.params.get("sync") or "auto"})
    out = job_extract(ctx)
    return {**out, "import": res}


@handler("take_fetch")
def job_take_fetch(ctx: JobContext) -> Dict[str, Any]:
    """Download a take's clips from the cameras over the network (their web file manager), then
    extract frames matched by the take's clocks. kind=proxy: the cameras' H.264 proxies, filed
    under raw/ and extracted; kind=braw: the original BRAW to <data_root>/footage/<take>/ for Resolve."""
    import threading
    from concurrent.futures import ThreadPoolExecutor, wait

    from ..acquisition.takes import TakeStore
    from ..camera import file_manager as fm
    from ..config import load_inventory

    sid = ctx.params["session_id"]
    take_id = str(ctx.params["take_id"])
    kind = str(ctx.params.get("kind") or "proxy")
    if kind not in ("proxy", "braw"):
        raise repo.DomainError("BAD_KIND", f"kind must be proxy or braw, not {kind!r}")
    store = TakeStore(ctx.root)
    try:
        take = store.load(take_id)
    except (FileNotFoundError, ValueError):
        raise repo.DomainError("NOT_FOUND", f"take {take_id} not found", 404)
    if take.get("stopped_at") is None:
        raise repo.DomainError("TAKE_OPEN", f"{take_id} is still recording: stop it before fetching", 409)
    st = _store(ctx)
    info = st.load(sid)
    clips = take.get("clips") or {}
    if store.open_take(list(clips)) is not None:
        raise repo.DomainError("RECORDING", "cameras of this take are recording: reading their drives now "
                               "could drop frames. Fetch after Stop.", 409)
    inv = load_inventory()
    cams = [c for c in sorted(clips) if c in info.cameras]
    for c in sorted(set(clips) - set(cams)):
        ctx.log(f"{c}: not in this session, skipped")
    if not cams:
        raise repo.DomainError("NO_CLIPS", f"no camera of {take_id} is in this session")

    ctx.progress(0.0, "locate", f"looking for the clips of {take_id} on {len(cams)} cameras")

    def where(cam: str) -> Optional[Dict[str, Any]]:
        try:
            return fm.locate(fm.root_url(inv.get(cam).base_url), str(clips[cam].get("name") or ""))[kind]
        except (fm.FileManagerError, KeyError):
            return None

    with ThreadPoolExecutor(max_workers=16) as ex:
        found = dict(zip(cams, ex.map(where, cams)))
    missing = [c for c, f in found.items() if f is None]
    for c in missing:
        ctx.log(f"{c}: {kind} of {clips[c].get('name')} not found on the camera")
    todo = {c: f for c, f in found.items() if f is not None}
    if not todo:
        raise repo.DomainError("NO_CLIPS", f"no {kind} of {take_id} found on the cameras "
                               + ("(proxy recording off?)" if kind == "proxy" else ""))
    footage = ctx.root / "footage" / take_id
    dests = {c: (st.path(sid) / "raw" / c / f["name"]) if kind == "proxy" else (footage / c / f["name"])
             for c, f in todo.items()}
    total = sum(int(f.get("size") or 0) for f in todo.values()) or 1
    done = {"bytes": 0}
    lock = threading.Lock()

    def add(n: int) -> None:
        with lock:
            done["bytes"] += n

    def get(cam: str) -> int:
        f = todo[cam]
        return fm.download(f["url"], dests[cam], f.get("size"), add, cancelled=ctx.cancelled)

    ctx.log(f"downloading {len(todo)} {kind} files, {total / 1e9:.2f} GB")
    errors: Dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=4) as ex:  # the PC's gigabit link is the limit, not the cameras
        futs = {ex.submit(get, c): c for c in todo}
        pending = set(futs)
        while pending:
            _, pending = wait(pending, timeout=0.5)
            span = 0.9 if (kind == "proxy" and ctx.params.get("extract", True)) else 1.0
            ctx.progress(span * done["bytes"] / total, "download", f"{done['bytes'] / 1e6:.0f} of {total / 1e6:.0f} MB")
    ctx.check_cancel()  # a partial download stays as .part and resumes next time
    for fut, cam in futs.items():
        if fut.exception() is not None:
            errors[cam] = str(fut.exception())
            ctx.log(f"{cam}: {errors[cam]}")
    fetched = {c: dests[c].name for c in todo if c not in errors}
    ctx.log(f"{take_id}: {len(fetched)} of {len(cams)} cameras fetched")
    if not fetched:
        raise repo.DomainError("FETCH_FAILED", "no file could be downloaded: " + "; ".join(errors.values()))
    _manifest(ctx, sid, "take_fetch", {"take_id": take_id, "kind": kind, "files": fetched})
    res = {"take_id": take_id, "kind": kind, "fetched": fetched, "missing": missing, "errors": errors}
    if kind == "braw":
        res["folder"] = str(footage)
        ctx.log(f"BRAW saved in {footage}: render it in Resolve (source names kept), then use Take import on that folder")
        return {"session_id": sid, "fetch": res}
    _set_status(ctx, sid, "imported")
    _sync_session_counts(ctx, sid)
    if not ctx.params.get("extract", True):
        return {"session_id": sid, "fetch": res}
    ctx.params.update({"take_id": take_id, "sync": ctx.params.get("sync") or "auto"})
    out = job_extract(ctx)
    return {**out, "fetch": res}


def _take_clocks(ctx: JobContext, clips: Dict[str, Path], start_tcs: Optional[Dict[str, str]],
                 take_id: Optional[str]) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    """The take these clips were recorded in, and each camera's clock model from it (software sync)."""
    from ..acquisition.takes import TakeStore, find_take
    from ..camera.clock_sync import ClockReading, fit_model

    store = TakeStore(ctx.root)
    if take_id:
        try:
            take: Optional[Dict[str, Any]] = store.load(take_id)
        except (FileNotFoundError, ValueError):
            raise repo.DomainError("NOT_FOUND", f"take {take_id} not found", 404)
    else:
        file_tcs = start_tcs or {c: clip_sync.read_start_timecode(p) for c, p in clips.items()}
        take = find_take(store.list(), clips, file_tcs)
    if take is None:
        return None, {}
    clocks: Dict[str, Any] = {}
    for cam in clips:
        readings = [ClockReading.from_dict(v[cam]) for v in (take.get("clocks") or {}).values() if cam in v]
        model = fit_model(readings)
        if model is not None:
            clocks[cam] = model
    return take, clocks


@handler("detect")
def job_detect(ctx: JobContext) -> Dict[str, Any]:
    """FR-11 + FR-09: detect corners, save detections, run QC with operator overrides."""
    sid = ctx.params["session_id"]
    st = _store(ctx)
    info = st.load(sid)
    stype, board, targets = _session_board(ctx, sid)
    cams = ctx.params.get("camera_ids") or info.cameras
    cfg_cal = ctx.cfg["calibration"]
    overrides = qcmod.load_overrides(st.overrides_path(sid))
    boards: List[Optional[BoardSpec]] = [None] if stype != "verification" or not targets else list(targets)
    out: Dict[str, Any] = {}
    total = len(cams) * len(boards)
    k = 0
    for cam in cams:
        frames = st.frames(sid, cam)
        for b in boards:
            spec = b or board
            tkey = b.board_id if b is not None else None
            dets = detect_files(
                cam, [(f, str(p)) for f, p in frames], spec, int(cfg_cal["min_corners"]), float(cfg_cal["detect_downscale"]),
                progress=lambda f, k=k: ctx.progress((k + f) / max(total, 1), "detect", cam),
            )
            dets.save(st.detections_path(sid, cam, tkey))
            k += 1
            if tkey is not None:
                out.setdefault(cam, {"targets": {}})["targets"][tkey] = len(dets.detections)
                continue
            q = qcmod.run_qc(cam, frames, dets.by_frame(), spec, cfg=ctx.cfg["acquisition"],
                             min_corners=int(cfg_cal["min_corners"]), overrides=overrides.get(cam))
            qcmod.write_csv(q, st.qc_path(sid, cam))
            heat = coverage_heatmap([d for d in dets.detections if d.frame in set(q.kept_frames)], dets.image_size) if dets.image_size[0] else None
            out[cam] = {**q.summary(), "image_size": list(dets.image_size), "coverage": heat.tolist() if heat is not None else None}
            ctx.log(f"{cam}: {len(dets.detections)}/{len(frames)} frames with the board, {len(q.kept_frames)} kept")
    (st.path(sid) / "qc" / "summary.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    _set_status(ctx, sid, "detected")
    _sync_session_counts(ctx, sid)
    _manifest(ctx, sid, "detect", {"board": board.to_dict(), "targets": [t.board_id for t in targets]})
    return {"session_id": sid, "cameras": out}


def _sync_session_counts(ctx: JobContext, sid: str) -> None:
    st = _store(ctx)
    with ctx.db.session() as s:
        row = s.get(m.Session, sid)
        if row is None:
            return
        for sc in row.cameras:
            sc.frames_total = len(st.frames(sid, sc.camera_id))
            qp = st.qc_path(sid, sc.camera_id)
            if qp.exists():
                sc.frames_kept = sum(1 for r in qcmod.read_csv(qp) if r["kept"])


def kept_detections(st: SessionStore, sid: str, cam: str, target: Optional[str] = None) -> CameraDetections:
    """Detections restricted to QC-kept frames (all frames when QC has not run)."""
    dets = CameraDetections.load(st.detections_path(sid, cam, target))
    qp = st.qc_path(sid, cam)
    if target is None and qp.exists():
        keep = {r["frame"] for r in qcmod.read_csv(qp) if r["kept"]}
        dets.detections = [d for d in dets.detections if d.frame in keep]
    return dets


def _lens_at_capture(info: SessionInfo, cam: str) -> Dict[str, Any]:
    return dict((info.camera_metadata.get(cam) or {}).get("lens") or {})


# -- calibration --------------------------------------------------------------------
@handler("intrinsic_calibration")
def job_intrinsic(ctx: JobContext) -> Dict[str, Any]:
    """FR-12: K and distortion per camera, saved as a draft intrinsic profile (FR-19)."""
    sid = ctx.params["session_id"]
    st = _store(ctx)
    info = st.load(sid)
    _stype, board, _ = _session_board(ctx, sid)
    model = ctx.params.get("model") or ctx.cfg["calibration"]["dist_model"]
    cams = ctx.params.get("camera_ids") or info.cameras
    results, entries, errors = {}, [], {}
    for i, cam in enumerate(cams):
        ctx.progress(i / len(cams), "intrinsic", cam, force=True)
        try:
            dets = kept_detections(st, sid, cam)
            r = calibrate_intrinsics(dets.detections, board, dets.image_size, model=model,
                                     outlier_factor=float(ctx.cfg["calibration"]["outlier_factor"]))
        except (CalibrationError, FileNotFoundError) as e:
            errors[cam] = getattr(e, "message", str(e))
            ctx.log(f"{cam}: {errors[cam]}")
            continue
        intr = r.intrinsics
        results[cam] = {"rms_px": intr.rms_px, "fx": intr.fx, "fy": intr.fy, "n_views": intr.n_views,
                        "dropped_frames": r.dropped_frames, "std": intr.std_intrinsics}
        entries.append({
            "camera_id": cam, "K": intr.K.tolist(), "dist": dist_dict(model, intr.dist), "rms_px": intr.rms_px,
            "resolution": list(intr.image_size), "std_intrinsics": intr.std_intrinsics, "n_obs": intr.n_views,
            "lens": _lens_at_capture(info, cam),
        })
        ctx.log(f"{cam}: RMS {intr.rms_px:.3f} px over {intr.n_views} views (dropped {len(r.dropped_frames)})")
    if not entries:
        raise CalibrationError("NO_RESULT", "no camera could be calibrated", {"errors": errors})
    with ctx.db.session() as s:
        row = s.get(m.Session, sid)
        p = repo.create_profile(
            s, "intrinsic", entries, [sid], row.board_id if row else None, ctx.user_id, git_commit(), f"vrcs {__version__}",
            {"model": model, **ctx.cfg["calibration"]},
            {"mean_reproj_px": float(np.mean([e["rms_px"] for e in entries]))},
            {"job_id": ctx.job_id, "errors": errors},
        )
        pid, ver = p.id, p.rig_version
        if row is not None:
            row.status = "calibrated"
    _manifest(ctx, sid, "intrinsic_calibration", {"cameras": cams}, {"profile_id": pid})
    return {"profile_id": pid, "version": ver, "cameras": results, "errors": errors}


@handler("extrinsic_calibration")
def job_extrinsic(ctx: JobContext) -> Dict[str, Any]:
    """FR-14..FR-17, FR-24: rig poses, bundle adjustment, world frame; new draft rig profile."""
    sid = ctx.params["session_id"]
    wr_sid = ctx.params.get("world_ref_session_id")
    fixed_ids = list(ctx.params.get("fixed_camera_ids") or [])
    st = _store(ctx)
    info = st.load(sid)
    _t, board, _ = _session_board(ctx, sid)
    cams = info.cameras
    if ctx.params.get("camera_ids"):
        wanted = set(ctx.params["camera_ids"])
        unknown = sorted(wanted - set(cams))
        if unknown:
            raise CalibrationError("BAD_CAMERAS", f"{', '.join(unknown)} not in session {sid}", {"cameras": unknown})
        cams = [c for c in cams if c in wanted]
        if len(cams) < 2:
            raise CalibrationError("BAD_CAMERAS", "extrinsic calibration needs at least two cameras")

    with ctx.db.session() as s:
        intr_map = repo.resolve_intrinsics(s, cams, ctx.params.get("intrinsics_profile_id"))
        active = repo.active_profile(s)
        base_cams = {c.camera_id: c for c in active.cameras} if active else {}
        base_T = {c: repo.T_of(base_cams[c]) for c in base_cams}
        base_rms = {c: base_cams[c].rms_px for c in base_cams}
        base_entries = {c.camera_id: _entry_from_row(c) for c in (active.cameras if active else [])}
        active_id = active.id if active else None
    missing = [c for c in cams if c not in intr_map]
    if missing:
        raise CalibrationError("NO_INTRINSICS", f"no intrinsics for {', '.join(missing)}; run intrinsic calibration first", {"cameras": missing})
    intrinsics = {c: intr_map[c][0] for c in cams}

    dets = {c: kept_detections(st, sid, c).detections for c in cams}
    wr_dets = None
    wr_board: Optional[BoardSpec] = None
    wr_pose: Optional[Dict[str, List[float]]] = None
    T_world_wrboard = None
    if wr_sid and not fixed_ids:
        wr_info = st.load(wr_sid)
        wr_dets = {c: CameraDetections.load(st.detections_path(wr_sid, c)).detections for c in wr_info.cameras
                   if c in cams and st.detections_path(wr_sid, c).exists()}
        wr_board = _session_board(ctx, wr_sid)[1]
        pose = ctx.params.get("world_ref_pose") or (ctx.cfg.get("world") or {}).get("reference_board_pose") or {}
        wr_pose = {"position_m": [float(v) for v in pose.get("position_m", (0, 0, 0))],
                   "rotation_deg": [float(v) for v in pose.get("rotation_deg", (0, 0, 0))]}
        T_world_wrboard = T_world_board_from_pose(wr_board, wr_pose["position_m"], wr_pose["rotation_deg"])
        ctx.log(f"world reference {wr_board.board_id} at {wr_pose['position_m']} m, rotation {wr_pose['rotation_deg']} deg")
    fixed_T = None
    if fixed_ids:
        if active is None:
            raise CalibrationError("NO_BASELINE", "selective recalibration needs an approved baseline")
        fixed_T = {c: base_T[c] for c in fixed_ids if base_T.get(c) is not None}

    cal = ctx.cfg["calibration"]

    def on_progress(e: Dict[str, Any]) -> None:
        msg = _fmt_progress(e)
        ctx.progress(float(e.get("progress", 0.0)), e.get("stage"), msg)
        if e.get("stage") != "bundle_adjustment":
            ctx.log(msg)

    res = calibrate_extrinsics(
        dets, intrinsics, board, world_ref_detections=wr_dets, world_ref_board=wr_board,
        world_ref_T_world_board=T_world_wrboard, fixed_T_cam_world=fixed_T,
        refine_intrinsics=bool(ctx.params.get("refine_intrinsics")), min_corners=int(cal["min_corners"]),
        huber_px=float(cal["huber_px"]), max_nfev=int(cal["ba_max_nfev"]),
        progress=on_progress,
        pose_graph=bool(ctx.params["pose_graph"] if ctx.params.get("pose_graph") is not None else cal.get("pose_graph", True)),
    )
    entries: Dict[str, Dict[str, Any]] = dict(base_entries) if fixed_ids else {}
    for c, e in res.cameras.items():
        if fixed_ids and c in fixed_ids:
            continue  # stable cameras keep their baseline rows exactly
        intr = e.intrinsics
        entries[c] = {
            "camera_id": c, "K": intr.K.tolist(), "dist": dist_dict(intr.model, intr.dist),
            "R": e.R.tolist(), "t": e.t.tolist(), "center_mm": (e.center_m * 1000).tolist(),
            "rms_px": e.rms_px, "p95_px": e.p95_px, "n_obs": e.n_obs, "resolution": list(intr.image_size),
            "std_intrinsics": intr.std_intrinsics, "lens": _lens_at_capture(info, c),
            "intrinsics_source_profile": None if ctx.params.get("refine_intrinsics") else intr_map[c][1],
        }
    consistency = check_selective_consistency(res, base_rms) if fixed_ids else {}
    extra = {
        "job_id": ctx.job_id,
        "graph": res.graph.to_dict(),
        "world_defined_by": res.world_defined_by,
        "world_ref_rms_px": res.world_ref_rms_px,
        "ba": {"seconds": res.ba.seconds, "nfev": res.ba.nfev, "initial_mean_px": res.ba.initial_mean_px, "n_params": res.ba.n_params, "n_residuals": res.ba.n_residuals},
        "board_positions": {str(f): T.tolist() for f, T in list(res.T_world_board.items())[:400]},
        "consistency": {**res.consistency, **consistency},
        "selective": fixed_ids,
        "pose_graph": res.pose_graph,
    }
    if res.world_ref_T_world_board is not None and wr_board is not None:
        sx, sy = wr_board.squares_x * wr_board.square_m, wr_board.squares_y * wr_board.square_m
        outline = np.array([[0, 0, 0], [sx, 0, 0], [sx, sy, 0], [0, sy, 0]], float)
        Tw = res.world_ref_T_world_board
        extra["world_reference"] = {
            "board_id": wr_board.board_id, "session_id": wr_sid, **(wr_pose or {}),
            "T_world_board": Tw.tolist(),
            "outline_world_m": (outline @ Tw[:3, :3].T + Tw[:3, 3]).tolist(),
            "seen_by": sorted(res.world_ref_T_cam_board),
        }
    if board.is_chessboard:
        extra["checkerboard"] = {"board_id": board.board_id, "inner_corners": list(board.inner_corners), "square_mm": board.square_mm}
    sessions = [sid] + ([wr_sid] if wr_sid else [])
    with ctx.db.session() as s:
        row = s.get(m.Session, sid)
        p = repo.create_profile(
            s, "rig", list(entries.values()), sessions, row.board_id if row else None, ctx.user_id, git_commit(), f"vrcs {__version__}",
            {"refine_intrinsics": bool(ctx.params.get("refine_intrinsics")), "fixed_camera_ids": fixed_ids, **cal},
            {"mean_reproj_px": res.mean_px, "p95_reproj_px": res.p95_px}, extra,
        )
        pid, ver = p.id, p.rig_version
        if row is not None:
            row.status = "calibrated"
    _manifest(ctx, sid, "extrinsic_calibration", {"world_ref_session_id": wr_sid, "intrinsics": {c: intr_map[c][1] for c in cams}}, {"profile_id": pid})
    ctx.log(f"draft rig profile v{ver}: mean {res.mean_px:.3f} px, p95 {res.p95_px:.3f} px")
    return {"profile_id": pid, "rig_version": ver, "mean_px": res.mean_px, "p95_px": res.p95_px,
            "graph": res.graph.to_dict(), "consistency": extra["consistency"], "baseline_profile_id": active_id}


def _entry_from_row(c: m.CameraCalibration) -> Dict[str, Any]:
    return {k: getattr(c, k) for k in ("camera_id", "K", "dist", "R", "t", "center_mm", "rms_px", "p95_px", "n_obs", "resolution", "lens", "std_intrinsics", "intrinsics_source_profile")}


def _fmt_progress(e: Mapping[str, Any]) -> str:
    keys = ("reference", "unknowns", "evaluations", "mean_px")
    bits = [f"{k} {e[k]:.3g}" if isinstance(e.get(k), float) else f"{k} {e[k]}" for k in keys if k in e]
    return f"{e.get('stage')}: " + ", ".join(bits) if bits else str(e.get("stage"))


# -- monitoring -----------------------------------------------------------------------
@handler("verify")
def job_verify(ctx: JobContext) -> Dict[str, Any]:
    """FR-21..FR-25: movement check of every camera against the active baseline."""
    sid = ctx.params["session_id"]
    st = _store(ctx)
    info = st.load(sid)
    _stype, board, targets = _session_board(ctx, sid)
    mon = ctx.cfg["monitoring"]
    with ctx.db.session() as s:
        active = repo.active_profile(s)
        if active is None:
            raise CalibrationError("NO_BASELINE", "no approved baseline profile to compare against")
        baseline = repo.baseline_cameras(active)
        base_id, base_ver = active.id, active.rig_version
        ref = repo.reference_targets(s, base_id)
        status = repo.latest_status(s)
    target_boards = targets or [board]
    observations = []
    for b in target_boards:
        key = b.board_id if targets else None
        dets: Dict[str, List[Detection]] = {}
        for cam in info.cameras:
            p = st.detections_path(sid, cam, key)
            if p.exists():
                dets[cam] = CameraDetections.load(p).detections
        exp = None
        if ref and b.board_id in ref and ref[b.board_id].get("T_world_target") is not None:
            exp = np.asarray(ref[b.board_id]["T_world_target"])
        observations.append(TargetObservation(b.board_id, b, dets, exp))
    offline = [c for c in baseline if (status.get(c) or {}).get("state") == "offline"]
    lens_now = {c: {"focus_normalised": v.get("focus"), "zoom_mm": v.get("zoom")} for c, v in status.items()}
    ctx.progress(0.3, "verify", force=True)
    th = {c: thresholds_for(c, mon) for c in baseline}
    r = verify(baseline, observations, th, lens_now=lens_now, offline=offline,
               optics_tolerance=mon["optics_tolerance"], reproj_jump_factor=float(mon["reproj_jump_factor"]),
               min_corners=int(ctx.cfg["calibration"]["min_corners"]),
               misplaced_min_fraction=float(mon["target_misplaced_min_fraction"]),
               max_observation_px=float(mon["max_observation_px"]) if mon.get("max_observation_px") else None)
    summary = r.summary()
    alerts = []
    with ctx.db.session() as s:
        v = m.Verification(session_id=sid, baseline_profile_id=base_id, target_misplaced=r.target_misplaced,
                           is_reference=ref is None, summary=repo.to_jsonable(summary), created_by=ctx.user_id)
        s.add(v)
        s.flush()
        for cam, mv in r.cameras.items():
            d = mv.to_dict()
            detail = {k: d[k] for k in ("reproj_px", "n_frames", "n_targets", "consensus_inlier", "center_now_m")}
            # Full re-solved pose in the baseline world frame, for the spatial update (vrcs.spatial).
            detail["T_cam_world_current"] = None if mv.T_cam_world_current is None else np.asarray(mv.T_cam_world_current).tolist()
            s.add(m.MovementResult(verification_id=v.id, camera_id=cam, d_trans_mm=mv.d_trans_mm, d_rot_deg=mv.d_rot_deg,
                                   d_reproj_px=mv.d_reproj_px, status=mv.status.value, action=mv.action.value,
                                   reasons=mv.reasons, detail=detail))
            a = alert_text(mv, base_ver)
            if a and not (r.target_misplaced and mv.status != Status.MOVED and mv.status != Status.OPTICS_CHANGED):
                row = repo.create_alert(s, a["severity"], "verification", a["text"], cam, v.id)
                alerts.append({**a, "id": row.id, "verification_id": v.id})
        if r.target_misplaced:
            row = repo.create_alert(s, "medium", "verification", r.rig_message, None, v.id)
            alerts.append({"type": "alert", "severity": "medium", "camera_id": None, "text": r.rig_message, "id": row.id, "verification_id": v.id})
        vid = v.id
    for a in alerts:
        ctx.hub.publish(a)
    ctx.hub.publish({"type": "verification", "verification_id": vid, "summary": repo.to_jsonable(summary)})
    _manifest(ctx, sid, "verify", {"baseline_profile_id": base_id, "targets": [b.board_id for b in target_boards]}, {"verification_id": vid})
    return {"verification_id": vid, "baseline_version": base_ver, **repo.to_jsonable(summary)}
