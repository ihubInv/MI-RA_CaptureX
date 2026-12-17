"""Live view: pointing cameras at the VRCS receiver, and what the firmware refuses."""
from __future__ import annotations

import asyncio

import httpx

from vrcs.camera import livestream as ls
from vrcs.camera.blackmagic_api import BlackmagicCamera
from vrcs.camera.simulator import create_app

BASE = "http://sim"


def cam(http, cid="CAM_01"):
    return BlackmagicCamera(cid, base_url=f"{BASE}/sim/{cid}/control/api/v1", client=http)


def run(coro):
    return asyncio.run(coro)


def with_sim(fn, count=2):
    app = create_app(count)

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as http:
            return await fn(http, app)

    return run(go())


def test_platform_file_names_the_camera():
    xml = ls.platform_xml("CAM_07", "192.168.50.100")
    assert "<url>rtmp://192.168.50.100:1935/live/CAM_07</url>" in xml
    assert "<name>VRCS Live</name>" in xml and "<name>VRCS Preview</name>" in xml and 'fps="30"' in xml


def test_start_survives_the_first_platform_400_and_points_at_vrcs():
    async def t(http, app):
        r = await ls.start(cam(http), "192.168.50.100")
        assert r["ok"] and r["status"] == "Streaming" and r["points_at_vrcs"], r
        sim = app.state.cameras["CAM_01"]
        assert "live/CAM_01" in sim.custom_platforms["VRCS.xml"]
        assert sim.active_platform["platform"] == "VRCS Live"
        again = await ls.start(cam(http), "192.168.50.100")
        assert again["ok"] and again["action"] == "already_streaming"

    with_sim(t)


def test_never_starts_towards_another_platform():
    async def t(http, app):
        sim = app.state.cameras["CAM_01"]
        # Already streaming to YouTube (started on the camera): VRCS must not take it over.
        sim.stream_status = "Connecting"
        r = await ls.start(cam(http), "192.168.50.100")
        assert not r["ok"] and r["action"] == "already_streaming" and "stop it on the camera" in r["message"]
        # A camera that never accepts the VRCS platform is not started at all.
        sim.stream_status = "Idle"

        async def bad_put(*a, **k):
            from vrcs.camera.blackmagic_api import CameraAPIError
            raise CameraAPIError("CAM_01", "/livestreams/0/activePlatform", 400, "Invalid server")

        ls_configure = ls.configure

        async def quick(*a, **k):
            return await ls_configure(*a, **{**k, "wait_s": 0.3, "poll_s": 0.05})

        ls.configure = quick  # type: ignore[assignment]
        c = cam(http)
        c.put = bad_put  # type: ignore[method-assign]
        r = await ls.start(c, "192.168.50.100")  # gives up after its wait, without starting
        assert not r["ok"] and "kept platform" in r["message"]
        assert sim.stream_status == "Idle"
        ls.configure = ls_configure  # type: ignore[assignment]

    with_sim(t)


def test_stop_reports_the_firmware_refusal():
    async def t(http, app):
        await ls.start(cam(http), "192.168.50.100")
        r = await ls.stop(cam(http))
        assert not r["ok"] and r["refused"] and "power-cycle" in r["message"]
        app.state.cameras["CAM_01"].stream_stop_refused = False  # a firmware that allows it
        r = await ls.stop(cam(http))
        assert r["ok"] and r["status"] == "Idle"
        assert (await ls.stop(cam(http)))["message"] == "not streaming"

    with_sim(t)


def test_camera_view_finds_the_picture_by_publisher_address():
    mtx = {"running": True, "paths": {"live": {"online": True}, "live/CAM_02": {"online": True}},
           "publishers": {"192.168.50.2": "live", "192.168.50.3": "live/CAM_02"}}
    v1 = ls.camera_view("CAM_01", "192.168.50.2", mtx)
    assert v1["online"] and v1["path"] == "live" and v1["unexpected_path"]
    v2 = ls.camera_view("CAM_02", "192.168.50.3", mtx)
    assert v2["path"] == "live/CAM_02" and not v2["unexpected_path"]
    v3 = ls.camera_view("CAM_03", "192.168.50.4", mtx)
    assert not v3["online"] and v3["path"] is None
