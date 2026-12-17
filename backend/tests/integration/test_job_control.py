"""One job per session at a time, and stopping jobs (queued or running)."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

CAMS = ["CAM_01", "CAM_02"]


@pytest.fixture(scope="module")
def mp():
    m = pytest.MonkeyPatch()
    yield m
    m.undo()


@pytest.fixture(scope="module")
def client(tmp_path_factory, mp):
    root = tmp_path_factory.mktemp("root")
    inv = root / "cameras.yaml"
    inv.write_text("cameras:\n" + "".join(f"  - {{id: {c}, ip: '10.9.0.{i + 1}'}}\n" for i, c in enumerate(CAMS)), encoding="utf-8")
    mp.setenv("VRCS_DATA_ROOT", str(root))
    mp.setenv("VRCS_JWT_SECRET", "test-secret")
    mp.setenv("VRCS_BOOTSTRAP_ADMIN_PASSWORD", "admin-pass")
    from vrcs.api.app import create_app

    app = create_app(db_url=f"sqlite:///{(root / 'test.sqlite3').as_posix()}", start_poller=False, inventory_path=inv)
    with TestClient(app) as c:
        tok = c.post("/api/auth/login", json={"name": "admin", "password": "admin-pass"}).json()["access_token"]
        c.headers.update({"Authorization": f"Bearer {tok}"})
        yield c


def _session(client) -> str:
    boards = client.get("/api/boards").json()
    r = client.post("/api/sessions", json={"type": "extrinsic", "camera_ids": CAMS, "board_id": boards[0]["id"],
                                           "capture_metadata": False})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_one_job_per_session_and_cancel_queued(client):
    from vrcs.db import models as m
    from vrcs.jobs.runner import _create_job, execute_job

    st = client.app.state.vrcs
    sid = _session(client)
    jid = _create_job(st.db, "extract", {"session_id": sid, "every": 10}, None)  # queued, not started
    r = client.post(f"/api/sessions/{sid}/fetch-take", json={"take_id": "TAKE_X"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "SESSION_BUSY"
    assert client.post(f"/api/sessions/{sid}/extract", json={}).status_code == 409
    other = _session(client)  # another session is not blocked
    assert client.post(f"/api/sessions/{other}/detect", json={}).status_code == 200

    r = client.post(f"/api/jobs/{jid}/cancel")
    assert r.status_code == 200 and r.json()["state"] == "cancelled"
    execute_job(st.db, st.hub, jid)  # the pool reaching it later must not run it
    with st.db.session() as s:
        assert s.get(m.Job, jid).state == "cancelled"
    assert client.post(f"/api/jobs/{jid}/cancel").status_code == 409
    assert client.post(f"/api/sessions/{sid}/extract", json={}).status_code == 200  # free again


def test_running_job_stops_at_next_check(client):
    from vrcs.db import models as m
    from vrcs.jobs import runner

    st = client.app.state.vrcs
    seen = {}

    def slow(ctx):
        runner.request_cancel(ctx.job_id)  # as if the operator pressed Cancel meanwhile
        seen["cancelled"] = ctx.cancelled()
        ctx.check_cancel()
        return {"never": True}

    runner.HANDLERS["_test_slow"] = slow
    try:
        jid = runner._create_job(st.db, "_test_slow", {}, None)
        runner.execute_job(st.db, st.hub, jid)
    finally:
        del runner.HANDLERS["_test_slow"]
    with st.db.session() as s:
        j = s.get(m.Job, jid)
        assert seen["cancelled"] and j.state == "cancelled" and j.error["code"] == "CANCELLED"
    assert jid not in runner.CANCEL_REQUESTED


def test_delete_session(client):
    from vrcs.db import models as m
    from vrcs.jobs.runner import _create_job

    st = client.app.state.vrcs
    sid = _session(client)
    folder = st.sessions.path(sid)
    (folder / "frames" / "CAM_01").mkdir(parents=True, exist_ok=True)
    (folder / "frames" / "CAM_01" / "000001.png").write_bytes(b"x")

    jid = _create_job(st.db, "extract", {"session_id": sid}, None)  # busy: refused
    r = client.delete(f"/api/sessions/{sid}")
    assert r.status_code == 409 and r.json()["error"]["code"] == "SESSION_BUSY"
    client.post(f"/api/jobs/{jid}/cancel")

    with st.db.session() as s:  # an input of a calibration: refused
        s.add(m.Profile(kind="rig", rig_version="v9.9", status="draft", sessions=[sid]))
    r = client.delete(f"/api/sessions/{sid}")
    assert r.status_code == 409 and r.json()["error"]["code"] == "SESSION_IN_USE"
    with st.db.session() as s:
        s.delete(s.query(m.Profile).filter_by(rig_version="v9.9").one())  # a draft can be dropped

    r = client.delete(f"/api/sessions/{sid}")
    assert r.status_code == 200 and r.json()["deleted"] == sid and r.json()["files_left"] == []
    assert not folder.exists()
    assert client.get(f"/api/sessions/{sid}").status_code == 404
    with st.db.session() as s:
        assert s.get(m.Session, sid) is None
        assert not s.query(m.SessionCamera).filter_by(session_id=sid).count()
        assert s.query(m.AuditLog).filter_by(action="session_delete", entity_id=sid).count() == 1
