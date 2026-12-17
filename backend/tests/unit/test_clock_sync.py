"""Software clock sync: estimating a camera clock from timed timecode reads (spec 6)."""
from __future__ import annotations

import math
import random

import pytest

from vrcs.acquisition.clip_sync import Alignment, clock_alignment
from vrcs.acquisition.frame_extract import frames_to_timecode, timecode_to_frames
from vrcs.acquisition.takes import find_take
from vrcs.camera.clock_sync import ClockModel, ClockReading, estimate_offset, fit_model

FPS = 30.0


def readings(offset, n=150, t0=1_700_000_000.0, rtt=(0.002, 0.006), seed=0, drift=0.0, fps=FPS):
    """Back-to-back reads of a camera whose clock = t + offset (+ drift), answered at a random point of each RTT."""
    rng = random.Random(seed)
    out, t = [], t0
    for _ in range(n):
        d = rng.uniform(*rtt)
        at = t + rng.uniform(0, d)  # when the camera actually looked at its clock
        cam = at + offset + drift * (at - t0)
        out.append((t, t + d, int(math.floor(cam * fps)) % (24 * 3600 * int(fps))))
        t += d + 0.0005
    return out


def day_err(a, b):
    return abs(((a - b) + 43200) % 86400 - 43200)


@pytest.mark.parametrize("offset", [-62994.7713, 0.0123, 27.4049])
def test_offset_pinned_to_a_few_ms(offset):
    est = estimate_offset(readings(offset), FPS)
    assert est["method"] == "edges" and est["ticks"] > 10
    err = day_err(est["offset_s"], offset)  # timecode is time of day: offsets agree modulo 24 h
    assert err < 0.004
    assert est["uncertainty_ms"] < 4.0
    assert err * 1000 <= est["uncertainty_ms"] + 1e-6


def test_slow_replies_still_bounded_and_midnight_wrap():
    # 40 ms round trips (a busy camera) and a clock crossing midnight during the reads.
    off = 86400 - (1_700_000_000.0 % 86400) - 0.5
    est = estimate_offset(readings(off, n=60, rtt=(0.02, 0.04)), FPS)
    assert est["offset_s"] is not None
    assert day_err(est["offset_s"], off) < 0.03


def test_stopped_timecode_is_rejected():
    s = [(1000.0 + k * 0.01, 1000.0 + k * 0.01 + 0.002, 1234) for k in range(30)]
    est = estimate_offset(s, FPS)
    assert est["offset_s"] is None and not est["running"]


def test_drift_from_start_and_stop_readings():
    def r(at, off):
        return ClockReading("CAM_01", at, off, 1.5, FPS, 100, 30, 3.0, "edges")
    m = fit_model([r(1000.0, 5.0), r(1600.0, 5.0 + 600 * 20e-6)])
    assert m.drift == pytest.approx(20e-6) and m.offset_s == pytest.approx(5.0)
    assert m.camera_seconds(1300.0) == pytest.approx(1300.0 + 5.0 + 300 * 20e-6)
    assert m.pc_time(m.camera_seconds(1450.0)) == pytest.approx(1450.0)
    # A wild stop reading (wrong by a second) is not believed as drift.
    assert fit_model([r(1000.0, 5.0), r(1600.0, 6.0)]).drift == 0.0
    assert fit_model([]) is None


def test_clock_alignment_picks_nearest_frames():
    # Three cameras start on scene frames 0, 9 and 23 of a scene that begins at PC time 1000.
    # Their timecode clocks are unrelated (own TimeOfDay) and their sensors sit at different sub-frame phases.
    starts = {"CAM_01": 0, "CAM_02": 9, "CAM_03": 23}
    tcs = {"CAM_01": "17:29:22:17", "CAM_02": "17:28:55:05", "CAM_03": "09:01:00:00"}
    phase = {"CAM_01": 0.004, "CAM_02": -0.006, "CAM_03": 0.0}
    models = {c: ClockModel(timecode_to_frames(tcs[c], FPS) / FPS - (1000 + s / FPS) + phase[c], 0.0, 1000.0, 1.0, 2)
              for c, s in starts.items()}
    offsets, clock, common, notes = clock_alignment({c: 150 for c in starts}, FPS, models, tcs)
    assert offsets == {"CAM_01": 23, "CAM_02": 14, "CAM_03": 0}
    assert common == 150 - 23
    res = {c: v["residual_ms"] for c, v in clock.items()}
    assert res["CAM_03"] == pytest.approx(0, abs=0.01)
    # A clock 4 ms ahead exposes its frames 4 ms earlier than the session instant.
    assert res["CAM_01"] == pytest.approx(-4.0, abs=0.01) and res["CAM_02"] == pytest.approx(6.0, abs=0.01)
    al = Alignment("clock", offsets, common, FPS, clock=clock)
    assert al.synced and al.phase_spread_ms == pytest.approx(10.0)
    assert [al.clip_frame("CAM_02", n) for n in (0, 1, 100)] == [14, 15, 114]
    assert "software clock sync" in al.to_dict()["accuracy"]


def test_clock_alignment_follows_drift():
    # CAM_02's crystal runs 100 ppm fast: after 20000 frames it is 2 frames ahead.
    tcs = {"CAM_01": "10:00:00:00", "CAM_02": "10:00:00:00"}
    m1 = ClockModel(36000.0 - 1000.0, 0.0, 1000.0, 1.0, 2)
    m2 = ClockModel(36000.0 - 1000.0, 100e-6, 1000.0, 1.0, 2)
    offsets, clock, common, notes = clock_alignment({"CAM_01": 30000, "CAM_02": 30000}, FPS, {"CAM_01": m1, "CAM_02": m2}, tcs)
    al = Alignment("clock", offsets, common, FPS, clock=clock)
    assert al.clip_frame("CAM_02", 0) == 0 and al.clip_frame("CAM_02", 20000) == 20002
    assert any("drift" in n for n in notes)


def test_timecode_roundtrip_helper():
    assert frames_to_timecode(timecode_to_frames("17:29:22:17", FPS), FPS) == "17:29:22:17"


def test_find_take_by_clip_name_or_timecode(tmp_path):
    from pathlib import Path
    takes = [
        {"take_id": "TAKE_2", "clips": {"CAM_01": {"name": "A001_C002.braw", "start_timecode": "10:00:05:00"},
                                         "CAM_02": {"name": "A002_C002.braw", "start_timecode": "10:00:05:01"}}},
        {"take_id": "TAKE_1", "clips": {"CAM_01": {"name": "A001_C001.braw", "start_timecode": "10:00:00:00"},
                                         "CAM_02": {"name": "A002_C001.braw", "start_timecode": "10:00:00:01"}}},
    ]
    clips = {"CAM_01": Path("x/A001_C001.mov"), "CAM_02": Path("x/A002_C001.mov")}  # transcoded: same name, new extension
    assert find_take(takes, clips)["take_id"] == "TAKE_1"
    renamed = {"CAM_01": Path("a.mov"), "CAM_02": Path("b.mov")}
    assert find_take(takes, renamed, {"CAM_01": "10:00:05:00", "CAM_02": "10:00:05:01"})["take_id"] == "TAKE_2"
    assert find_take(takes, renamed, {"CAM_01": "11:00:00:00", "CAM_02": None}) is None
