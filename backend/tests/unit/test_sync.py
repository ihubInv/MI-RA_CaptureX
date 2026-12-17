"""Frame-level sync: the rig sync verdict and the flash detector (spec 6)."""
from __future__ import annotations

import numpy as np
import pytest

from vrcs.acquisition.clip_sync import detect_flash
from vrcs.camera.sync_check import evaluate as _evaluate

T0 = 1_700_000_000.0


def evaluate(probes, cfg=None):
    """Hardware sync rules (genlock + shared timecode required) unless the test turns software sync on."""
    return _evaluate(probes, {"software_sync": False, **(cfg or {})})


def probe(cid, tc, at=T0, locked=True, src="External", fps="30", shutter=48, codec="ProRes:HQ", rtt=5.0, reachable=True):
    return {"camera_id": cid, "reachable": reachable, "timecode": tc, "timecode_at": at, "rtt_ms": rtt,
            "frame_rate": fps, "codec": codec, "shutter_speed": shutter, "shutter_angle": None,
            "timecode_source": src, "reference_locked": locked}


def codes(report, cid):
    return {i["code"] for i in next(c for c in report.to_dict()["cameras"] if c["camera_id"] == cid)["issues"]}


def test_genlocked_rig_is_frame_locked():
    r = evaluate([probe(f"CAM_{i:02d}", "10:00:00:00") for i in range(1, 17)])
    assert r.state == "frame_locked" and r.ok_to_record


def test_readings_are_corrected_for_when_they_were_taken():
    # CAM_02 was read 0.5 s later, so its timecode is 15 frames later: still the same clock.
    r = evaluate([probe("CAM_01", "10:00:00:00"), probe("CAM_02", "10:00:00:15", at=T0 + 0.5), probe("CAM_03", "10:00:00:00")])
    assert r.state == "frame_locked", r.summary
    assert max(abs(c.offset_frames) for c in r.cameras) < 0.5


def test_clock_offset_is_reported_in_frames():
    r = evaluate([probe("CAM_01", "10:00:00:00"), probe("CAM_02", "10:00:00:03"), probe("CAM_03", "10:00:00:00")])
    assert not r.ok_to_record and "TC_MISMATCH" in codes(r, "CAM_02")
    assert next(c.offset_frames for c in r.cameras if c.camera_id == "CAM_02") == pytest.approx(3)


def test_free_running_cameras_like_the_lab_today():
    r = evaluate([probe("CAM_01", "17:29:22:17", locked=False, src="TimeOfDay", codec="BRaw:8_1"),
                  probe("CAM_02", "17:28:55:05", locked=False, src="TimeOfDay", codec="BRaw:8_1")])
    d = r.to_dict()
    assert d["state"] == "unsynchronised" and not d["ok_to_record"]
    assert {"NOT_GENLOCKED", "TC_NOT_SHARED", "TC_MISMATCH", "BRAW"} <= codes(r, "CAM_01")
    assert "BRAW" not in d["blocking"]  # a warning, not a reason to refuse
    assert any("timecode spread 822 frames (27.40 s)" in s for s in d["summary"])


def test_format_mismatch_and_unreachable():
    r = evaluate([probe("CAM_01", "10:00:00:00"), probe("CAM_02", "10:00:00:00", fps="25"),
                  probe("CAM_03", "10:00:00:00", shutter=60), probe("CAM_04", "10:00:00:00"),
                  probe("CAM_05", None, reachable=False)])
    assert "FPS_MISMATCH" in codes(r, "CAM_02") and "SHUTTER_MISMATCH" in codes(r, "CAM_03")
    assert codes(r, "CAM_05") == {"UNREACHABLE"} and not r.ok_to_record


def test_timecode_only_rig_when_genlock_not_required():
    probes = [probe(f"CAM_{i:02d}", "10:00:00:00", locked=False) for i in range(1, 5)]
    r = evaluate(probes, {"require_genlock": False})
    assert r.state == "timecode_matched" and r.ok_to_record


def test_software_sync_lets_free_running_cameras_record():
    lab = [probe("CAM_01", "17:29:22:17", locked=False, src="TimeOfDay"),
           probe("CAM_02", "17:28:55:05", locked=False, src="TimeOfDay")]
    r = _evaluate(lab, {"software_sync": True})
    d = r.to_dict()
    assert d["state"] == "software_sync" and d["ok_to_record"] and d["blocking"] == []
    assert {"NOT_GENLOCKED", "TC_NOT_SHARED", "TC_MISMATCH"} <= codes(r, "CAM_01")  # still reported
    # An unreadable timecode or a different frame rate still blocks: the clock method needs them.
    r = _evaluate(lab + [probe("CAM_03", None, locked=False, src="TimeOfDay")], {"software_sync": True})
    assert r.state == "unsynchronised" and "TC_UNREADABLE" in r.to_dict()["blocking"]
    r = _evaluate(lab + [probe("CAM_03", "17:29:00:00", locked=False, src="TimeOfDay", fps="25")], {"software_sync": True})
    assert not r.ok_to_record and "FPS_MISMATCH" in r.to_dict()["blocking"]


def test_midnight_wrap():
    r = evaluate([probe("CAM_01", "23:59:59:29"), probe("CAM_02", "00:00:00:00"), probe("CAM_03", "23:59:59:29")])
    assert next(c.offset_frames for c in r.cameras if c.camera_id == "CAM_02") == pytest.approx(1)


# -- flash detector -----------------------------------------------------------------------
def trace_with_flash(n=300, at=120, base=80.0, rise=60.0, lead=0.0, noise=0.6, seed=0):
    rng = np.random.default_rng(seed)
    t = base + rng.normal(0, noise, n) + 0.01 * np.arange(n)  # slow drift, e.g. clouds
    t[at] += rise
    t[at + 1] += rise * 0.3  # afterglow
    if lead:
        t[at - 1] += rise * lead
    return t


def test_flash_frame_found():
    h = detect_flash(trace_with_flash(at=120))
    assert h.frame == 120 and not h.ambiguous and h.score > 20


def test_flash_straddling_two_frames_picks_the_brighter_one():
    assert detect_flash(trace_with_flash(at=120, lead=0.3)).frame == 120
    h = detect_flash(trace_with_flash(at=120, lead=0.7))
    assert h.frame == 119 and h.lead_fraction == pytest.approx(0.0, abs=0.05)


def test_no_flash_and_two_flashes():
    assert detect_flash(trace_with_flash(rise=0.0)).frame is None
    t = trace_with_flash(at=60)
    t[200] += 55.0
    assert detect_flash(t).ambiguous
