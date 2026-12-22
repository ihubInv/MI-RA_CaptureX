"""Before Record, every camera gets the same live-stream state (record_timing.py): idle ones are started."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx

from vrcs.api import routes_cameras, routes_live
from vrcs.camera.blackmagic_api import BlackmagicCamera
from vrcs.camera.simulator import create_app

BASE = "http://sim"


def _run(fn, count=3):
    app = create_app(count)

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as http:
            return await fn(http, app)

    return asyncio.run(go())


def _patch(monkeypatch, http, mtx_running=True):
    monkeypatch.setattr(routes_cameras, "_client",
                        lambda st, cid: BlackmagicCamera(cid, base_url=f"{BASE}/sim/{cid}/control/api/v1", client=http))

    async def mtx(cfg, root):
        return {"running": mtx_running, "error": None if mtx_running else "not running"}

    monkeypatch.setattr(routes_live, "ensure_mediamtx", mtx)
    return SimpleNamespace(inventory=SimpleNamespace(network={"workstation_ip": "192.168.50.100"}), root=None)


def test_mixed_state_starts_the_idle_cameras(monkeypatch):
    async def t(http, app):
        st = _patch(monkeypatch, http)
        app.state.cameras["CAM_01"].stream_status = "Streaming"  # already streaming (to CaptureX)
        app.state.cameras["CAM_01"].active_platform = {"platform": "VRCS Live", "server": "CAM_01", "quality": "VRCS Preview"}
        out = await routes_cameras._uniform_streams(st, ["CAM_01", "CAM_02", "CAM_03"], wait_s=5)
        assert out["mode"] == "streaming" and sorted(out["started"]) == ["CAM_02", "CAM_03"]
        assert not out["mixed"] and out["still_idle"] == []
        assert all(app.state.cameras[c].stream_status == "Streaming" for c in ("CAM_02", "CAM_03"))

    _run(t)


def test_all_idle_or_all_streaming_is_left_alone(monkeypatch):
    async def t(http, app):
        st = _patch(monkeypatch, http)
        out = await routes_cameras._uniform_streams(st, ["CAM_01", "CAM_02", "CAM_03"], wait_s=1)
        assert out["mode"] == "idle" and out["started"] == [] and not out["mixed"]
        assert all(c.stream_status == "Idle" for c in app.state.cameras.values())

    _run(t)


def test_receiver_down_reports_mixed(monkeypatch):
    async def t(http, app):
        st = _patch(monkeypatch, http, mtx_running=False)
        app.state.cameras["CAM_01"].stream_status = "Streaming"
        out = await routes_cameras._uniform_streams(st, ["CAM_01", "CAM_02"], wait_s=1)
        assert out["mixed"] and out["still_idle"] == ["CAM_02"]

    _run(t, count=2)
