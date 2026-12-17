"""Calibration snapshots from live streams: stillness, stream delays (flash), frame matching."""
from __future__ import annotations

import cv2
import numpy as np
import pytest

from vrcs.acquisition import live_capture as lc
from vrcs.acquisition.sessions import SessionStore, SessionType
from vrcs.calibration.charuco import BoardSpec

BOARD = BoardSpec("T", 8, 6, 40.0, 30.0, "DICT_5X5_1000")


class FakeReader(lc.StreamReader):
    """A reader fed by the test instead of a stream thread."""

    def __init__(self, cam_id):
        super().__init__(cam_id, "fake://", ring=4)
        self.connected = True

    def start(self):
        pass

    def feed(self, t, img):
        g = cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), lc.THUMB, interpolation=cv2.INTER_AREA)
        self.count += 1
        self.frames.append(lc.Frame(t, self.count, img))
        self.thumbs.append((t, g))


def board_scene(shift=0, bright=0):
    img = np.full((540, 960, 3), 90, np.uint8)
    b = cv2.cvtColor(BOARD.render(50, 10), cv2.COLOR_GRAY2BGR)
    y, x = 60, 100 + shift
    img[y:y + b.shape[0], x:x + b.shape[1]] = b
    return np.clip(img.astype(int) + bright, 0, 255).astype(np.uint8)


@pytest.fixture
def cap(tmp_path, monkeypatch):
    store = SessionStore(tmp_path)
    info = store.create(SessionType.EXTRINSIC, ["CAM_01", "CAM_02"], "T", "op")
    c = lc.LiveCapture(store)
    monkeypatch.setattr(lc, "make_reader", lambda cid, url, ring, *a: FakeReader(cid))
    c.start(info.id, {"CAM_01": "x", "CAM_02": "y"}, BOARD, lc.CaptureConfig(still_seconds=0.5))
    clock = {"t": 1000.0}
    monkeypatch.setattr(lc, "now", lambda: clock["t"])
    return c, store, info.id, clock


def run_frames(c, clock, n, delays=None, scene=lambda k: board_scene(), step=1 / 30):
    """Feed n frames; camera c's stream arrives delays[c] seconds late. scene(k) gives frame k."""
    delays = delays or {}
    for k in range(n):
        clock["t"] += step
        for cid, r in c.state.readers.items():
            r.feed(clock["t"] + delays.get(cid, 0.0), scene(k))
    clock["t"] += max(delays.values(), default=0.0)


def test_snapshot_needs_a_still_board_and_lands_in_the_session(cap):
    c, store, sid, clock = cap
    run_frames(c, clock, 20, scene=lambda k: board_scene(shift=4 * k))  # board moving
    r = c.snap()
    assert not r["ok"] and r["reason"] == "not still" and r["moving"] == ["CAM_01", "CAM_02"]
    run_frames(c, clock, 30)  # held still
    r = c.snap()
    assert r["ok"] and r["frame"] == 1 and r["boards"] == 2
    assert all(v["corners"] >= 30 for v in r["cameras"].values())
    assert [f for f, _ in store.frames(sid, "CAM_01")] == [1] and [f for f, _ in store.frames(sid, "CAM_02")] == [1]
    run_frames(c, clock, 30)
    assert c.snap()["frame"] == 2
    assert len(c._log(sid)) == 2


def test_flash_measures_stream_delays_and_matching_uses_them(cap):
    c, store, sid, clock = cap
    # CAM_02's stream arrives 66 ms (2 frames) later than CAM_01's. A flash on scene frame 40.
    run_frames(c, clock, 90, delays={"CAM_02": 0.066}, scene=lambda k: board_scene(bright=120 if k == 40 else 0))
    r = c.flash_sync()
    assert r["offsets_ms"]["CAM_01"] == 0.0 and r["offsets_ms"]["CAM_02"] == pytest.approx(66.0, abs=1.0)
    assert store.load(sid).alignment["stream_offsets_ms"]["CAM_02"] == pytest.approx(66.0, abs=1.0)
    # Frames carry their scene number in brightness; matched frames must be the same scene frame.
    run_frames(c, clock, 3, delays={"CAM_02": 0.066}, scene=lambda k: board_scene(bright=k))
    picked = c._pick(c.state)
    a, b = picked["CAM_01"][0], picked["CAM_02"][0]
    assert int(a.img[0, 0, 0]) == int(b.img[0, 0, 0])  # same scene instant
    assert abs(picked["CAM_02"][1]) < 5.0


def test_auto_capture_waits_for_a_new_pose(cap):
    c, store, sid, clock = cap
    c.state.auto = True
    run_frames(c, clock, 30)
    c.tick()
    assert c.auto_ready()
    assert c.snap(True, 1)["ok"]
    run_frames(c, clock, 90)  # still, same pose, 3 s later
    c.tick()
    assert not c.auto_ready()  # nothing moved since the last snapshot
    run_frames(c, clock, 5, scene=lambda k: board_scene(shift=30 * k))
    c.tick()
    run_frames(c, clock, 30, scene=lambda k: board_scene(shift=150))
    assert c.auto_ready()


def test_auto_capture_drops_frames_without_the_board(cap):
    c, store, sid, clock = cap
    run_frames(c, clock, 30, scene=lambda k: np.full((540, 960, 3), 90, np.uint8))
    r = c.snap(True, 1)
    assert not r["ok"] and "board seen by 0" in r["reason"]
    assert store.frames(sid, "CAM_01") == []
