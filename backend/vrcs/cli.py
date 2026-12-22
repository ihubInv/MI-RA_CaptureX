"""Command line: ``python -m vrcs.cli <command>`` (or ``vrcs <command>`` once installed).

Database-backed commands run the same job handlers as the API, in-process:
  init-db, create-user, inventory-sync, session-create, import, extract, detect,
  calibrate-intrinsic, calibrate-extrinsic, approve, reject, verify, export, report, demo-run,
  spatial-rig, spatial-update, spatial-check

Engine only, no database (NFR-12):
  intrinsic-folder   calibrate one camera from a folder of board images
  demo-data          render a synthetic dataset
  simulator          run the PYXIS REST API simulator
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from sqlalchemy import select


def _db() -> Any:
    from .db.session import Database

    return Database()


def _user_id(db: Any, name: Optional[str], role: str) -> Optional[int]:
    from .db import models as m
    from .db.repository import ROLES

    if not name:
        return None
    with db.session() as s:
        u = s.scalar(select(m.User).where(m.User.name == name))
        if u is None:
            sys.exit(f"no user {name!r}; create one with: vrcs create-user {name} --role {role}")
        if ROLES.index(u.role) < ROLES.index(role):
            sys.exit(f"user {name} is {u.role}; this needs {role}")
        return int(u.id)


def run_job(db: Any, jtype: str, params: Dict[str, Any], user_id: Optional[int] = None, quiet: bool = False) -> Dict[str, Any]:
    """Run one job synchronously with the API's own handlers, printing its log."""
    from .db import models as m
    from .db.repository import job_dict
    from .jobs.events import EventHub
    from .jobs.runner import _create_job, execute_job

    hub = EventHub()
    jid = _create_job(db, jtype, params, user_id)
    t0 = time.time()
    execute_job(db, hub, jid)
    with db.session() as s:
        j = job_dict(s.get(m.Job, jid))
    if not quiet:
        for line in j["log_tail"]:
            print("  " + line)
        print(f"{jtype}: {j['state']} in {time.time() - t0:.1f}s")
    if j["state"] != "succeeded":
        err = j["error"] or {}
        sys.exit(f"{err.get('code')}: {err.get('message')}")
    return j["result"] or {}


def cmd_init_db(a: argparse.Namespace) -> None:
    from .calibration.charuco import BoardSpec
    from .config import board_files, load_inventory
    from .db import repository as repo

    db = _db()
    with db.session() as s:
        print(repo.sync_inventory(s, load_inventory()))
        for _name, path in board_files().items():
            b = repo.board_row_from_spec(s, BoardSpec.from_yaml(path))
            print(f"board {b.board_key} v{b.version}")
    print("database ready")


def cmd_create_user(a: argparse.Namespace) -> None:
    from .db import repository as repo

    pw = a.password or getpass.getpass(f"password for {a.name}: ")
    with _db().session() as s:
        u = repo.create_user(s, a.name, a.role, pw)
        print(f"created {u.name} ({u.role})")


def cmd_inventory_sync(a: argparse.Namespace) -> None:
    from .config import load_inventory
    from .db import repository as repo

    with _db().session() as s:
        print(repo.sync_inventory(s, load_inventory(Path(a.file) if a.file else None)))


def _board_id(db: Any, key: str) -> int:
    from .db import models as m

    with db.session() as s:
        b = s.scalar(select(m.Board).where(m.Board.board_key == key).order_by(m.Board.version.desc()))
        if b is None:
            sys.exit(f"board {key} is not registered")
        return int(b.id)


def create_session(db: Any, stype: str, cameras: List[str], board_key: str, operator: Optional[str], notes: str = "", targets: Optional[List[str]] = None) -> str:
    from .acquisition.sessions import SessionStore, SessionType
    from .config import data_root
    from .db import models as m

    uid = _user_id(db, operator, "operator") if operator else None
    target_ids = [_board_id(db, t) for t in (targets or [])]
    info = SessionStore(data_root()).create(SessionType(stype), cameras, board_key, operator or "cli", notes, targets or [])
    with db.session() as s:
        row = m.Session(id=info.id, type=stype, board_id=_board_id(db, board_key), operator_id=uid, notes=notes, target_board_ids=target_ids or None)
        for c in cameras:
            row.cameras.append(m.SessionCamera(camera_id=c))
        s.add(row)
    return info.id


def cmd_session_create(a: argparse.Namespace) -> None:
    sid = create_session(_db(), a.type, a.cameras.split(","), a.board, a.user, a.notes, a.targets.split(",") if a.targets else None)
    print(sid)


def cmd_clock_test(a: argparse.Namespace) -> None:
    """Software sync check on the real rig: how well VRCS can pin each camera's clock."""
    import asyncio

    from .camera.blackmagic_api import BlackmagicCamera
    from .camera.clock_sync import measure_rig, rig_summary
    from .config import load_inventory, settings

    inv = load_inventory()
    ids = a.cameras.split(",") if a.cameras else [c.id for c in inv.cameras]
    timeout = float(settings()["polling"]["timeout_s"])

    async def go() -> None:
        cams = [BlackmagicCamera(c, inv.get(c).ip, timeout, base_url=inv.get(c).base_url) for c in ids]
        try:
            fmt = await cams[0].format()
            fps = float(fmt.get("frameRate") or 30)
            runs = []
            for k in range(max(1, a.repeat)):
                runs.append(await measure_rig(cams, fps, a.seconds))
            first = runs[0]
            ref = sorted(r.offset_s for r in first.values() if r.ok)
            mid = ref[len(ref) // 2] if ref else 0.0
            print(f"{fps:g} fps; offsets relative to the median camera (1 frame = {1000 / fps:.1f} ms)")
            print("camera   offset_ms  +-ms  ticks  rtt_ms  method  " + "  ".join(f"run{k + 1}_ms" for k in range(1, len(runs))))
            for c in ids:
                r = first[c]
                if not r.ok:
                    print(f"{c:7s}  FAILED  {r.error}")
                    continue
                again = "  ".join(f"{(run[c].offset_s - r.offset_s) * 1000:+8.2f}" if run[c].ok else "  failed"
                                  for run in runs[1:])
                print(f"{c:7s} {(r.offset_s - mid) * 1000:+10.1f} {r.uncertainty_ms:5.1f} {r.ticks:6d} {r.rtt_ms or 0:7.1f}  "
                      f"{r.method:6s}  {again}")
            print(json.dumps(rig_summary(first)))
        finally:
            for c in cams:
                await c.close()

    asyncio.run(go())


def cmd_simple_job(jtype: str, keys: List[str]) -> Any:
    def run(a: argparse.Namespace) -> None:
        params = {k: getattr(a, k) for k in keys if getattr(a, k, None) is not None}
        for k in ("camera_ids", "fixed_camera_ids"):
            if isinstance(params.get(k), str):
                params[k] = params[k].split(",")
        res = run_job(_db(), jtype, params, _user_id(_db(), a.user, "operator") if getattr(a, "user", None) else None)
        print(json.dumps(res, indent=2, default=str)[:4000])

    return run


def cmd_approve(a: argparse.Namespace) -> None:
    from .config import data_root, settings
    from .db import repository as repo

    db = _db()
    uid = _user_id(db, a.user, "approver")
    assert uid is not None
    with db.session() as s:
        p = repo.approve_profile(s, a.profile, uid, data_root() / settings()["paths"]["profiles_root"])
        print(f"approved {p.kind} profile {p.rig_version}")


def cmd_reject(a: argparse.Namespace) -> None:
    from .db import repository as repo

    db = _db()
    uid = _user_id(db, a.user, "approver")
    assert uid is not None
    with db.session() as s:
        p = repo.reject_profile(s, a.profile, uid, a.reason)
        print(f"rejected {p.rig_version}")


def cmd_export(a: argparse.Namespace) -> None:
    from .db import repository as repo
    from .reports import exporters

    with _db().session() as s:
        doc = repo.profile_document(s, repo.get_profile(s, a.profile))
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, text in exporters.export(doc, a.format).items():
        (out / name).write_text(text, encoding="utf-8")
        print(out / name)


def cmd_report(a: argparse.Namespace) -> None:
    from .db import repository as repo
    from .reports.pdf import render_pdf

    with _db().session() as s:
        p = repo.get_profile(s, a.profile)
        doc = repo.profile_document(s, p)
        extra = p.extra or {}
    Path(a.out).write_bytes(render_pdf(doc, extra))
    print(a.out)


def cmd_spatial_rig(a: argparse.Namespace) -> None:
    """Camera poses in the world frame and all camera-pair transforms of a rig profile."""
    from .config import settings
    from .db import repository as repo
    from .spatial import service

    with _db().session() as s:
        p = repo.get_profile(s, a.profile) if a.profile else repo.active_profile(s)
        if p is None:
            sys.exit("no approved rig profile; pass --profile")
        out = {"rig": service.rig_view(s, p, settings()), "pairs": service.rig_pairs(p)}
    text = json.dumps(repo.to_jsonable(out), indent=2)
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
        print(a.out)
        return
    for c in out["rig"]["cameras"]:
        x, y, z = c["position_mm"]
        print(f"{c['camera_id']}: X {x:8.1f}  Y {y:8.1f}  Z {z:8.1f} mm   heading {c['heading_deg']:7.2f}  "
              f"pitch {c['pitch_deg']:6.2f}  roll {c['roll_deg']:6.2f} deg")
    print(f"{len(out['pairs'])} camera pairs; validation ok: {out['rig']['validation']['ok']}")


def cmd_intrinsic_folder(a: argparse.Namespace) -> None:
    """Engine only: detect + calibrate one camera from a folder of images."""
    from .calibration.charuco import BoardSpec, detect_files
    from .calibration.intrinsic import calibrate_intrinsics

    board = BoardSpec.from_yaml(a.board)
    files = sorted(p for p in Path(a.images).iterdir() if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".tif", ".tiff"})
    dets = detect_files("CAM", [(i, str(p)) for i, p in enumerate(files)], board, downscale=a.downscale)
    print(f"board found in {len(dets.detections)}/{len(files)} images")
    r = calibrate_intrinsics(dets.detections, board, dets.image_size, model=a.model)
    out = {"image_size": list(dets.image_size), **r.intrinsics.to_dict(), "dropped_frames": r.dropped_frames}
    print(json.dumps(out, indent=2))
    if a.out:
        Path(a.out).write_text(json.dumps(out, indent=2), encoding="utf-8")


def cmd_demo_data(a: argparse.Namespace) -> None:
    from .demo import make_demo_dataset

    truth = make_demo_dataset(Path(a.out), n_cameras=a.cameras, board_kind=a.board)
    if a.board == "checkerboard":
        print(f"world_ref board pose to enter for extrinsic calibration: {truth['world_ref_pose']}")
    print(f"demo dataset written to {a.out}")


def cmd_demo_run(a: argparse.Namespace) -> None:
    """Whole workflow on a demo dataset: intrinsics -> rig v1.0 -> verification -> moved check."""
    from .calibration.charuco import BoardSpec
    from .config import data_root, settings
    from .db import repository as repo

    data = Path(a.data)
    truth = json.loads((data / "truth.json").read_text(encoding="utf-8"))
    cams = sorted(truth["cameras"])
    db = _db()
    with db.session() as s:
        repo.board_row_from_spec(s, BoardSpec.from_dict(truth["board"]))
        for t in truth["targets"]:
            repo.board_row_from_spec(s, BoardSpec.from_dict(t["board"]))
    approver = _user_id(db, a.user, "approver")
    board = truth["board"]["board_id"]

    def session(kind: str, folder: str, targets: Optional[List[str]] = None) -> str:
        sid = create_session(db, kind, cams, board, a.user, f"demo {folder}", targets)
        run_job(db, "import", {"session_id": sid, "source": str(data / folder)}, approver, quiet=True)
        run_job(db, "detect", {"session_id": sid}, approver, quiet=True)
        print(f"{folder}: session {sid}")
        return sid

    sid = session("intrinsic", "intrinsic")
    res = run_job(db, "intrinsic_calibration", {"session_id": sid}, approver)
    with db.session() as s:
        repo.approve_profile(s, res["profile_id"], approver, data_root() / settings()["paths"]["profiles_root"])
    ext = session("extrinsic", "extrinsic")
    wr = session("world_ref", "world_ref")
    res = run_job(db, "extrinsic_calibration", {"session_id": ext, "world_ref_session_id": wr}, approver)
    cmd_approve(argparse.Namespace(profile=res["profile_id"], user=a.user))
    tids = [t["target_id"] for t in truth["targets"]]
    v1 = session("verification", "verification", tids)
    print(json.dumps(run_job(db, "verify", {"session_id": v1}, approver)["counts"]))
    if (data / "verification_moved").exists():
        v2 = session("verification", "verification_moved", tids)
        r = run_job(db, "verify", {"session_id": v2}, approver)
        print(json.dumps(r["counts"]), r["rig_message"])


def cmd_simulator(a: argparse.Namespace) -> None:
    sys.argv = ["simulator", "--port", str(a.port), "--count", str(a.count)] + (["--write-inventory", a.write_inventory] if a.write_inventory else [])
    from .camera.simulator import main

    main()


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="vrcs", description="MI-RA CaptureX command line")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name: str, fn: Any, help: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help)
        p.set_defaults(fn=fn)
        return p

    add("init-db", cmd_init_db, "create tables and triggers, sync cameras.yaml")
    p = add("create-user", cmd_create_user, "add a login")
    p.add_argument("name")
    p.add_argument("--role", choices=["viewer", "operator", "approver", "admin"], default="operator")
    p.add_argument("--password")
    p = add("inventory-sync", cmd_inventory_sync, "sync cameras.yaml to the database (FR-01)")
    p.add_argument("--file")
    p = add("session-create", cmd_session_create, "create a calibration session (FR-06)")
    p.add_argument("--type", required=True, choices=["intrinsic", "extrinsic", "world_ref", "verification"])
    p.add_argument("--cameras", required=True, help="CAM_01,CAM_02,...")
    p.add_argument("--board", default="CHARUCO_A1_V1")
    p.add_argument("--targets", help="verification target board keys, comma separated")
    p.add_argument("--notes", default="")
    p.add_argument("--user")
    p = add("import", cmd_simple_job("import", ["session_id", "source", "link"]), "import a folder into a session (FR-07)")
    p.add_argument("--session", dest="session_id", required=True)
    p.add_argument("--source", required=True)
    p.add_argument("--link", action="store_true")
    p.add_argument("--user")
    p = add("extract", cmd_simple_job("extract", ["session_id", "every", "sync", "take_id"]), "extract frames matched across cameras (FR-08)")
    p.add_argument("--sync", choices=["auto", "clock", "timecode", "flash", "none"], default="auto",
                   help="how to match clips: measured camera clocks (software sync), shared timecode, a flash seen by all cameras, or not at all")
    p.add_argument("--take", dest="take_id", help="take whose clock measurements to use (default: found from the clips)")
    p.add_argument("--session", dest="session_id", required=True)
    p.add_argument("--every", type=int, default=10)
    p.add_argument("--user")
    p = add("clock-test", cmd_clock_test, "measure every camera's clock against this PC (software sync check)")
    p.add_argument("--cameras", help="CAM_01,CAM_02,... (default: all)")
    p.add_argument("--seconds", type=float, default=1.0)
    p.add_argument("--repeat", type=int, default=2, help="measure this many times to see how repeatable it is")
    p = add("detect", cmd_simple_job("detect", ["session_id", "camera_ids"]), "detect corners and run QC (FR-09, FR-11)")
    p.add_argument("--session", dest="session_id", required=True)
    p.add_argument("--cameras", dest="camera_ids")
    p.add_argument("--user")
    p = add("calibrate-intrinsic", cmd_simple_job("intrinsic_calibration", ["session_id", "camera_ids", "model"]), "intrinsics per camera (FR-12)")
    p.add_argument("--session", dest="session_id", required=True)
    p.add_argument("--cameras", dest="camera_ids")
    p.add_argument("--model", choices=["opencv5", "rational8"], default="opencv5")
    p.add_argument("--user")
    p = add("calibrate-extrinsic", cmd_simple_job("extrinsic_calibration", ["session_id", "world_ref_session_id", "intrinsics_profile_id", "fixed_camera_ids", "refine_intrinsics"]), "rig extrinsics (FR-14..17, FR-24)")
    p.add_argument("--session", dest="session_id", required=True)
    p.add_argument("--world-ref", dest="world_ref_session_id")
    p.add_argument("--intrinsics-profile", dest="intrinsics_profile_id", type=int)
    p.add_argument("--fixed", dest="fixed_camera_ids", help="selective recalibration: Stable cameras to hold fixed")
    p.add_argument("--refine-intrinsics", action="store_true", default=None)
    p.add_argument("--user")
    p = add("approve", cmd_approve, "approve a draft profile as the baseline (FR-20)")
    p.add_argument("--profile", type=int, required=True)
    p.add_argument("--user", required=True)
    p = add("reject", cmd_reject, "reject a draft profile")
    p.add_argument("--profile", type=int, required=True)
    p.add_argument("--user", required=True)
    p.add_argument("--reason", required=True)
    p = add("verify", cmd_simple_job("verify", ["session_id"]), "movement check against the baseline (FR-21)")
    p.add_argument("--session", dest="session_id", required=True)
    p.add_argument("--user")
    p = add("spatial-rig", cmd_spatial_rig, "spatial sync: camera poses in the world frame and all camera-pair transforms")
    p.add_argument("--profile", type=int, help="rig profile id (default: the approved baseline)")
    p.add_argument("--out", help="write JSON here instead of printing a summary")
    p = add("spatial-update", cmd_simple_job("spatial_update", ["verification_id", "camera_ids", "include_watch"]),
            "spatial sync: draft profile with the cameras a movement check found moved re-posed")
    p.add_argument("--verification", dest="verification_id", type=int, required=True)
    p.add_argument("--cameras", dest="camera_ids", help="only these cameras (default: the Moved ones)")
    p.add_argument("--include-watch", action="store_true", default=None)
    p.add_argument("--user")
    p = add("spatial-check", cmd_simple_job("spatial_check", ["camera_ids", "auto_update"]),
            "spatial sync: movement check from the live streams of the fixed reference targets")
    p.add_argument("--cameras", dest="camera_ids")
    p.add_argument("--auto-update", action="store_true", default=None)
    p.add_argument("--user")
    p = add("export", cmd_export, "export a profile (FR-29)")
    p.add_argument("--profile", type=int, required=True)
    p.add_argument("--format", choices=["json", "opencv", "colmap"], default="json")
    p.add_argument("--out", required=True)
    p = add("report", cmd_report, "PDF report for a profile (FR-28)")
    p.add_argument("--profile", type=int, required=True)
    p.add_argument("--out", required=True)
    p = add("intrinsic-folder", cmd_intrinsic_folder, "engine only: calibrate one camera from a folder of images")
    p.add_argument("--images", required=True)
    p.add_argument("--board", required=True, help="board YAML, e.g. config/boards/charuco_A1_v1.yaml")
    p.add_argument("--model", choices=["opencv5", "rational8"], default="opencv5")
    p.add_argument("--downscale", type=float, default=0.5)
    p.add_argument("--out")
    p = add("demo-data", cmd_demo_data, "render a synthetic demo dataset")
    p.add_argument("--out", required=True)
    p.add_argument("--cameras", type=int, default=4)
    p.add_argument("--board", choices=["charuco", "checkerboard"], default="charuco",
                   help="checkerboard: a plain 9x6 chessboard for every session, world_ref at a non-origin pose")
    p = add("demo-run", cmd_demo_run, "run the whole workflow on a demo dataset")
    p.add_argument("--data", required=True)
    p.add_argument("--user", required=True, help="an approver login")
    p = add("simulator", cmd_simulator, "run the PYXIS REST API simulator")
    p.add_argument("--port", type=int, default=9000)
    p.add_argument("--count", type=int, default=16)
    p.add_argument("--write-inventory")
    return ap


def main(argv: Optional[List[str]] = None) -> None:
    a = build_parser().parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
