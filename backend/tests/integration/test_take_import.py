"""Take import: find a take's clips in a copied-drives folder and match their frames (spec 6; FR-07, FR-08)."""
from __future__ import annotations

import shutil

import cv2
import pytest

from vrcs.acquisition.take_import import scan_folder
from vrcs.acquisition.takes import clip_matches

from test_clip_sync import FPS, STARTS, _take_for, clips, decode, with_timecode  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg on PATH")

NAMES = {"CAM_01": "Camera 01006_12171140_C002", "CAM_02": "Camera 02007_12171140_C002",
         "CAM_03": "Camera 03005_12171141_C002"}


def _take(clips):
    t = _take_for(clips)
    for c, v in t["clips"].items():
        v["name"] = NAMES[c] + ".braw"
    return t


def test_clip_name_matching():
    assert clip_matches("Camera 01006_12171140_C002.braw", "Camera 01006_12171140_C002.braw")
    assert clip_matches("camera 01006_12171140_c002_1.mov", "Camera 01006_12171140_C002.braw")
    assert clip_matches("Camera 01006_12171140_C002 V1.mov", "Camera 01006_12171140_C002.braw")
    assert not clip_matches("Camera 01006_12171140_C0021.mov", "Camera 01006_12171140_C002.braw")
    assert not clip_matches("anything.mov", None)


def test_scan_finds_renders_braw_and_timecode_matches(clips, tmp_path):
    take = _take(clips)
    src = tmp_path / "drives"
    for c in STARTS:  # every camera's drive copied as it is: BRAW only
        d = src / f"SSD {c[-2:]}" / "blackmagic"
        d.mkdir(parents=True)
        (d / (NAMES[c] + ".braw")).write_bytes(b"braw")
    r = src / "renders" / "day1"
    r.mkdir(parents=True)
    shutil.copy(clips["CAM_01"], r / (NAMES["CAM_01"] + "_1.avi"))           # Resolve render, name kept
    with_timecode(clips["CAM_02"], r / "export 7.mov", take["clips"]["CAM_02"]["start_timecode"])  # renamed: by timecode
    (r / "unrelated.mov").write_bytes(b"x")
    out = scan_folder(src, [take, {"take_id": "TAKE_OTHER", "camera_ids": ["CAM_01"], "clips": {
        "CAM_01": {"name": "Camera 01006_11111111_C001.braw", "start_timecode": "01:00:00:00"}}}])
    assert [t["take_id"] for t in out["takes"]] == ["TAKE_20261217_101500"]
    cams = out["takes"][0]["cameras"]
    assert cams["CAM_01"]["state"] == "ready" and cams["CAM_01"]["use"].endswith("_1.avi")
    assert cams["CAM_02"]["state"] == "ready" and cams["CAM_02"]["use"].endswith("export 7.mov")
    assert {f["matched_by"] for f in cams["CAM_02"]["files"]} == {"name", "timecode"}
    assert cams["CAM_03"]["state"] == "braw_only" and cams["CAM_03"]["use"] is None
    assert (out["takes"][0]["ready"], out["takes"][0]["braw_only"], out["takes"][0]["missing"]) == (2, 1, 0)
    assert out["unmatched_count"] == 1


def test_take_import_job_matches_frames(clips, tmp_path, monkeypatch):
    from vrcs.acquisition.sessions import SessionStore, SessionType
    from vrcs.acquisition.takes import TakeStore
    from vrcs.cli import run_job
    from vrcs.db.session import Database

    monkeypatch.setenv("VRCS_DATA_ROOT", str(tmp_path))
    db = Database(f"sqlite:///{(tmp_path / 'j.sqlite3').as_posix()}")
    store = SessionStore(tmp_path)
    info = store.create(SessionType.EXTRINSIC, list(STARTS), "BOARD", "op")
    take = _take(clips)
    TakeStore(tmp_path).save(take)
    src = tmp_path / "copied"
    for c in STARTS:
        d = src / f"CARD_{c[-1]}"
        d.mkdir(parents=True)
        (d / (NAMES[c] + ".braw")).write_bytes(b"braw")
        if c == "CAM_03":  # rendered from a Resolve timeline: its timecode is the timeline's, not the camera's
            with_timecode(clips[c], d / (NAMES[c] + "_1.mov"), "01:00:00:00")
        else:
            shutil.copy(clips[c], d / (NAMES[c] + ".avi"))
    # an older clip of another take already filed under the session must not be used
    old = store.path(info.id) / "raw" / "CAM_01"
    old.mkdir(parents=True)
    shutil.copy(clips["CAM_02"], old / "A_older_clip.avi")

    res = run_job(db, "take_import", {"session_id": info.id, "source": str(src), "take_id": take["take_id"],
                                      "every": 20}, quiet=True)
    assert sorted(res["import"]["imported"]) == list(STARTS)
    al = res["alignment"]
    assert res["synced"] and al["method"] == "clock" and al["take_id"] == take["take_id"]
    assert al["offsets"] == {"CAM_01": 23, "CAM_02": 14, "CAM_03": 0}
    assert any("timeline timecode" in n for n in al["notes"])
    for n in (0, 20, 100):
        times = {decode(cv2.imread(str(store.path(info.id) / "frames" / c / f"{n:06d}.png"))) for c in STARTS}
        assert len(times) == 1, (n, times)


def test_take_import_with_braw_only_says_convert(clips, tmp_path, monkeypatch):
    from vrcs.acquisition.sessions import SessionStore, SessionType
    from vrcs.acquisition.takes import TakeStore
    from vrcs.cli import run_job
    from vrcs.db.session import Database

    monkeypatch.setenv("VRCS_DATA_ROOT", str(tmp_path))
    db = Database(f"sqlite:///{(tmp_path / 'j.sqlite3').as_posix()}")
    info = SessionStore(tmp_path).create(SessionType.EXTRINSIC, list(STARTS), "BOARD", "op")
    take = _take(clips)
    TakeStore(tmp_path).save(take)
    src = tmp_path / "ssd"
    src.mkdir()
    for c in STARTS:
        (src / (NAMES[c] + ".braw")).write_bytes(b"braw")
    with pytest.raises(SystemExit) as e:
        run_job(db, "take_import", {"session_id": info.id, "source": str(src), "take_id": take["take_id"]}, quiet=True)
    assert "NO_CLIPS" in str(e.value) and "Resolve" in str(e.value)
