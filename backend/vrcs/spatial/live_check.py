"""Frames of the fixed reference targets from the cameras' live streams.

The cameras already push a 1080p preview to MediaMTX for the Live page
(``vrcs.camera.livestream``); a spatial check reads a few frames from each
stream as one more reader, so recording, temporal sync and the Live page
are not affected.

The baseline intrinsics belong to the recording resolution (for example
6K). The preview is the same sensor image scaled down, so detected corners
are scaled up to the baseline resolution before the movement check. A
preview whose aspect ratio differs from the baseline (a crop, not a scale)
cannot be mapped and that camera is reported as not verified.
"""

from __future__ import annotations

import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, Mapping, Optional, Sequence, Tuple

import numpy as np

from ..calibration.charuco import CameraDetections


def grab_frames(url: str, out_dir: Path, n: int = 5, fps: float = 2.0, timeout_s: float = 25.0) -> Tuple[int, Optional[str]]:
    """Write ``n`` PNG frames (000001.png ...) from a stream. Returns (frames written, error)."""
    exe = shutil.which("ffmpeg")
    if exe is None:
        return 0, "ffmpeg is not installed (needed to read the live streams)"
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [exe, "-hide_banner", "-loglevel", "error", "-nostdin", "-i", url, "-an",
           "-vf", f"fps={fps:g}", "-frames:v", str(int(n)), "-y", str(out_dir / "%06d.png")]
    try:
        p = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=timeout_s,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        err = p.stderr.decode(errors="replace").strip()[-300:] if p.returncode else None
    except subprocess.TimeoutExpired:
        err = f"no picture within {timeout_s:g} s"
    got = len(list(out_dir.glob("*.png")))
    return got, (None if got else err or "no frames")


def grab_all(urls: Mapping[str, str], frames_root: Path, n: int, fps: float, timeout_s: float) -> Dict[str, Tuple[int, Optional[str]]]:
    """Grab every camera at once, so all cameras see the targets at the same moment."""
    with ThreadPoolExecutor(max_workers=max(1, min(16, len(urls)))) as pool:
        futs = {c: pool.submit(grab_frames, u, frames_root / c, n, fps, timeout_s) for c, u in urls.items()}
        return {c: f.result() for c, f in futs.items()}


def rescale_detections(path: Path, target_size: Sequence[int], max_aspect_error: float = 0.01) -> Optional[str]:
    """Scale saved corners in place to ``target_size`` (w, h). Returns an error text, or None."""
    if not path.exists():
        return None
    dets = CameraDetections.load(path)
    w, h = (int(v) for v in dets.image_size)
    W, H = (int(v) for v in target_size)
    if not (w and h and W and H) or (w, h) == (W, H):
        return None
    sx, sy = W / w, H / h
    if abs(sx / sy - 1.0) > max_aspect_error:
        path.unlink()
        return f"live picture {w}x{h} is not a scaled copy of the calibrated {W}x{H} image (aspect ratio differs)"
    for d in dets.detections:
        # Pixel centres: u_big + 0.5 = (u_small + 0.5) * s
        d.corners = (np.asarray(d.corners, dtype=np.float64) + 0.5) * np.array([sx, sy]) - 0.5
    dets.image_size = (W, H)
    dets.save(path)
    return None
