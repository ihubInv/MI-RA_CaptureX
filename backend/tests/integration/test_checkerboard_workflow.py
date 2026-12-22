"""Plain checkerboard, end to end through the REST API on rendered images.

checkerboard registered by inner corners -> intrinsic profile -> extrinsic with
the world_ref board at a measured non-origin pose -> camera positions checked
against the rendering truth -> approved baseline -> reference check on the one
fixed board -> CAM_02 bumped 10 mm -> Moved on CAM_02 only -> spatial update
draft that re-poses CAM_02 and leaves the baseline approved.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from vrcs.calibration.transforms import camera_center, rotation_angle_deg
from vrcs.demo import DEMO_CHESSBOARD, make_demo_dataset

CAMS = ["CAM_01", "CAM_02", "CAM_03", "CAM_04"]


@pytest.fixture(scope="module")
def demo(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("cbdemo")
    make_demo_dataset(out, n_cameras=4, n_intrinsic=12, n_extrinsic=30, moved_camera="CAM_02", moved_mm=10.0,
                      board_kind="checkerboard")
    return out


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    root = tmp_path_factory.mktemp("cbroot")
    inv = root / "cameras.yaml"
    inv.write_text("cameras:\n" + "".join(f"  - {{id: {c}, ip: '10.9.1.{i + 1}'}}\n" for i, c in enumerate(CAMS)), encoding="utf-8")
    mp.setenv("VRCS_DATA_ROOT", str(root))
    mp.setenv("VRCS_JWT_SECRET", "test-secret")
    mp.setenv("VRCS_BOOTSTRAP_ADMIN_PASSWORD", "admin-pass")
    from vrcs.api.app import create_app
    from vrcs.db import repository as repo

    app = create_app(db_url=f"sqlite:///{(root / 'cb.sqlite3').as_posix()}", start_poller=False, inventory_path=inv)
    with TestClient(app) as c:
        with app.state.vrcs.db.session() as s:
            repo.create_user(s, "op", "operator", "op-pass")
            repo.create_user(s, "lead", "approver", "lead-pass")
        c.tok = {n: c.post("/api/auth/login", json={"name": n, "password": f"{n}-pass"}).json()["access_token"]  # type: ignore[attr-defined]
                 for n in ("op", "lead")}
        yield c
    mp.undo()


def h(c, who="op") -> dict:
    return {"Authorization": f"Bearer {c.tok[who]}"}


def wait_job(c: TestClient, job: dict, timeout: float = 240, ok: bool = True) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = c.get(f"/api/jobs/{job['job_id']}").json()
        if j["state"] in ("succeeded", "failed"):
            if ok:
                assert j["state"] == "succeeded", json.dumps(j["error"], indent=1)[:2000]
            return j
        time.sleep(0.2)
    raise AssertionError("job timed out")


def session(c, stype, folder, board_id) -> str:
    r = c.post("/api/sessions", json={"type": stype, "camera_ids": CAMS, "board_id": board_id, "capture_metadata": False},
               headers=h(c))
    assert r.status_code == 200, r.text
    sid = r.json()["id"]
    wait_job(c, c.post(f"/api/sessions/{sid}/import", json={"source": str(folder)}, headers=h(c)).json())
    wait_job(c, c.post(f"/api/sessions/{sid}/detect", json={}, headers=h(c)).json())
    return sid


def test_checkerboard_workflow(client, demo):
    c = client
    truth = json.loads((demo / "truth.json").read_text())

    # Configure the checkerboard by inner corners and measured square size.
    r = c.post("/api/spatial/checkerboards", json={"board_id": "CB_SYM", "inner_cols": 8, "inner_rows": 6, "square_mm": 50},
               headers=h(c))
    assert r.status_code == 200 and r.json()["orientation_ambiguous"] and "warning" in r.json()
    r = c.post("/api/spatial/checkerboards", json={"board_id": DEMO_CHESSBOARD.board_id, "inner_cols": 9, "inner_rows": 6,
                                                   "square_mm": 80}, headers=h(c))
    assert r.status_code == 200, r.text
    cb = r.json()
    assert cb["squares_x"] == 10 and cb["dictionary"] == "CHESSBOARD" and not cb["orientation_ambiguous"]
    assert any(b["board_id"] == DEMO_CHESSBOARD.board_id for b in c.get("/api/spatial/checkerboards", headers=h(c)).json())
    img = c.get(f"/api/boards/{cb['id']}/image.png")
    assert img.status_code == 200 and img.content[:4] == b"\x89PNG"

    # Intrinsics from checkerboard images.
    sid = session(c, "intrinsic", demo / "intrinsic", cb["id"])
    j = wait_job(c, c.post("/api/calibrate/intrinsic", json={"session_id": sid}, headers=h(c)).json())
    assert set(j["result"]["cameras"]) == set(CAMS) and all(v["rms_px"] < 0.5 for v in j["result"]["cameras"].values())
    assert c.post(f"/api/profiles/{j['result']['profile_id']}/approve", headers=h(c, "lead")).status_code == 200

    # Extrinsics: the world_ref board lies off centre and turned 20 degrees; its measured pose is given.
    ext = session(c, "extrinsic", demo / "extrinsic", cb["id"])
    wr = session(c, "world_ref", demo / "world_ref", cb["id"])

    # Two-camera validation first.
    j = wait_job(c, c.post("/api/calibrate/extrinsic", json={"session_id": ext, "world_ref_session_id": wr, "camera_ids": ["CAM_01", "CAM_02"],
                                                             "pose_graph": False, "world_ref_pose": truth["world_ref_pose"]}, headers=h(c)).json())
    two = c.get("/api/spatial/rig", params={"profile_id": j["result"]["profile_id"]}).json()
    assert [x["camera_id"] for x in two["cameras"]] == ["CAM_01", "CAM_02"] and two["missing_cameras"] == ["CAM_03", "CAM_04"]
    for cam in two["cameras"]:
        err_mm = np.linalg.norm(np.array(cam["position_mm"]) - camera_center(np.array(truth["cameras"][cam["camera_id"]]["T_cam_world"])) * 1000)
        assert err_mm < 25, (cam["camera_id"], err_mm)

    j = wait_job(c, c.post("/api/calibrate/extrinsic", json={"session_id": ext, "world_ref_session_id": wr,
                                                             "world_ref_pose": truth["world_ref_pose"]}, headers=h(c)).json())
    res = j["result"]
    assert res["mean_px"] < 1.0 and len(res["graph"]["components"]) == 1
    pid = res["profile_id"]

    rig = c.get("/api/spatial/rig", params={"profile_id": pid}).json()
    assert rig["validation"]["ok"] and rig["missing_cameras"] == []
    wref = rig["world_reference"]
    assert wref["position_m"] == truth["world_ref_pose"]["position_m"] and sorted(wref["seen_by"]) == CAMS
    assert np.allclose(wref["T_world_board"], truth["T_world_world_ref_board"], atol=1e-9)
    assert rig["checkerboard"]["inner_corners"] == [9, 6]
    for cam in rig["cameras"]:
        T_true = np.array(truth["cameras"][cam["camera_id"]]["T_cam_world"])
        T = np.array(cam["T_cam_world"])
        err_mm = np.linalg.norm(np.array(cam["position_mm"]) - camera_center(T_true) * 1000)
        assert err_mm < 25, (cam["camera_id"], err_mm)
        assert rotation_angle_deg(T[:3, :3], T_true[:3, :3]) < 0.5

    pairs = c.get("/api/spatial/pairs", params={"profile_id": pid}).json()
    assert len(pairs) == 6
    for p in pairs:
        T_ab, T_ba = np.array(p["T_a_b"]), np.array(p["T_b_a"])
        assert np.allclose(T_ab @ T_ba, np.eye(4), atol=1e-9)
        assert p["confidence"]["level"] in ("high", "medium", "low")

    # Never approved automatically: still no baseline until an approver acts.
    assert c.get("/api/profiles/active").json() is None
    assert c.post(f"/api/profiles/{pid}/approve", headers=h(c, "lead")).status_code == 200

    # Reference check on the one fixed board, then CAM_02 bumped 10 mm.
    v1 = session(c, "verification", demo / "verification", cb["id"])
    j = wait_job(c, c.post("/api/verify", json={"session_id": v1}, headers=h(c)).json())
    assert j["result"]["counts"]["moved"] == 0
    v2 = session(c, "verification", demo / "verification_moved", cb["id"])
    j = wait_job(c, c.post("/api/verify", json={"session_id": v2}, headers=h(c)).json())
    vid = j["result"]["verification_id"]
    det = c.get(f"/api/verifications/{vid}").json()
    moved = [r for r in det["results"] if r["status"] == "moved"]
    assert [r["camera_id"] for r in moved] == ["CAM_02"]
    assert moved[0]["d_trans_mm"] == pytest.approx(10.0, abs=3.0)

    cmp = c.get(f"/api/spatial/checks/{vid}").json()
    assert cmp["baseline_is_active"] and cmp["flagged"] == ["CAM_02"]
    # One fixed board is one target: by default that is not enough to re-pose a camera ...
    plan = c.post("/api/spatial/plan", json={"verification_id": vid}).json()
    assert not plan["ok"] and "1 target" in plan["skipped"]["CAM_02"]
    # ... unless the operator accepts a single-board pose for this update.
    plan = c.post("/api/spatial/plan", json={"verification_id": vid, "min_targets": 1}).json()
    assert plan["ok"] and list(plan["updated"]) == ["CAM_02"], plan
    j = wait_job(c, c.post("/api/spatial/update", json={"verification_id": vid, "min_targets": 1}, headers=h(c)).json())
    upd = j["result"]
    assert upd["updated"]["CAM_02"]["d_trans_mm"] == pytest.approx(10.0, abs=3.0)

    draft = c.get(f"/api/profiles/{upd['profile_id']}").json()
    base = c.get("/api/profiles/active").json()
    assert draft["status"] == "draft" and base["id"] == pid  # the approved baseline is not overwritten
    d_c = {x["camera_id"]: x for x in draft["document"]["cameras"]}
    b_c = {x["camera_id"]: x for x in base["document"]["cameras"]}
    for cam in ("CAM_01", "CAM_03", "CAM_04"):
        assert d_c[cam]["R"] == b_c[cam]["R"] and d_c[cam]["t"] == b_c[cam]["t"]
    # The re-posed camera moved by what was applied in the rendering: 10 mm along world X.
    def centre_mm(x):
        R, t = np.array(x["R"]), np.array(x["t"]).ravel()
        return -R.T @ t * 1000.0

    shift = centre_mm(d_c["CAM_02"]) - centre_mm(b_c["CAM_02"])
    assert np.linalg.norm(shift - [10.0, 0.0, 0.0]) < 3.0, shift
    new_pairs = c.get("/api/spatial/pairs", params={"profile_id": upd["profile_id"]}).json()
    changed = {(p["a"], p["b"]) for p, q in zip(new_pairs, pairs) if p["T_a_b"] != q["T_a_b"]}
    assert changed == {("CAM_01", "CAM_02"), ("CAM_02", "CAM_03"), ("CAM_02", "CAM_04")}
    rig2 = c.get("/api/spatial/rig", params={"profile_id": upd["profile_id"]}).json()
    assert rig2["world_reference"]["board_id"] == DEMO_CHESSBOARD.board_id  # world stays the physical reference
