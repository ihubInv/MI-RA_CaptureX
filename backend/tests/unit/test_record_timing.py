"""Record start/stop timing: when to send Stop, and the per-take start/end check."""
from __future__ import annotations

import pytest

from vrcs.acquisition.record_timing import START_DELAY_STREAMING_S, STOP_TARGET_FRACTION, alignment, stop_wait_s


@pytest.mark.parametrize("elapsed", [0.5, 3.01, 7.12, 7.5, 9.99, 10.3, 59.87])
def test_stop_lands_at_the_same_fraction_of_a_second(elapsed):
    sent = 1000.0
    now = sent + START_DELAY_STREAMING_S + elapsed
    w = stop_wait_s(sent, now)
    assert 0.0 <= w < 1.0
    frac = (now + w - sent - START_DELAY_STREAMING_S) % 1.0
    assert frac == pytest.approx(STOP_TARGET_FRACTION, abs=1e-9)


def test_no_wait_before_the_clip_started():
    assert stop_wait_s(1000.0, 1000.1) == 0.0


def _take(rows, fps=30.0):
    """rows: cam -> (start offset ms vs PC time 100.0 s of day, frames). Camera clocks all = PC + 3600 s."""
    clips, clocks = {}, {}
    for cam, (start_ms, frames) in rows.items():
        tod = 100.0 + 3600.0 + start_ms / 1000.0
        fr = round((tod % 1) * fps)
        s = int(tod)
        clips[cam] = {"start_timecode": f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}:{fr:02d}", "frames": frames}
        clocks[cam] = {"offset_s": 3600.0, "ok": True, "measured_at": 100.0}
    return {"fps": fps, "record_sent_at": 99.5, "clips": clips, "clocks": {"start": clocks, "stop": clocks}}


def test_alignment_flags_the_camera_that_stopped_early():
    # The 2026-12-22 pattern: 15 cameras 330 frames, one non-streaming camera ~5 frames early and 11 short.
    rows = {f"CAM_{i:02d}": (0.0, 330) for i in range(1, 17)}
    rows["CAM_06"] = (-166.7, 319)
    a = alignment(_take(rows))
    assert a["bad_start"] == ["CAM_06"] and a["bad_end"] == ["CAM_06"] and not a["ok"]
    assert a["cameras"]["CAM_06"]["end_ms"] == pytest.approx(-533.3, abs=1)
    assert a["cameras"]["CAM_01"]["start_ok"] and a["cameras"]["CAM_01"]["end_ok"]
    assert a["common_frames"] == 314


def test_alignment_all_within_a_frame():
    rows = {f"CAM_{i:02d}": (0.0, 330) for i in range(1, 17)}
    a = alignment(_take(rows))
    assert a["ok"] and a["start_spread_ms"] == 0 and a["end_spread_ms"] == 0 and a["common_frames"] == 330


def test_alignment_needs_clips_and_clocks():
    assert alignment({"fps": 30.0, "clips": {}, "clocks": {}}) is None
