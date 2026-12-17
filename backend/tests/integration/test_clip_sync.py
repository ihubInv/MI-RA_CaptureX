"""Frame matching on real video files (spec 6; FR-08).

Every synthetic frame carries its true scene time as an 8-bit code drawn in the
picture. Cameras start recording at different moments; after alignment and
extraction, session frame N must show the same scene time on every camera.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import cv2
import numpy as np
import pytest

from vrcs.acquisition import frame_extract as fx
from vrcs.acquisition.clip_sync import SyncError, align_clips, read_start_timecode

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg on PATH")

W, H, FPS = 160, 120, 30
FLASH_AT = 70  # scene frame of the flash
STARTS = {"CAM_01": 0, "CAM_02": 9, "CAM_03": 23}  # scene frame each camera starts on
LENGTH = 150


def scene_frame(t: int, rng: np.random.Generator) -> np.ndarray:
    img = np.full((H, W, 3), 70, np.uint8)
    img = np.clip(img.astype(int) + rng.integers(-3, 4, img.shape), 0, 255).astype(np.uint8)
    if t == FLASH_AT:
        img[:] = np.clip(img.astype(int) + 120, 0, 255).astype(np.uint8)
    for b in range(8):  # the scene time, as 8 black/white blocks
        x = 8 + b * 18
        img[80:104, x : x + 14] = 255 if (t >> b) & 1 else 0
    return img


def decode(img: np.ndarray) -> int:
    g = img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return sum(1 << b for b in range(8) if g[84:100, 8 + b * 18 + 3 : 8 + b * 18 + 11].mean() > 128)


def write_clip(path: Path, start: int) -> None:
    rng = np.random.default_rng(start)
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), FPS, (W, H))
    for t in range(start, start + LENGTH):
        vw.write(scene_frame(t, rng))
    vw.release()


def with_timecode(src: Path, dst: Path, tc: str) -> Path:
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-c:v", "copy", "-timecode", tc, str(dst)], check=True)
    return dst


@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    d = tmp_path_factory.mktemp("clips")
    out = {}
    for cam, start in STARTS.items():
        write_clip(d / f"{cam}.avi", start)
        out[cam] = d / f"{cam}.avi"
    return out


def check_aligned(al, clips, tmp_path):
    for n in (0, 5, 40):
        times = set()
        for cam, clip in clips.items():
            off = al.offsets[cam]
            written = fx.extract(clip, tmp_path / cam, [n + off], name_offset=off)
            assert written == [n]
            times.add(decode(cv2.imread(str(tmp_path / cam / f"{n:06d}.png"))))
        assert len(times) == 1, f"session frame {n} shows scene times {times}"
    assert al.common_frames == LENGTH - max(STARTS.values())


def test_flash_alignment(clips, tmp_path):
    al = align_clips(clips, "auto", cfg={"flash_search_seconds": 10})
    assert al.method == "flash" and al.synced
    assert al.offsets == {"CAM_01": 23, "CAM_02": 14, "CAM_03": 0}
    assert {c: h["frame"] for c, h in al.flash.items()} == {c: FLASH_AT - s for c, s in STARTS.items()}
    check_aligned(al, clips, tmp_path)


def test_timecode_alignment(clips, tmp_path):
    tc_clips = {}
    for cam, start in STARTS.items():
        tc = fx.frames_to_timecode(fx.timecode_to_frames("10:00:00:00", FPS) + start, FPS)
        tc_clips[cam] = with_timecode(clips[cam], tmp_path / f"{cam}.mov", tc)
    assert read_start_timecode(tc_clips["CAM_02"]) == "10:00:00:09"
    meta = {c: {"timecode_source": "External", "reference_locked": True} for c in STARTS}
    al = align_clips(tc_clips, "auto", camera_metadata=meta)
    assert al.method == "timecode" and al.genlocked is True
    assert al.to_dict()["accuracy"] == "same instant (genlocked)"
    check_aligned(al, tc_clips, tmp_path / "x")


def test_own_clocks_fall_back_to_flash(clips, tmp_path):
    # Timecodes present but each camera ran its own clock (the lab today): not trusted.
    tc_clips = {c: with_timecode(clips[c], tmp_path / f"{c}.mov", tc)
                for c, tc in {"CAM_01": "17:29:22:17", "CAM_02": "17:28:55:05", "CAM_03": "17:30:16:17"}.items()}
    meta = {c: {"timecode_source": "TimeOfDay", "reference_locked": False} for c in STARTS}
    al = align_clips(tc_clips, "auto", camera_metadata=meta, cfg={"flash_search_seconds": 10})
    assert al.method == "flash" and al.genlocked is False
    assert al.offsets == {"CAM_01": 23, "CAM_02": 14, "CAM_03": 0}
    with pytest.raises(SyncError) as e:
        align_clips(tc_clips, "timecode", camera_metadata=meta)
    assert e.value.code == "NO_SHARED_TIMECODE"


def test_missing_flash_is_reported(tmp_path):
    rng = np.random.default_rng(1)
    p = tmp_path / "noflash.avi"
    vw = cv2.VideoWriter(str(p), cv2.VideoWriter_fourcc(*"MJPG"), FPS, (W, H))
    for _ in range(60):
        vw.write(np.full((H, W, 3), 70, np.uint8) + rng.integers(0, 3, (H, W, 3)).astype(np.uint8))
    vw.release()
    q = tmp_path / "flash.avi"
    write_clip(q, 0)
    with pytest.raises(SyncError) as e:
        align_clips({"CAM_01": q, "CAM_02": p}, "flash")
    assert e.value.code == "FLASH_NOT_FOUND" and "CAM_02" in e.value.message


def test_extract_job_matches_frames(clips, tmp_path, monkeypatch):
    from vrcs.acquisition.sessions import SessionStore, SessionType
    from vrcs.cli import run_job
    from vrcs.db.session import Database

    monkeypatch.setenv("VRCS_DATA_ROOT", str(tmp_path))
    db = Database(f"sqlite:///{(tmp_path / 'j.sqlite3').as_posix()}")
    store = SessionStore(tmp_path)
    info = store.create(SessionType.EXTRINSIC, list(STARTS), "BOARD", "op")
    for cam, clip in clips.items():
        d = store.path(info.id) / "raw" / cam
        d.mkdir(parents=True)
        shutil.copy(clip, d / clip.name)
    res = run_job(db, "extract", {"session_id": info.id, "every": 20, "sync": "auto"}, quiet=True)
    assert res["synced"] and res["alignment"]["method"] == "flash"
    assert store.load(info.id).alignment["offsets"] == {"CAM_01": 23, "CAM_02": 14, "CAM_03": 0}
    for n in (0, 20, 100):
        times = {decode(cv2.imread(str(store.path(info.id) / "frames" / c / f"{n:06d}.png"))) for c in STARTS}
        assert len(times) == 1, (n, times)


def _take_for(clips, phase=None):
    """A take as VRCS records it: each camera's own TimeOfDay clock measured, and its clip's start timecode."""
    tcs = {"CAM_01": "17:29:22:17", "CAM_02": "17:28:55:05", "CAM_03": "09:01:00:00"}
    phase = phase or {"CAM_01": 0.004, "CAM_02": -0.006, "CAM_03": 0.0}
    t_scene = 1_700_000_000.0  # PC time of scene frame 0
    clocks = {}
    for c, s in STARTS.items():
        off = fx.timecode_to_frames(tcs[c], FPS) / FPS - (t_scene + s / FPS) + phase[c]
        clocks[c] = {"camera_id": c, "measured_at": t_scene + 1.0, "offset_s": off, "uncertainty_ms": 1.0, "fps": FPS,
                     "samples": 100, "ticks": 30, "rtt_ms": 3.0, "method": "edges"}
    return {"take_id": "TAKE_20261217_101500", "camera_ids": list(STARTS), "fps": FPS, "stopped_at": "x",
            "clocks": {"start": clocks},
            "clips": {c: {"name": clips[c].name, "start_timecode": tcs[c]} for c in STARTS}}


def test_clock_alignment_without_genlock_or_flash(clips, tmp_path):
    from vrcs.camera.clock_sync import ClockReading, fit_model

    take = _take_for(clips)
    models = {c: fit_model([ClockReading.from_dict(v)]) for c, v in take["clocks"]["start"].items()}
    al = align_clips(clips, "auto", camera_metadata={c: {"timecode_source": "TimeOfDay"} for c in STARTS},
                     clocks=models, take_start_timecodes={c: v["start_timecode"] for c, v in take["clips"].items()})
    assert al.method == "clock" and al.synced and al.genlocked is False
    assert al.offsets == {"CAM_01": 23, "CAM_02": 14, "CAM_03": 0}
    assert al.phase_spread_ms == pytest.approx(10.0, abs=0.1)
    check_aligned(al, clips, tmp_path)


def test_extract_job_uses_take_clocks(clips, tmp_path, monkeypatch):
    from vrcs.acquisition.sessions import SessionStore, SessionType
    from vrcs.acquisition.takes import TakeStore
    from vrcs.cli import run_job
    from vrcs.db.session import Database

    monkeypatch.setenv("VRCS_DATA_ROOT", str(tmp_path))
    db = Database(f"sqlite:///{(tmp_path / 'j.sqlite3').as_posix()}")
    store = SessionStore(tmp_path)
    info = store.create(SessionType.EXTRINSIC, list(STARTS), "BOARD", "op")
    for cam, clip in clips.items():
        d = store.path(info.id) / "raw" / cam
        d.mkdir(parents=True)
        shutil.copy(clip, d / clip.name)
    TakeStore(tmp_path).save(_take_for(clips))
    res = run_job(db, "extract", {"session_id": info.id, "every": 20, "sync": "auto"}, quiet=True)
    al = res["alignment"]
    assert res["synced"] and al["method"] == "clock" and al["take_id"] == "TAKE_20261217_101500"
    assert al["offsets"] == {"CAM_01": 23, "CAM_02": 14, "CAM_03": 0}
    for n in (0, 20, 100):
        times = {decode(cv2.imread(str(store.path(info.id) / "frames" / c / f"{n:06d}.png"))) for c in STARTS}
        assert len(times) == 1, (n, times)
