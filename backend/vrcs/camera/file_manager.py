"""The camera's built-in web file manager: list and download the clips on its drive.

Besides the Camera Control REST API, the camera serves "Blackmagic Web File Manager"
on port 80. Its JSON listing and plain HTTP downloads (with byte ranges) let VRCS
fetch a take over the network, without taking the drives out:

    GET /mounts/                          -> [{"name": "usb/Extreme Pro", "type": "directory", ...}]
    GET /mounts/usb/Extreme Pro/          -> files and folders on that drive (name, type, size)
    GET /mounts/usb/Extreme Pro/<file>    -> the file (Range supported)

Next to every BRAW clip the camera writes an H.264 proxy, Proxy/<clip>.mp4 (1920x1080,
same frames and start timecode), which VRCS can decode directly.

The file manager has no login and also accepts PUT, MKCOL and DELETE: VRCS only reads.
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

PROXY_DIR = "Proxy"
CHUNK = 1 << 20


class FileManagerError(Exception):
    pass


_LOCKS: Dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock_for(dest: Path) -> threading.Lock:
    """One writer per destination file in this process (two jobs fetching the same take)."""
    key = str(Path(dest).resolve()).lower()
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.Lock())


def root_url(base_url: str) -> str:
    """http://<ip>/control/api/v1 -> http://<ip>/mounts/ (the simulator keeps its prefix)."""
    b = base_url.rstrip("/")
    if b.endswith("/control/api/v1"):
        b = b[: -len("/control/api/v1")]
    return b + "/mounts/"


def _url(root: str, *parts: str) -> str:
    return root + "/".join(urllib.parse.quote(p.strip("/"), safe="/") for p in parts if p)


def listdir(root: str, path: str = "", timeout: float = 5.0) -> List[Dict[str, Any]]:
    url = _url(root, path) + ("/" if path else "")
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", "replace") or "[]")
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise FileManagerError(f"cannot list {url}: {e}") from e
    return [d for d in data if isinstance(d, dict) and d.get("name")] if isinstance(data, list) else []


def _stem(name: str) -> str:
    return Path(name).stem.lower()


def locate(root: str, clip_name: str, timeout: float = 5.0) -> Dict[str, Optional[Dict[str, Any]]]:
    """Where the camera keeps clip ``clip_name`` and its proxy, on any mounted drive."""
    want = _stem(clip_name)
    out: Dict[str, Optional[Dict[str, Any]]] = {"braw": None, "proxy": None}
    for m in listdir(root, "", timeout):
        if m.get("type") != "directory":
            continue
        mount = str(m["name"])
        try:
            entries = listdir(root, mount, timeout)
        except FileManagerError:
            continue
        for e in entries:
            if e.get("type") == "file" and _stem(e["name"]) == want and out["braw"] is None:
                out["braw"] = {"url": _url(root, mount, e["name"]), "name": e["name"], "size": e.get("size"), "mount": mount}
        if out["proxy"] is None and any(e.get("type") == "directory" and e["name"] == PROXY_DIR for e in entries):
            try:
                for e in listdir(root, f"{mount}/{PROXY_DIR}", timeout):
                    if e.get("type") == "file" and _stem(e["name"]) == want:
                        out["proxy"] = {"url": _url(root, mount, PROXY_DIR, e["name"]), "name": e["name"],
                                        "size": e.get("size"), "mount": mount}
                        break
            except FileManagerError:
                pass
        if out["braw"] and out["proxy"]:
            break
    return out


def download(
    url: str,
    dest: Path,
    size: Optional[int] = None,
    progress: Optional[Callable[[int], None]] = None,
    timeout: float = 30.0,
    cancelled: Optional[Callable[[], bool]] = None,
) -> int:
    """Download ``url`` to ``dest`` (via dest.part, resumed with a byte range if one is there).

    A finished file of the expected size is kept as it is. ``progress`` gets the bytes added.
    Returns the file size.
    """
    dest = Path(dest)
    with _lock_for(dest):
        return _download(url, dest, size, progress, timeout, cancelled)


def _download(url: str, dest: Path, size: Optional[int], progress: Optional[Callable[[int], None]],
              timeout: float, cancelled: Optional[Callable[[], bool]]) -> int:
    if size is not None and dest.exists() and dest.stat().st_size == size:
        if progress:
            progress(size)
        return size
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    have = part.stat().st_size if part.exists() else 0
    if size is not None and have > size:
        part.unlink()
        have = 0
    req = urllib.request.Request(url, headers={"Range": f"bytes={have}-"} if have else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if have and r.status != 206:  # no range support: start again
                have = 0
            if progress and have:
                progress(have)
            with open(part, "ab" if have else "wb") as f:
                while True:
                    if cancelled and cancelled():
                        raise FileManagerError("cancelled")
                    buf = r.read(CHUNK)
                    if not buf:
                        break
                    f.write(buf)
                    if progress:
                        progress(len(buf))
    except urllib.error.HTTPError as e:
        if e.code == 416 and size is not None and have == size:
            pass  # already complete
        else:
            raise FileManagerError(f"download {url}: HTTP {e.code}") from e
    except (urllib.error.URLError, OSError) as e:
        raise FileManagerError(f"download {url}: {e}") from e
    got = part.stat().st_size
    if size is not None and got != size:
        raise FileManagerError(f"download {url}: got {got} of {size} bytes (run again to resume)")
    part.replace(dest)
    return got
