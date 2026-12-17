"""Rig setup: who may use it, matching found cameras to the inventory, probing one IP, saving the list."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
import yaml
from fastapi.testclient import TestClient

INV = """network:
  workstation_ip: "10.9.0.100"
  subnet_mask: "255.255.255.0"
cameras:
  - {id: CAM_01, ip: "10.9.0.2", mac: "7c:2e:0d:00:00:01", mount_label: "Ring A, 0 deg", lens: {model: "L35", focal_mm: 35}}
  - {id: CAM_02, ip: "10.9.0.3", mount_label: "Ring A, 45 deg"}
"""


@pytest.fixture(scope="module")
def mp():
    m = pytest.MonkeyPatch()
    yield m
    m.undo()


@pytest.fixture(scope="module")
def env(tmp_path_factory, mp):
    root = tmp_path_factory.mktemp("root")
    inv = root / "cameras.yaml"
    inv.write_text(INV, encoding="utf-8")
    mp.setenv("VRCS_DATA_ROOT", str(root))
    mp.setenv("VRCS_JWT_SECRET", "test-secret")
    mp.setenv("VRCS_BOOTSTRAP_ADMIN_PASSWORD", "admin-pass")
    from vrcs.api.app import create_app

    app = create_app(db_url=f"sqlite:///{(root / 'test.sqlite3').as_posix()}", start_poller=False, inventory_path=inv)
    with TestClient(app) as c:
        tok = c.post("/api/auth/login", json={"name": "admin", "password": "admin-pass"}).json()["access_token"]
        yield c, {"Authorization": f"Bearer {tok}"}, inv


def test_guard_and_status(env):
    from vrcs.camera.discovery import local_request

    c, auth, _ = env
    s = c.get("/api/setup/status").json()
    assert s["configured"] and s["workstation_ip"] == "10.9.0.100" and s["cameras"] == 2 and s["with_mac"] == 1
    assert s["local"] is False and s["can_setup"] is False  # TestClient is not 127.0.0.1
    assert c.get("/api/setup/status", headers=auth).json()["can_setup"] is True
    r = c.post("/api/setup/scan", json={})
    assert r.status_code == 401 and r.json()["error"]["code"] == "LOGIN_REQUIRED"
    assert local_request("127.0.0.1") and local_request("::1") and not local_request("192.168.50.20") and not local_request(None)


def test_scan_matches_by_mac_then_ip(env, monkeypatch):
    from vrcs.camera import discovery

    c, auth, _ = env

    async def fake_scan(network, exclude=None, **_k):
        assert network == "10.9.0.0/24" and exclude == ["10.9.0.100"]
        return {"network": network, "scanned": 253, "answered": 3, "cameras": [
            {"ip": "10.9.0.7", "mac": "7c:2e:0d:00:00:01", "product": "PYXIS 6K"},  # CAM_01 moved to .7
            {"ip": "10.9.0.3", "mac": "7c:2e:0d:00:00:02", "product": "PYXIS 6K"},  # CAM_02 by IP
            {"ip": "10.9.0.9", "mac": "7c:2e:0d:00:00:09", "product": "PYXIS 6K"},  # new body
        ]}

    monkeypatch.setattr(discovery, "scan", fake_scan)
    r = c.post("/api/setup/scan", json={}, headers=auth)
    assert r.status_code == 200, r.text
    cams = {x["ip"]: x for x in r.json()["cameras"]}
    assert cams["10.9.0.7"]["known_id"] == "CAM_01" and cams["10.9.0.7"]["match"] == "mac" and cams["10.9.0.7"]["ip_changed"]
    assert cams["10.9.0.3"]["known_id"] == "CAM_02" and cams["10.9.0.3"]["match"] == "ip"
    assert cams["10.9.0.9"]["known_id"] is None and cams["10.9.0.9"]["suggested_id"] == "CAM_03"
    assert r.json()["missing"] == []


class _Cam(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = {"/control/api/v1/system/product": {"productName": "PYXIS 6K", "deviceName": "PYXIS 6K", "softwareVersion": "10.1"},
                "/control/api/v1/camera/id": {"id": 7},
                "/control/api/v1/transports/0/record": {"recording": False}}.get(self.path)
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body or {}).encode())

    def log_message(self, *a):
        pass


def test_probe_identifies_a_camera():
    import asyncio

    from vrcs.camera import discovery

    srv = HTTPServer(("127.0.0.1", 0), _Cam)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{srv.server_port}/control/api/v1"
        info = asyncio.run(discovery.probe("127.0.0.1", base=base))
        assert info["product"] == "PYXIS 6K" and info["software"] == "10.1" and info["camera_number"] == 7 and info["recording"] is False
    finally:
        srv.shutdown()
    with pytest.raises(discovery.SetupError) as e:
        asyncio.run(discovery.probe("not-an-ip"))
    assert e.value.code == "BAD_IP"
    with pytest.raises(discovery.SetupError):
        discovery.hosts_of("10.0.0.0/16")  # too big to scan
    assert len(discovery.hosts_of("192.168.50.0/24")) == 254


def test_save_validates_and_keeps_details(env):
    c, auth, inv = env
    bad = c.put("/api/setup/cameras", headers=auth, json={"cameras": [
        {"id": "CAM_01", "ip": "10.9.0.2"}, {"id": "CAM_01", "ip": "10.9.0.2"}, {"id": "CAM 3", "ip": "10.8.0.4"},
        {"id": "CAM_04", "ip": "10.9.0.100"}]})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "BAD_CAMERA_LIST"
    probs = " ".join(bad.json()["error"]["details"]["problems"])
    assert "used twice" in probs and "outside" in probs and "workstation's own IP" in probs and "letters" in probs
    assert yaml.safe_load(inv.read_text(encoding="utf-8"))["cameras"][0]["ip"] == "10.9.0.2"  # untouched

    r = c.put("/api/setup/cameras", headers=auth, json={"cameras": [
        {"id": "CAM_01", "ip": "10.9.0.7", "mac": "7C:2E:0D:00:00:01"}, {"id": "CAM_03", "ip": "10.9.0.9", "mac": "7c:2e:0d:00:00:09"}]})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["added"] == ["CAM_03"] and j["changed"] == ["CAM_01"] and j["removed"] == ["CAM_02"] and j["backup"].startswith("cameras_")
    saved = yaml.safe_load(inv.read_text(encoding="utf-8"))
    one = saved["cameras"][0]
    assert one["ip"] == "10.9.0.7" and one["mac"] == "7c:2e:0d:00:00:01" and one["mount_label"] == "Ring A, 0 deg" and one["lens"]["model"] == "L35"
    assert saved["network"]["workstation_ip"] == "10.9.0.100"
    assert (inv.parent / "backups" / j["backup"]).exists()
    st = c.app.state.vrcs
    assert [x.id for x in st.inventory.cameras] == ["CAM_01", "CAM_03"]
    cams = {x["id"]: x for x in c.get("/api/cameras", headers=auth).json()}
    assert cams["CAM_01"]["ip"] == "10.9.0.7" and "CAM_03" in cams
