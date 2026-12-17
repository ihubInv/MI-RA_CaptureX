"""Camera comms against the simulator: contract with the firmware OpenAPI shapes (spec 6, 17)."""

import asyncio

import httpx
import pytest

from vrcs.camera.blackmagic_api import BlackmagicCamera, record_many
from vrcs.camera.poller import Health, HealthTracker, Poller
from vrcs.camera.simulator import create_app
from vrcs.config import CameraConfig

BASE = "http://sim"


def client_for(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE)


def cfg(i):
    cid = f"CAM_{i:02d}"
    return CameraConfig(cid, f"10.0.0.{i}", api_base=f"{BASE}/sim/{cid}/control/api/v1")


def run(coro):
    return asyncio.run(coro)


def test_snapshot_reads_lens_format_and_sync():
    app = create_app(2)

    async def go():
        async with client_for(app) as http:
            cam = BlackmagicCamera("CAM_01", base_url=f"{BASE}/sim/CAM_01/control/api/v1", client=http)
            s = await cam.snapshot()
            assert s.ok and s.firmware == "9.6" and s.product_name == "Blackmagic PYXIS 6K"
            assert s.resolution == [6048, 4032] and s.frame_rate == "25" and s.codec == "ProRes:HQ"
            assert s.lens.focus_normalised == pytest.approx(0.42) and s.lens.zoom_mm == 35.0
            assert s.reference_locked is True and s.timecode_source == "External"
            assert s.recording is False

    run(go())


def test_record_many_uses_post_and_lists_clips():
    app = create_app(3)

    async def go():
        async with client_for(app) as http:
            cams = [BlackmagicCamera(f"CAM_0{i}", base_url=f"{BASE}/sim/CAM_0{i}/control/api/v1", client=http) for i in (1, 2, 3)]
            res = await record_many(cams, True)
            assert all(r["ok"] for r in res) and all("offset_ms" in r for r in res)
            assert all(app.state.cameras[c.cam_id].recording for c in cams)
            res = await record_many(cams, False)
            assert all(r["ok"] for r in res)
            clips = await cams[0].clips()
            assert len(clips) == 1 and clips[0]["filePath"].endswith(".mov") and clips[0]["frameCount"] >= 1

    run(go())


def test_health_tracker_rules():
    t = HealthTracker(fail_count=3)
    assert t.update(True, True) == Health.ONLINE
    assert t.update(True, False) == Health.ONLINE  # one API failure is not yet Degraded
    t.update(True, False)
    assert t.update(True, False) == Health.DEGRADED
    assert t.update(True, True) == Health.ONLINE
    t.update(False, False)
    t.update(False, False)
    assert t.update(False, False) == Health.OFFLINE


def test_poller_offline_degraded_and_optics():
    app = create_app(3)
    events = []

    async def on_status(st, changed):
        events.append((st.camera_id, st.state, changed, st.optics_changed))

    async def go():
        async with client_for(app) as http:
            baseline = {"CAM_03": {"focus_normalised": 0.42, "zoom_mm": 35.0}}
            p = Poller([cfg(1), cfg(2), cfg(3)], on_status, fail_count=3, baseline_lens=lambda: baseline, client=http)
            out = await p.poll_all()
            assert all(s.state == Health.ONLINE for s in out.values())
            app.state.cameras["CAM_01"].offline = True
            app.state.cameras["CAM_02"].api_error = True
            app.state.cameras["CAM_03"].focus = 0.50
            for _ in range(3):
                out = await p.poll_all()
            assert out["CAM_01"].state == Health.OFFLINE
            assert out["CAM_02"].state == Health.DEGRADED
            assert out["CAM_03"].state == Health.ONLINE and out["CAM_03"].optics_changed
            assert "focus" in out["CAM_03"].optics_reasons[0]
            await p.stop()

    run(go())
    changed = [(c, s) for c, s, ch, _ in events if ch]
    assert ("CAM_01", Health.OFFLINE) in changed and ("CAM_02", Health.DEGRADED) in changed


def test_sync_probe_and_rig_verdict():
    """Spec 6: genlock + shared timecode -> frame_locked; one camera off its clock -> blocked."""
    from vrcs.camera.sync_check import evaluate

    app = create_app(4)

    async def probe_all(http):
        cams = [BlackmagicCamera(f"CAM_0{i}", base_url=f"{BASE}/sim/CAM_0{i}/control/api/v1", client=http) for i in (1, 2, 3, 4)]
        return await asyncio.gather(*(c.sync_probe() for c in cams))

    async def go():
        async with client_for(app) as http:
            r = evaluate(await probe_all(http))
            assert r.state == "frame_locked" and r.ok_to_record, r.summary
            assert all(abs(c.offset_frames) <= 1 for c in r.cameras)
            # CAM_03 loses genlock and drifts 12 frames on its own clock.
            await http.post("/sim/CAM_03/_fault", json={"locked": False, "tc_source": "TimeOfDay", "tc_offset_frames": 12})
            # CAM_04 records at a different rate.
            await http.post("/sim/CAM_04/_fault", json={"frame_rate": "30"})
            r = evaluate(await probe_all(http))
            assert r.state == "unsynchronised" and not r.ok_to_record
            by = {c.camera_id: {i.code for i in c.issues} for c in r.cameras}
            assert {"NOT_GENLOCKED", "TC_NOT_SHARED", "TC_MISMATCH"} <= by["CAM_03"]
            assert "FPS_MISMATCH" in by["CAM_04"] and by["CAM_01"] == set()
            off = next(c.offset_frames for c in r.cameras if c.camera_id == "CAM_03")
            assert off == pytest.approx(12, abs=1.5)

    run(go())


def test_clock_measurement_against_simulated_cameras():
    """Software sync: VRCS pins each camera's own clock to a few ms by timing timecode reads."""
    from vrcs.camera.clock_sync import measure_rig

    app = create_app(3)

    async def go():
        async with client_for(app) as http:
            # Own clocks: CAM_02 12.3 ms ahead of CAM_01, CAM_03 27.4049 s behind.
            await http.post("/sim/CAM_02/_fault", json={"clock_offset_s": 0.0123})
            await http.post("/sim/CAM_03/_fault", json={"clock_offset_s": -27.4049, "tc_source": "TimeOfDay"})
            cams = [BlackmagicCamera(f"CAM_0{i}", base_url=f"{BASE}/sim/CAM_0{i}/control/api/v1", client=http) for i in (1, 2, 3)]
            r = await measure_rig(cams, 25.0, 0.5)
            assert all(x.ok and x.ticks >= 5 for x in r.values()), {c: x.to_dict() for c, x in r.items()}
            d2 = r["CAM_02"].offset_s - r["CAM_01"].offset_s
            d3 = r["CAM_03"].offset_s - r["CAM_01"].offset_s
            tol2 = (r["CAM_01"].uncertainty_ms + r["CAM_02"].uncertainty_ms) / 1000 + 0.002
            assert abs(d2 - 0.0123) < tol2
            assert abs((d3 + 27.4049 + 43200) % 86400 - 43200) < 0.01  # time-of-day clock: modulo 24 h

    run(go())
