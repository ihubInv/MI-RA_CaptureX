"""Calibration capture from the cameras' live streams (no recording media needed).

Each camera's 1080p preview arrives on MediaMTX (see camera/livestream.py). A
reader thread per camera keeps the last few decoded frames, each stamped with
the PC time it arrived, plus a tiny grey thumbnail history for motion and
flash detection.

Frame matching across the 16 streams:

* **Still board (the calibration protocol).** A snapshot is taken only when
  every camera has seen no motion for ``still_seconds``. When nothing moves,
  frames a few milliseconds apart are the same picture, so stream latency and
  the missing genlock cannot spoil the match.
* **Stream offsets (flash).** The streams do not arrive with the same delay.
  Firing one flash lets VRCS measure each stream's delay against the others
  (the frame where the brightness jumps). Snapshots then take, per camera, the
  frame that matches one common instant after removing that delay, and each
  snapshot logs the remaining mismatch in ms.

Snapshots go into a normal session (frames/CAM_xx/NNNNNN.png, same N on every
camera), so detection, QC and calibration run unchanged.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import sys
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Deque, Dict, List, Mapping, Optional, Tuple

import cv2
import numpy as np

from ..calibration.charuco import BoardSpec, detect
from ..camera.clock_sync import now
from .clip_sync import detect_flash
from .sessions import SessionStore, atomic_write_json

log = logging.getLogger("vrcs.live_capture")
THUMB = (64, 36)


@dataclass
class Frame:
    t: float  # PC time the frame was decoded
    index: int
    img: np.ndarray


class StreamReader:
    """Decode one camera's stream continuously; keep the newest frames."""

    def __init__(self, cam_id: str, url: str, ring: int = 4, history_s: float = 12.0) -> None:
        self.cam_id, self.url = cam_id, url
        self.frames: Deque[Frame] = deque(maxlen=max(1, ring))
        self.thumbs: Deque[Tuple[float, np.ndarray]] = deque(maxlen=int(history_s * 32))
        self.count = 0
        self.error: Optional[str] = None
        self.connected = False
        self.hw = False
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, name=f"live-{cam_id}", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            cap = cv2.VideoCapture(self.url, cv2.CAP_FFMPEG)  # CPU decode (~0.65 core per stream)
            if not cap.isOpened():
                self.connected, self.error = False, f"cannot open {self.url}"
                self._stop.wait(2.0)
                continue
            self.connected, self.error = True, None
            while not self._stop.is_set():
                ok, img = cap.read()
                if not ok:
                    self.connected, self.error = False, "stream ended"
                    break
                t = now()
                g = cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), THUMB, interpolation=cv2.INTER_AREA)
                with self._lock:
                    self.count += 1
                    self.frames.append(Frame(t, self.count, img))
                    self.thumbs.append((t, g))
            cap.release()
            self._stop.wait(1.0)

    def bgr(self, f: "Frame") -> np.ndarray:
        return f.img

    # -- views (thread-safe copies) --------------------------------------------------
    def ring(self) -> List[Frame]:
        with self._lock:
            return list(self.frames)

    def thumb_history(self) -> List[Tuple[float, np.ndarray]]:
        with self._lock:
            return list(self.thumbs)

    def motion(self, window_s: float) -> Optional[float]:
        """Largest mean grey change between the newest thumbnail and any in the last window."""
        hist = self.thumb_history()
        if len(hist) < 2:
            return None
        t_last, g_last = hist[-1]
        vals = [float(np.mean(np.abs(g.astype(np.int16) - g_last.astype(np.int16))))
                for t, g in hist[:-1] if t_last - t <= window_s]
        return max(vals) if vals else None

    def fps(self) -> Optional[float]:
        hist = self.thumb_history()[-60:]
        if len(hist) < 10:
            return None
        return (len(hist) - 1) / max(1e-6, hist[-1][0] - hist[0][0])

    def age(self) -> Optional[float]:
        hist = self.thumb_history()
        return now() - hist[-1][0] if hist else None


class FfmpegReader(StreamReader):
    """Decode on the GPU in a separate ffmpeg process (one per camera).

    Measured on the lab PC (RTX 4060): 16 x 1080p30 streams for ~1 CPU core in
    total, against ~1 core per stream with OpenCV on the CPU. GPU decoding inside
    one process fails when 16 run at once, hence one process per camera. Frames
    come through a pipe as I420 at ``fps`` per second and are turned into BGR only
    when a snapshot is taken.
    """

    def __init__(self, cam_id: str, url: str, ring: int = 4, history_s: float = 12.0, fps: float = 15.0,
                 size: Tuple[int, int] = (1920, 1080), hwaccel: str = "d3d11va") -> None:
        super().__init__(cam_id, url, ring, history_s)
        self.out_fps, self.size, self.hwaccel = fps, size, hwaccel
        self.proc: Optional[subprocess.Popen] = None  # type: ignore[type-arg]
        self.hw = bool(hwaccel)

    def stop(self) -> None:
        super().stop()
        if self.proc is not None and self.proc.poll() is None:
            self.proc.kill()

    def _cmd(self, hw: bool) -> List[str]:
        w, h = self.size
        cmd = [shutil.which("ffmpeg") or "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin"]
        if hw and self.hwaccel:
            cmd += ["-hwaccel", self.hwaccel]
        return cmd + ["-fflags", "nobuffer", "-i", self.url, "-an",
                      "-vf", f"fps={self.out_fps:g},scale={w}:{h}", "-pix_fmt", "yuv420p", "-f", "rawvideo", "pipe:1"]

    def _run(self) -> None:
        w, h = self.size
        n = w * h * 3 // 2
        hw = bool(self.hwaccel)
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0  # type: ignore[attr-defined]
        while not self._stop.is_set():
            got = 0
            try:
                self.proc = subprocess.Popen(self._cmd(hw), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                             stdin=subprocess.DEVNULL, bufsize=n * 2, creationflags=flags)
            except OSError as e:
                self.connected, self.error = False, f"ffmpeg: {e}"
                self._stop.wait(2.0)
                continue
            self.hw = hw
            assert self.proc.stdout is not None
            while not self._stop.is_set():
                buf = self.proc.stdout.read(n)
                if len(buf) < n:
                    break
                t = now()
                img = np.frombuffer(buf, np.uint8).reshape(h * 3 // 2, w)
                g = cv2.resize(img[:h], THUMB, interpolation=cv2.INTER_AREA)
                self.connected, self.error = True, None
                got += 1
                with self._lock:
                    self.count += 1
                    self.frames.append(Frame(t, self.count, img))
                    self.thumbs.append((t, g))
            if self.proc.poll() is None:
                self.proc.kill()
            self.connected = False
            if not self._stop.is_set():
                self.error = "stream ended"
                if got == 0 and hw:
                    hw = False  # GPU decoding not available: fall back to the CPU
                    self.error = "GPU decoding failed; using the CPU"
                self._stop.wait(1.0)

    def bgr(self, f: "Frame") -> np.ndarray:
        return cv2.cvtColor(f.img, cv2.COLOR_YUV2BGR_I420)


def make_reader(cam_id: str, url: str, ring: int, fps: float = 15.0, hwaccel: str = "d3d11va") -> StreamReader:
    """ffmpeg (GPU) reader when ffmpeg is installed, else OpenCV on the CPU."""
    if shutil.which("ffmpeg"):
        return FfmpegReader(cam_id, url, ring, fps=fps, hwaccel=hwaccel)
    return StreamReader(cam_id, url, ring)


@dataclass
class CaptureConfig:
    still_seconds: float = 0.6  # every camera motionless this long before a snapshot
    still_threshold: float = 1.5  # grey levels (0-255) of change on the 64x36 thumbnail that still count as "still"
    move_threshold: float = 4.0  # change that counts as "the board was moved" (auto capture waits for a new pose)
    auto_interval_s: float = 2.0
    min_cameras_with_board: int = 1  # auto mode keeps a snapshot only if this many cameras saw the board
    min_corners: int = 12
    ring: int = 4
    decode_fps: float = 15.0  # frames per second handed over by each stream's decoder
    hwaccel: str = "d3d11va"  # ffmpeg GPU decoder ("" = CPU)

    @classmethod
    def from_dict(cls, d: Optional[Mapping[str, Any]]) -> "CaptureConfig":
        d = dict(d or {})
        return cls(**{k: type(getattr(cls, k))(v) for k, v in d.items() if k in cls.__dataclass_fields__})


@dataclass
class CaptureState:
    session_id: str
    cameras: List[str]
    board: BoardSpec
    readers: Dict[str, StreamReader]
    cfg: CaptureConfig
    auto: bool = False
    offsets_ms: Dict[str, float] = field(default_factory=dict)  # stream delay of each camera vs the earliest
    flash_info: Dict[str, Any] = field(default_factory=dict)
    last_snap_t: float = 0.0
    moved_since_snap: bool = True
    snaps: int = 0
    last_result: Optional[Dict[str, Any]] = None


class LiveCapture:
    """One capture at a time, shared by the API process."""

    def __init__(self, store: SessionStore) -> None:
        self.store = store
        self.state: Optional[CaptureState] = None
        self._pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="live-detect")
        self._snap_lock = threading.Lock()

    # -- lifecycle --------------------------------------------------------------------
    def start(self, session_id: str, urls: Mapping[str, str], board: BoardSpec, cfg: CaptureConfig) -> None:
        self.stop()
        readers = {c: make_reader(c, u, cfg.ring, cfg.decode_fps, cfg.hwaccel) for c, u in urls.items()}
        for r in readers.values():
            r.start()
        self.state = CaptureState(session_id, sorted(urls), board, readers, cfg)
        info = self.store.load(session_id)
        self.state.offsets_ms = dict((info.alignment or {}).get("stream_offsets_ms") or {})
        self.state.snaps = len(self._log(session_id))
        log.info("live capture for %s on %d cameras", session_id, len(readers))

    def stop(self) -> None:
        if self.state is not None:
            for r in self.state.readers.values():
                r.stop()
        self.state = None

    # -- status -----------------------------------------------------------------------
    def status(self) -> Dict[str, Any]:
        s = self.state
        if s is None:
            return {"active": False}
        cams = {}
        for c, r in s.readers.items():
            m = r.motion(s.cfg.still_seconds)
            age = r.age()
            cams[c] = {"connected": r.connected and age is not None and age < 2.0, "error": r.error, "gpu": r.hw,
                       "fps": None if r.fps() is None else round(r.fps(), 1),  # type: ignore[arg-type]
                       "motion": None if m is None else round(m, 2),
                       "still": m is not None and m < s.cfg.still_threshold,
                       "offset_ms": s.offsets_ms.get(c)}
        live = [v for v in cams.values() if v["connected"]]
        return {"active": True, "session_id": s.session_id, "auto": s.auto, "snaps": s.snaps,
                "all_still": bool(live) and all(v["still"] for v in live), "cameras": cams,
                "offsets_ms": s.offsets_ms, "flash": s.flash_info, "last": s.last_result,
                "config": s.cfg.__dict__}

    def tick(self) -> None:
        """Track whether the board moved since the last snapshot (for auto capture)."""
        s = self.state
        if s is None:
            return
        if any((r.motion(0.3) or 0.0) > s.cfg.move_threshold for r in s.readers.values()):
            s.moved_since_snap = True

    def auto_ready(self) -> bool:
        s = self.state
        if s is None or not s.auto or not s.moved_since_snap or now() - s.last_snap_t < s.cfg.auto_interval_s:
            return False
        st = self.status()
        return bool(st["all_still"])

    # -- flash: measure stream delays -------------------------------------------------------
    def flash_sync(self, seconds: float = 10.0) -> Dict[str, Any]:
        """Find one flash in the last ``seconds`` of every stream; the arrival times give the delays."""
        s = self.state
        if s is None:
            raise RuntimeError("no live capture running")
        t_end = now()
        hits: Dict[str, Dict[str, Any]] = {}
        arrivals: Dict[str, float] = {}
        for c, r in s.readers.items():
            hist = [(t, g) for t, g in r.thumb_history() if t_end - t <= seconds]
            if len(hist) < 10:
                hits[c] = {"frame": None, "reason": "not enough frames"}
                continue
            trace = np.array([float(g.mean()) for _, g in hist])
            h = detect_flash(trace)
            hits[c] = h.to_dict()
            if h.frame is not None and not h.ambiguous:
                arrivals[c] = hist[h.frame][0]
        if len(arrivals) < 2:
            raise RuntimeError("flash not seen by at least two streams: fire one bright flash every camera sees, "
                               "then press Measure within 10 s")
        first = min(arrivals.values())
        s.offsets_ms = {c: round((t - first) * 1000.0, 1) for c, t in arrivals.items()}
        s.flash_info = {"measured_at": t_end, "hits": hits, "missing": sorted(set(s.readers) - set(arrivals))}
        info = self.store.load(s.session_id)
        info.alignment = {**(info.alignment or {}), "method": "live", "stream_offsets_ms": s.offsets_ms,
                          "stream_offsets_measured_at": t_end}
        self.store.save(info)
        return {"offsets_ms": s.offsets_ms, **s.flash_info}

    # -- snapshot -------------------------------------------------------------------------
    def _log_path(self, sid: str) -> Path:
        return self.store.path(sid) / "live_captures.json"

    def _log(self, sid: str) -> List[Dict[str, Any]]:
        p = self._log_path(sid)
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []

    def _next_frame(self, sid: str, cams: List[str]) -> int:
        last = 0
        for c in cams:
            fr = self.store.frames(sid, c)
            if fr:
                last = max(last, fr[-1][0])
        return last + 1

    def _pick(self, s: CaptureState) -> Dict[str, Tuple[Frame, float]]:
        """Per camera, the buffered frame nearest one common instant (after removing stream delays)."""
        rings = {c: r.ring() for c, r in s.readers.items()}
        rings = {c: fr for c, fr in rings.items() if fr and now() - fr[-1].t < 2.0}
        if not rings:
            return {}
        off = {c: s.offsets_ms.get(c, 0.0) / 1000.0 for c in rings}
        target = min(fr[-1].t - off[c] for c, fr in rings.items())  # newest instant every stream has reached
        out = {}
        for c, fr in rings.items():
            best = min(fr, key=lambda f: abs(f.t - off[c] - target))
            out[c] = (best, (best.t - off[c] - target) * 1000.0)
        return out

    def snap(self, require_still: bool = True, keep_min_boards: int = 0) -> Dict[str, Any]:
        """Save one matched frame per camera into the session and detect the board in each."""
        s = self.state
        if s is None:
            raise RuntimeError("no live capture running")
        with self._snap_lock:
            st = self.status()
            if require_still and not st["all_still"]:
                moving = sorted(c for c, v in st["cameras"].items() if v["connected"] and not v["still"])
                return {"ok": False, "reason": "not still", "moving": moving}
            picked = self._pick(s)
            if not picked:
                return {"ok": False, "reason": "no frames from any camera"}
            n = self._next_frame(s.session_id, s.cameras)

            def work(item: Tuple[str, Tuple[Frame, float]]) -> Tuple[str, Dict[str, Any]]:
                c, (f, err_ms) = item
                img = s.readers[c].bgr(f)
                d = detect(img, s.board, s.cfg.min_corners, 1.0, n)
                return c, {"corners": len(d) if d is not None else 0, "match_ms": round(err_ms, 1),
                           "stream_frame": f.index, "arrived": f.t, "img": img}

            res = dict(self._pool.map(work, picked.items()))
            boards = sum(1 for v in res.values() if v["corners"] > 0)
            if keep_min_boards and boards < keep_min_boards:
                s.last_snap_t = now()
                return {"ok": False, "reason": f"board seen by {boards} camera(s); need {keep_min_boards}",
                        "cameras": {c: {k: v for k, v in r.items() if k != "img"} for c, r in res.items()}}
            for c, v in res.items():
                out = self.store.path(s.session_id) / "frames" / c
                out.mkdir(parents=True, exist_ok=True)
                cv2.imwrite(str(out / f"{n:06d}.png"), v.pop("img"))
            errs = [abs(v["match_ms"]) for v in res.values()]
            entry = {"frame": n, "t": now(), "still": st["all_still"], "boards": boards,
                     "max_match_ms": round(max(errs), 1) if errs else None,
                     "offsets_used": bool(s.offsets_ms), "cameras": res}
            atomic_write_json(self._log_path(s.session_id), self._log(s.session_id) + [entry])
            s.snaps += 1
            s.last_snap_t = now()
            s.moved_since_snap = False
            s.last_result = {k: v for k, v in entry.items() if k != "cameras"} | {
                "corners": {c: v["corners"] for c, v in res.items()}}
            return {"ok": True, **entry}
