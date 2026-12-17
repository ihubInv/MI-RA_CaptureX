"""Fetch a take from the cameras' web file manager and match its frames (spec 6; FR-07, FR-08)."""
from __future__ import annotations

import json
import shutil
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import cv2
import pytest

from vrcs.camera import file_manager as fm

from test_clip_sync import STARTS, _take_for, clips, decode  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg on PATH")

MOUNT = "usb/Extreme Pro"
NAMES = {"CAM_01": "Camera 01006_12171140_C002", "CAM_02": "Camera 02007_12171140_C002",
         "CAM_03": "Camera 03005_12171141_C002"}


def make_server(root: Path):
    """Serves root/<CAM>/<mount>/... the way the camera's file manager does (JSON listing, byte ranges)."""
    hits = {"ranges": 0}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            path = urllib.parse.unquote(self.path)
            cam, _, rest = path.lstrip("/").partition("/mounts/")
            if not rest and not path.endswith("/mounts/"):
                return self.send_error(404)
            p = root / cam / rest
            if path.endswith("/"):
                if not p.is_dir():
                    return self.send_error(404)
                if not rest:  # top: the mounts themselves
                    items = [{"name": MOUNT, "type": "directory", "mtime": "x"}]
                else:
                    items = [{"name": c.name, "type": "directory" if c.is_dir() else "file", "mtime": "x",
                              **({} if c.is_dir() else {"size": c.stat().st_size})} for c in sorted(p.iterdir())]
                body = json.dumps(items).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if not p.is_file():
                return self.send_error(404)
            data = p.read_bytes()
            rng = self.headers.get("Range")
            if rng:
                hits["ranges"] += 1
                start = int(rng.split("=")[1].split("-")[0])
                data = data[start:]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{start + len(data) - 1}/{p.stat().st_size}")
            else:
                self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, hits


@pytest.fixture
def cameras(clips, tmp_path):
    """Three cameras' drives: BRAW (dummy) + Proxy/<clip>.mp4 (the real test clip), behind one server."""
    root = tmp_path / "cams"
    for c in STARTS:
        d = root / c / MOUNT
        (d / "Proxy").mkdir(parents=True)
        (d / "System Volume Information").mkdir()
        (d / (NAMES[c] + ".braw")).write_bytes(b"B" * 5000 + c.encode())
        (d / "Camera 09999_11111111_C001.braw").write_bytes(b"old")
        shutil.copy(clips[c], d / "Proxy" / (NAMES[c] + ".mp4"))
    srv, hits = make_server(root)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield base, root, hits
    srv.shutdown()


def test_locate_and_resume_download(cameras, tmp_path):
    base, root, hits = cameras
    r = fm.root_url(f"{base}/CAM_02/control/api/v1")
    assert r == f"{base}/CAM_02/mounts/"
    got = fm.locate(r, NAMES["CAM_02"] + ".braw")
    assert got["braw"]["name"] == NAMES["CAM_02"] + ".braw" and got["braw"]["size"] == 5006
    assert got["proxy"]["name"] == NAMES["CAM_02"] + ".mp4"
    assert fm.locate(r, "Camera 77777_00000000_C001.braw") == {"braw": None, "proxy": None}
    dest = tmp_path / "dl" / "x.braw"
    dest.parent.mkdir()
    (dest.parent / "x.braw.part").write_bytes(b"B" * 1000)  # an interrupted earlier download
    seen = []
    assert fm.download(got["braw"]["url"], dest, 5006, seen.append) == 5006
    assert dest.read_bytes() == b"B" * 5000 + b"CAM_02" and hits["ranges"] == 1 and sum(seen) == 5006
    assert not (dest.parent / "x.braw.part").exists()
    assert fm.download(got["braw"]["url"], dest, 5006) == 5006  # already there: kept


def _setup(tmp_path, monkeypatch, base):
    from vrcs.acquisition.sessions import SessionStore, SessionType
    from vrcs.acquisition.takes import TakeStore
    from vrcs.db.session import Database

    monkeypatch.setenv("VRCS_DATA_ROOT", str(tmp_path))
    inv = tmp_path / "cameras.yaml"
    inv.write_text("cameras:\n" + "".join(f"  - id: {c}\n    ip: 127.0.0.1\n    api_base: {base}/{c}/control/api/v1\n"
                                          for c in STARTS), encoding="utf-8")
    monkeypatch.setenv("VRCS_CAMERAS_FILE", str(inv))
    db = Database(f"sqlite:///{(tmp_path / 'j.sqlite3').as_posix()}")
    store = SessionStore(tmp_path)
    info = store.create(SessionType.EXTRINSIC, list(STARTS), "BOARD", "op")
    take = _take_for({c: Path(NAMES[c] + ".braw") for c in STARTS})
    TakeStore(tmp_path).save(take)
    return db, store, info, take


def test_fetch_proxies_and_match_frames(cameras, tmp_path, monkeypatch):
    from vrcs.cli import run_job

    base, _, _ = cameras
    db, store, info, take = _setup(tmp_path, monkeypatch, base)
    res = run_job(db, "take_fetch", {"session_id": info.id, "take_id": take["take_id"], "kind": "proxy", "every": 20},
                  quiet=True)
    assert sorted(res["fetch"]["fetched"]) == list(STARTS) and not res["fetch"]["missing"]
    al = res["alignment"]
    assert res["synced"] and al["method"] == "clock" and al["take_id"] == take["take_id"]
    assert al["offsets"] == {"CAM_01": 23, "CAM_02": 14, "CAM_03": 0}
    for n in (0, 20, 100):
        times = {decode(cv2.imread(str(store.path(info.id) / "frames" / c / f"{n:06d}.png"))) for c in STARTS}
        assert len(times) == 1, (n, times)


def test_fetch_braw_goes_to_footage_folder(cameras, tmp_path, monkeypatch):
    from vrcs.cli import run_job

    base, _, _ = cameras
    db, store, info, take = _setup(tmp_path, monkeypatch, base)
    res = run_job(db, "take_fetch", {"session_id": info.id, "take_id": take["take_id"], "kind": "braw"}, quiet=True)
    folder = Path(res["fetch"]["folder"])
    assert folder == tmp_path / "footage" / take["take_id"]
    for c in STARTS:
        assert (folder / c / (NAMES[c] + ".braw")).read_bytes().endswith(c.encode())
    assert not any((store.path(info.id) / "raw").glob("*/*"))  # BRAW is not filed for extraction


def test_fetch_refuses_while_recording(cameras, tmp_path, monkeypatch):
    from vrcs.acquisition.takes import TakeStore
    from vrcs.cli import run_job

    base, _, _ = cameras
    db, _, info, take = _setup(tmp_path, monkeypatch, base)
    take["stopped_at"] = None
    TakeStore(tmp_path).save(take)
    with pytest.raises(SystemExit) as e:
        run_job(db, "take_fetch", {"session_id": info.id, "take_id": take["take_id"]}, quiet=True)
    assert "TAKE_OPEN" in str(e.value)
