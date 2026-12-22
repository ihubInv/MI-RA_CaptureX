"""End to end through the REST API on rendered images (phases 3-6 in miniature).

intrinsic session -> intrinsic profile -> extrinsic + world_ref -> rig v1.0 approved
-> reference verification -> camera bumped -> Moved alert -> selective recalibration
refused for lack of overlap -> full recalibration -> v1.1 approved, v1.0 superseded
and read-only -> exports and report.
"""

from __future__ import annotations

import io
import json
import time
import zipfile
from pathlib import Path

import pytest
import sqlalchemy.exc
from fastapi.testclient import TestClient

from vrcs.calibration.charuco import BoardSpec
from vrcs.demo import make_demo_dataset

CAMS = ["CAM_01", "CAM_02", "CAM_03", "CAM_04"]


@pytest.fixture(scope="module")
def demo(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("demo")
    make_demo_dataset(out, n_cameras=4, n_intrinsic=12, n_extrinsic=30, moved_camera="CAM_02", moved_mm=10.0)
    return out


@pytest.fixture(scope="module")
def client(tmp_path_factory, monkeypatch_module):
    root = tmp_path_factory.mktemp("root")
    inv = root / "cameras.yaml"
    inv.write_text(
        "cameras:\n" + "".join(f"  - {{id: {c}, ip: '10.9.0.{i + 1}', mount_label: 'demo {i}'}}\n" for i, c in enumerate(CAMS)),
        encoding="utf-8",
    )
    monkeypatch_module.setenv("VRCS_DATA_ROOT", str(root))
    monkeypatch_module.setenv("VRCS_JWT_SECRET", "test-secret")
    monkeypatch_module.setenv("VRCS_BOOTSTRAP_ADMIN_PASSWORD", "admin-pass")
    from vrcs.api.app import create_app

    app = create_app(db_url=f"sqlite:///{(root / 'test.sqlite3').as_posix()}", start_poller=False, inventory_path=inv)
    with TestClient(app) as c:
        c.root = root  # type: ignore[attr-defined]
        yield c


@pytest.fixture(scope="module")
def monkeypatch_module():
    mp = pytest.MonkeyPatch()
    yield mp
    mp.undo()


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def wait_job(client: TestClient, job: dict, timeout: float = 240) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = client.get(f"/api/jobs/{job['job_id']}").json()
        if j["state"] in ("succeeded", "failed"):
            assert j["state"] == "succeeded", json.dumps(j["error"], indent=1)[:2000]
            return j
        time.sleep(0.2)
    raise AssertionError("job timed out")


@pytest.fixture(scope="module")
def tokens(client):
    admin = client.post("/api/auth/login", json={"name": "admin", "password": "admin-pass"}).json()["access_token"]
    from vrcs.db import repository as repo

    st = client.app.state.vrcs
    with st.db.session() as s:
        repo.create_user(s, "op", "operator", "op-pass")
        repo.create_user(s, "lead", "approver", "lead-pass")
    op = client.post("/api/auth/login", json={"name": "op", "password": "op-pass"}).json()["access_token"]
    lead = client.post("/api/auth/login", json={"name": "lead", "password": "lead-pass"}).json()["access_token"]
    return {"admin": admin, "op": op, "lead": lead}


def board_ids(client, tokens, demo) -> dict:
    truth = json.loads((demo / "truth.json").read_text())
    out = {}
    for b in [truth["board"]] + [t["board"] for t in truth["targets"]]:
        spec = BoardSpec.from_dict(b)
        body = {k: getattr(spec, k) for k in ("squares_x", "squares_y", "square_mm", "marker_mm", "dictionary", "marker_id_offset")}
        r = client.post("/api/boards", json={"board_id": spec.board_id, **body}, headers=auth(tokens["op"]))
        assert r.status_code == 200, r.text
        out[spec.board_id] = r.json()["id"]
    return out


def make_session(client, tokens, stype, folder, board_id, targets=()):
    r = client.post("/api/sessions", json={"type": stype, "camera_ids": CAMS, "board_id": board_id, "capture_metadata": False,
                                           "target_board_ids": list(targets)}, headers=auth(tokens["op"]))
    assert r.status_code == 200, r.text
    sid = r.json()["id"]
    wait_job(client, client.post(f"/api/sessions/{sid}/import", json={"source": str(folder)}, headers=auth(tokens["op"])).json())
    wait_job(client, client.post(f"/api/sessions/{sid}/detect", json={}, headers=auth(tokens["op"])).json())
    return sid


def test_auth_and_roles(client, tokens):
    assert client.post("/api/auth/login", json={"name": "op", "password": "nope"}).status_code == 401
    r = client.post("/api/boards", json={"board_id": "X", "squares_x": 5, "squares_y": 4, "square_mm": 40, "marker_mm": 30})
    assert r.status_code == 401 and r.json()["error"]["code"] == "LOGIN_REQUIRED"
    assert client.get("/api/cameras").status_code == 200  # reads are open on the LAN
    r = client.patch("/api/cameras/CAM_01", json={"mount_label": "x"}, headers=auth(tokens["op"]))
    assert r.status_code == 403 and r.json()["error"]["code"] == "FORBIDDEN"
    me = client.get("/api/auth/me", headers=auth(tokens["lead"])).json()
    assert me["role"] == "approver"


def test_full_workflow(client, tokens, demo):
    ids = board_ids(client, tokens, demo)
    main = ids["DEMO_8X6_100"]
    targets = [v for k, v in ids.items() if k.startswith("VERIFY_")]

    # Intrinsics (FR-12), approved as the intrinsics source.
    sid = make_session(client, tokens, "intrinsic", demo / "intrinsic", main)
    qc = client.get(f"/api/sessions/{sid}/qc").json()
    assert all(c["frames_kept"] >= 8 for c in qc["cameras"].values())
    assert client.get(f"/api/sessions/{sid}/frames/CAM_01/{qc['cameras']['CAM_01']['rows'][0]['frame']}.jpg").status_code == 200
    j = wait_job(client, client.post("/api/calibrate/intrinsic", json={"session_id": sid}, headers=auth(tokens["op"])).json())
    assert all(v["rms_px"] < 0.5 for v in j["result"]["cameras"].values())
    r = client.post(f"/api/profiles/{j['result']['profile_id']}/approve", headers=auth(tokens["op"]))
    assert r.status_code == 403  # operators cannot approve
    assert client.post(f"/api/profiles/{j['result']['profile_id']}/approve", headers=auth(tokens["lead"])).status_code == 200

    # QC override is logged and applied.
    f0 = qc["cameras"]["CAM_02"]["rows"][0]["frame"]
    r = client.patch(f"/api/sessions/{sid}/qc", json={"camera_id": "CAM_02", "frames": [f0], "decision": "reject"}, headers=auth(tokens["op"]))
    assert r.status_code == 200 and r.json()["overrides"][str(f0)] == "reject"

    # Extrinsics + world frame -> draft v1.0 (FR-14..FR-19), then approval (FR-20).
    ext = make_session(client, tokens, "extrinsic", demo / "extrinsic", main)
    wr = make_session(client, tokens, "world_ref", demo / "world_ref", main)
    j = wait_job(client, client.post("/api/calibrate/extrinsic", json={"session_id": ext, "world_ref_session_id": wr}, headers=auth(tokens["op"])).json())
    res = j["result"]
    assert res["rig_version"] == "1.0" and res["mean_px"] < 1.0
    v10 = res["profile_id"]
    assert client.get("/api/profiles/active").json() is None
    r = client.post(f"/api/profiles/{v10}/approve", headers=auth(tokens["lead"]))
    assert r.status_code == 200 and r.json()["status"] == "approved"
    root = client.root  # type: ignore[attr-defined]
    rig_json = root / "calibration_profiles" / "versions" / "v1.0" / "rig.json"
    assert rig_json.exists() and json.loads(rig_json.read_text())["status"] == "approved"
    assert (root / "calibration_profiles" / "baseline.json").exists()
    active = client.get("/api/profiles/active").json()
    assert active["rig_version"] == "1.0" and len(active["document"]["cameras"]) == 4

    # First verification fixes the target poses; nothing moved.
    v1 = make_session(client, tokens, "verification", demo / "verification", main, targets)
    j = wait_job(client, client.post("/api/verify", json={"session_id": v1}, headers=auth(tokens["op"])).json())
    assert j["result"]["counts"]["moved"] == 0
    assert client.get(f"/api/verifications/{j['result']['verification_id']}").json()["is_reference"] is True

    # Threshold tuning from back-to-back checks with nothing moved (spec 9.2).
    repeat = [j["result"]["verification_id"]]
    for _ in range(2):
        jr = wait_job(client, client.post("/api/verify", json={"session_id": v1}, headers=auth(tokens["op"])).json())
        repeat.append(jr["result"]["verification_id"])
    r = client.post("/api/thresholds/tune", json={"verification_ids": repeat[:2]}, headers=auth(tokens["lead"]))
    assert r.status_code == 400 and r.json()["error"]["code"] == "TOO_FEW_CHECKS"
    assert client.post("/api/thresholds/tune", json={"verification_ids": repeat}, headers=auth(tokens["op"])).status_code == 403
    tuned = client.post("/api/thresholds/tune", json={"verification_ids": repeat}, headers=auth(tokens["lead"])).json()
    assert set(tuned["cameras"]) == {"CAM_01", "CAM_02", "CAM_03", "CAM_04"}
    for c in tuned["cameras"].values():
        assert c["n"] == 3 and c["suggested"]["stable_mm"] >= 1.0 and c["suggested"]["moved_mm"] >= c["suggested"]["stable_mm"]

    # CAM_02 bumped 10 mm: Moved on CAM_02 only, high alert, selective action (FR-21..FR-23).
    v2 = make_session(client, tokens, "verification", demo / "verification_moved", main, targets)
    j = wait_job(client, client.post("/api/verify", json={"session_id": v2}, headers=auth(tokens["op"])).json())
    det = client.get(f"/api/verifications/{j['result']['verification_id']}").json()
    moved = [r for r in det["results"] if r["status"] == "moved"]
    assert [r["camera_id"] for r in moved] == ["CAM_02"]
    assert moved[0]["d_trans_mm"] == pytest.approx(10.0, abs=2.0)
    assert j["result"]["rig_action"] == "selective_extrinsic_recalibration"
    alerts = client.get("/api/alerts").json()
    high = [a for a in alerts if a["camera_id"] == "CAM_02" and a["severity"] == "high"]
    assert high and "Moved" in high[0]["text"]
    assert client.post(f"/api/alerts/{high[0]['id']}/ack", headers=auth(tokens["op"])).json()["acknowledged_by"] == "op"
    hist = client.get("/api/verifications", params={"camera_id": "CAM_02"}).json()
    assert len(hist) == 4 and all(len(v["results"]) == 1 for v in hist)  # 3 repeat checks + the moved one

    # Overview (FR-26).
    ov = client.get("/api/overview").json()
    assert ov["active_profile"]["rig_version"] == "1.0" and ov["days_since_check"] is not None
    card = next(c for c in ov["cameras"] if c["id"] == "CAM_02")
    assert card["movement"]["status"] == "moved"

    # Exports (FR-29) and report (FR-28).
    z = zipfile.ZipFile(io.BytesIO(client.get(f"/api/profiles/{v10}/export", params={"format": "colmap"}).content))
    assert {"cameras.txt", "images.txt", "points3D.txt"} <= set(z.namelist())
    assert "FULL_OPENCV" in z.read("cameras.txt").decode()
    z = zipfile.ZipFile(io.BytesIO(client.get(f"/api/profiles/{v10}/export", params={"format": "opencv"}).content))
    assert "CAM_01.yml" in z.namelist() and "camera_matrix" in z.read("CAM_01.yml").decode()
    pdf = client.get(f"/api/reports/{v10}.pdf")
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"

    # Approved profiles are read-only in the database itself (NFR-08).
    from vrcs.db import models as m

    st = client.app.state.vrcs
    with pytest.raises(sqlalchemy.exc.DatabaseError):
        with st.db.session() as s:
            s.get(m.Profile, v10).mean_reproj_px = 0.0
    with pytest.raises(sqlalchemy.exc.DatabaseError):
        with st.db.session() as s:
            s.get(m.Profile, v10).cameras[0].K = [[1, 0, 0], [0, 1, 0], [0, 0, 1]]

    # Selective recalibration (FR-24) needs every moved camera to see the board together
    # with two Stable cameras (spec 9.4). Four cameras 90 deg apart never manage that, so
    # VRCS refuses with advice; the 16-camera case is covered in tests/synthetic.
    r = client.post("/api/calibrate/extrinsic", json={"session_id": ext, "fixed_camera_ids": ["CAM_01", "CAM_03", "CAM_04"]}, headers=auth(tokens["op"]))
    j = r.json()
    t0 = time.time()
    while j["state"] not in ("succeeded", "failed") and time.time() - t0 < 120:
        time.sleep(0.2)
        j = client.get(f"/api/jobs/{j['job_id']}").json()
    assert j["state"] == "failed" and j["error"]["code"] == "INSUFFICIENT_OVERLAP" and "advice" in j["error"]["details"]

    # Full extrinsic recalibration instead: same intrinsics, so a MINOR bump -> v1.1.
    j = wait_job(client, client.post("/api/calibrate/extrinsic", json={"session_id": ext, "world_ref_session_id": wr}, headers=auth(tokens["op"])).json())
    assert j["result"]["rig_version"] == "1.1"
    v11 = j["result"]["profile_id"]
    assert client.post(f"/api/profiles/{v11}/approve", headers=auth(tokens["lead"])).status_code == 200
    profiles = {p["rig_version"]: p for p in client.get("/api/profiles", params={"kind": "rig"}).json()}
    assert profiles["1.0"]["status"] == "superseded" and profiles["1.1"]["status"] == "approved"
    assert client.get(f"/api/profiles/{v10}").json()["document"]["rig_version"] == "1.0"  # old version still readable
    assert client.post(f"/api/profiles/{v10}/approve", headers=auth(tokens["lead"])).json()["error"]["code"] == "NOT_DRAFT"


def test_spatial_sync(client, tokens, demo):
    """Runs after test_full_workflow: v1.1 is the baseline, CAM_02's bump was checked against v1.0."""
    ids = board_ids_existing(client)
    main = ids["DEMO_8X6_100"]
    targets = [v for k, v in ids.items() if k.startswith("VERIFY_")]
    rig = client.get("/api/spatial/rig").json()
    assert rig["profile"]["rig_version"] == "1.1" and len(rig["cameras"]) == 4 and rig["validation"]["ok"]
    assert rig["pose_graph"] is None or rig["pose_graph"]["edges"] >= 3
    pairs = client.get("/api/spatial/pairs").json()
    assert len(pairs) == 6 and all(len(p["T_a_b"]) == 4 for p in pairs)
    csv_text = client.get("/api/spatial/pairs", params={"format": "csv"}).text
    assert csv_text.splitlines()[0].startswith("a,b,baseline_mm") and len(csv_text.splitlines()) == 7

    # The old check was made against v1.0: comparable, but no longer a basis for an update.
    old = next(v for v in client.get("/api/verifications").json() if any(r["status"] == "moved" for r in v["results"]))
    cmp = client.get(f"/api/spatial/checks/{old['id']}").json()
    assert cmp["has_poses"] and not cmp["baseline_is_active"] and "CAM_02" in cmp["flagged"]
    assert [c["camera_id"] for c in cmp["cameras"] if c["status"] == "moved"] == ["CAM_02"]
    assert next(c for c in cmp["cameras"] if c["camera_id"] == "CAM_02")["d_trans_mm"] == pytest.approx(10.0, abs=2.0)
    r = client.post("/api/spatial/update", json={"verification_id": old["id"]}, headers=auth(tokens["op"])).json()
    t0 = time.time()
    while r["state"] not in ("succeeded", "failed") and time.time() - t0 < 60:
        time.sleep(0.2)
        r = client.get(f"/api/jobs/{r['job_id']}").json()
    assert r["state"] == "failed" and r["error"]["code"] == "BASELINE_CHANGED"

    # Reference check against v1.1, then the bumped camera.
    v1 = make_session(client, tokens, "verification", demo / "verification", main, targets)
    assert wait_job(client, client.post("/api/verify", json={"session_id": v1}, headers=auth(tokens["op"])).json())["result"]["counts"]["moved"] == 0
    v2 = make_session(client, tokens, "verification", demo / "verification_moved", main, targets)
    vid = wait_job(client, client.post("/api/verify", json={"session_id": v2}, headers=auth(tokens["op"])).json())["result"]["verification_id"]
    plan = client.post("/api/spatial/plan", json={"verification_id": vid}).json()
    assert plan["ok"] and list(plan["updated"]) == ["CAM_02"], plan
    assert client.post("/api/spatial/update", json={"verification_id": vid}).status_code == 401  # needs a login
    j = wait_job(client, client.post("/api/spatial/update", json={"verification_id": vid}, headers=auth(tokens["op"])).json())
    res = j["result"]
    assert res["rig_version"] == "1.2" and list(res["updated"]) == ["CAM_02"]
    assert res["updated"]["CAM_02"]["d_trans_mm"] == pytest.approx(10.0, abs=2.0)

    # The draft re-poses CAM_02 only; the baseline stays approved until a person approves the draft.
    draft = client.get(f"/api/profiles/{res['profile_id']}").json()
    base = client.get("/api/profiles/active").json()
    assert draft["status"] == "draft" and base["rig_version"] == "1.1"
    d_c = {c["camera_id"]: c for c in draft["document"]["cameras"]}
    b_c = {c["camera_id"]: c for c in base["document"]["cameras"]}
    for c in ("CAM_01", "CAM_03", "CAM_04"):
        assert d_c[c]["R"] == b_c[c]["R"] and d_c[c]["t"] == b_c[c]["t"] and d_c[c]["K"] == b_c[c]["K"]
    assert d_c["CAM_02"]["t"] != b_c["CAM_02"]["t"] and d_c["CAM_02"]["K"] == b_c["CAM_02"]["K"]
    assert draft["extra"]["spatial_update"]["verification_id"] == vid
    new_pairs = client.get("/api/spatial/pairs", params={"profile_id": res["profile_id"]}).json()
    changed = {(p["a"], p["b"]) for p, q in zip(new_pairs, pairs) if p["T_a_b"] != q["T_a_b"]}
    assert changed == {("CAM_01", "CAM_02"), ("CAM_02", "CAM_03"), ("CAM_02", "CAM_04")}
    assert client.get("/api/spatial/watch").json()["enabled"] is False
    assert client.post("/api/spatial/watch", json={"enabled": True}, headers=auth(tokens["op"])).status_code == 403


def board_ids_existing(client) -> dict:
    return {b["board_id"]: b["id"] for b in client.get("/api/boards").json()}


def test_websocket_hello(client):
    with client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "hello"


def test_error_body_shape(client):
    r = client.get("/api/profiles/99999")
    assert r.status_code == 404
    assert set(r.json()["error"]) == {"code", "message", "details"}
    r = client.post("/api/cameras/CAM_01/clips/download", json={"session_id": "x", "clips": []}, headers=auth(client.post("/api/auth/login", json={"name": "admin", "password": "admin-pass"}).json()["access_token"]))
    assert r.status_code == 501 and r.json()["error"]["code"] == "CLIP_DOWNLOAD_UNAVAILABLE"


def test_record_checks_sync_first(client, tokens):
    """Spec 6: Record refuses an unsynchronised rig unless the operator forces it (logged)."""
    s = client.get("/api/sync").json()
    assert s["state"] == "unsynchronised" and not s["ok_to_record"] and "UNREACHABLE" in s["blocking"]
    r = client.post("/api/cameras/record", json={"camera_ids": ["CAM_01", "CAM_02"], "recording": True}, headers=auth(tokens["op"]))
    assert r.status_code == 409
    err = r.json()["error"]
    assert err["code"] == "SYNC_NOT_READY" and err["details"]["sync"]["cameras"][0]["camera_id"] == "CAM_01"
    # Forced: the record command is sent (cameras here are unreachable, so each reports a failure).
    r = client.post("/api/cameras/record", json={"camera_ids": ["CAM_01"], "recording": True, "force": True}, headers=auth(tokens["op"]))
    assert r.status_code == 200 and r.json()["results"][0]["ok"] is False
    # Stopping is never blocked.
    assert client.post("/api/cameras/record", json={"camera_ids": ["CAM_01"], "recording": False}, headers=auth(tokens["op"])).status_code == 200
