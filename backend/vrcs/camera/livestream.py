"""Live view: cameras stream a 1080p H.264 preview to MediaMTX on the workstation.

    camera --RTMP--> MediaMTX (rtmp://<workstation>:1935/live/CAM_xx) --WebRTC--> dashboard

Each camera gets a custom streaming platform ("VRCS Live", uploaded as
/livestreams/customPlatforms/VRCS.xml) whose server URL already names the
camera, so no stream key is needed. Recording is untouched: the stream is a
separate low-bitrate encode.

What the lab rig taught us (PYXIS 6K, firmware 10.1):
  * The first PUT of activePlatform after uploading a platform may answer 400
    ("Invalid server" / "Invalid profile") and leave the old platform active;
    a second PUT succeeds. So the platform is set, read back and checked, and
    the stream is only started when it really points at VRCS. Otherwise a start
    would push to whatever platform was active before (YouTube...).
  * PUT /livestreams/0/stop answers 403 "stream is active to a different
    destination" for streams started over the API. A running stream then has
    to be stopped on the camera itself (stream button / menu) or by a power
    cycle. ``stop`` reports that plainly instead of pretending.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Mapping, Optional
from xml.sax.saxutils import escape

import httpx

from .blackmagic_api import BlackmagicCamera, CameraAPIError

PLATFORM = "VRCS Live"
SERVER = "Workstation"
QUALITY = "VRCS Preview"
PLATFORM_FILE = "VRCS.xml"
ACTIVE_STATES = {"Connecting", "Streaming", "Flushing"}


def _norm(s: Optional[str]) -> str:
    return "".join(str(s or "").split()).lower()


def stream_path(cam_id: str) -> str:
    """MediaMTX path the camera publishes to."""
    return f"live/{cam_id}"


def platform_xml(cam_id: str, server_ip: str, rtmp_port: int = 1935, bitrate: int = 6_000_000) -> str:
    """Custom platform file: one server whose URL ends in this camera's id."""
    url = f"rtmp://{server_ip}:{rtmp_port}/{stream_path(cam_id)}"
    configs = "\n".join(
        f'                <config resolution="1080p" fps="{fps}">\n'
        f"                    <bitrate>{bitrate}</bitrate>\n"
        "                    <audio-bitrate>128000</audio-bitrate>\n"
        "                    <keyframe-interval>1</keyframe-interval>\n"
        "                </config>"
        for fps in ("24", "25", "30", "50", "60")
    )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<streaming>
    <service>
        <name>{PLATFORM}</name>
        <servers>
            <server>
                <name>{SERVER}</name>
                <url>{escape(url)}</url>
            </server>
        </servers>
        <profiles>
            <profile>
                <name>{QUALITY}</name>
                <low-latency/>
{configs}
            </profile>
        </profiles>
    </service>
</streaming>
"""


def points_at_vrcs(active: Mapping[str, Any]) -> bool:
    return (_norm(active.get("platform")) == _norm(PLATFORM) and _norm(active.get("server")) == _norm(SERVER)
            and _norm(active.get("quality")) == _norm(QUALITY))


async def _put_xml(cam: BlackmagicCamera, xml: str) -> None:
    path = f"/livestreams/customPlatforms/{PLATFORM_FILE}"
    try:
        r = await cam.http.put(f"{cam.base}{path}", content=xml.encode("utf-8"),
                               headers={"Content-Type": "application/xml"}, timeout=cam.timeout)
    except httpx.HTTPError as e:
        raise CameraAPIError(cam.cam_id, path, None, f"{type(e).__name__}: {e}") from e
    if r.status_code >= 400:
        raise CameraAPIError(cam.cam_id, path, r.status_code, r.text[:200])


async def status(cam: BlackmagicCamera) -> Dict[str, Any]:
    """Stream state as the camera reports it."""
    out: Dict[str, Any] = {"camera_id": cam.cam_id, "reachable": False, "status": None, "bitrate": None,
                           "platform": None, "points_at_vrcs": None, "error": None}
    try:
        st, active = await asyncio.gather(cam.get("/livestreams/0"), cam.get("/livestreams/0/activePlatform"))
    except CameraAPIError as e:
        out["error"] = str(e)
        return out
    out.update(reachable=True, status=st.get("status"), bitrate=st.get("bitrate"),
               video_format=st.get("effectiveVideoFormat"), duration=st.get("duration"),
               platform=active.get("platform"), points_at_vrcs=points_at_vrcs(active))
    return out


async def configure(cam: BlackmagicCamera, server_ip: str, rtmp_port: int = 1935, wait_s: float = 10.0,
                    poll_s: float = 0.5, reput_s: float = 2.0) -> Dict[str, Any]:
    """Upload the VRCS platform and make it the active one; read back until it really is.

    After an upload the camera answers the activePlatform PUT with 400 and applies
    it a few seconds later (seen on firmware 10.1), so the read-back decides.
    """
    await _put_xml(cam, platform_xml(cam.cam_id, server_ip, rtmp_port))
    body = {"platform": PLATFORM, "server": SERVER, "quality": QUALITY}
    loop = asyncio.get_running_loop()
    t_end = loop.time() + wait_s
    next_put = 0.0
    last, active = "", {}
    while True:
        if loop.time() >= next_put:
            try:
                await cam.put("/livestreams/0/activePlatform", body)
            except CameraAPIError as e:
                last = str(e)
            next_put = loop.time() + reput_s
        active = await cam.get("/livestreams/0/activePlatform")
        if points_at_vrcs(active):
            return active
        if loop.time() >= t_end:
            break
        await asyncio.sleep(poll_s)
    raise CameraAPIError(cam.cam_id, "/livestreams/0/activePlatform", None,
                         f"camera kept platform {active.get('platform')!r} after {wait_s:.0f} s ({last or 'no error'})")


async def start(cam: BlackmagicCamera, server_ip: str, rtmp_port: int = 1935) -> Dict[str, Any]:
    """Point the camera at VRCS and start its stream. Never starts towards another platform."""
    cur = await status(cam)
    if not cur["reachable"]:
        return {**cur, "ok": False, "action": "none", "message": cur["error"] or "camera unreachable"}
    if cur["status"] in ACTIVE_STATES:
        ok = bool(cur["points_at_vrcs"])
        return {**cur, "ok": ok, "action": "already_streaming",
                "message": "already streaming to CaptureX" if ok else
                f"already streaming to {cur['platform']}: stop it on the camera first"}
    try:
        await configure(cam, server_ip, rtmp_port)
        await cam.put("/livestreams/0/start", {})
    except CameraAPIError as e:
        return {**cur, "ok": False, "action": "start", "message": str(e)}
    return {**(await status(cam)), "ok": True, "action": "start", "message": "started"}


async def stop(cam: BlackmagicCamera) -> Dict[str, Any]:
    """Ask the camera to stop streaming. Firmware 10.1 refuses (403) for API-started streams."""
    cur = await status(cam)
    if not cur["reachable"] or cur["status"] not in ACTIVE_STATES:
        return {**cur, "ok": cur["reachable"], "action": "none", "message": "not streaming" if cur["reachable"] else cur["error"]}
    try:
        await cam.put("/livestreams/0/stop", {})
    except CameraAPIError as e:
        refused = e.status == 403
        return {**cur, "ok": False, "action": "stop", "refused": refused,
                "message": ("the camera refuses remote stop for this stream: stop it with the camera's stream "
                            "button / menu, or power-cycle it") if refused else str(e)}
    return {**(await status(cam)), "ok": True, "action": "stop", "message": "stopped"}


# -- MediaMTX ---------------------------------------------------------------------------
async def mediamtx_state(api_url: str, timeout: float = 2.0) -> Dict[str, Any]:
    """Which paths MediaMTX is receiving, and from which address (so any camera can be found,
    even one publishing to an unexpected path)."""
    out: Dict[str, Any] = {"running": False, "paths": {}, "publishers": {}, "error": None}
    try:
        async with httpx.AsyncClient(timeout=timeout) as http:
            paths = (await http.get(f"{api_url}/v3/paths/list")).json().get("items", [])
            conns = (await http.get(f"{api_url}/v3/rtmpconns/list")).json().get("items", [])
    except (httpx.HTTPError, ValueError) as e:
        out["error"] = f"MediaMTX API not reachable at {api_url} ({type(e).__name__})"
        return out
    out["running"] = True
    out["paths"] = {p["name"]: {"online": bool(p.get("online", p.get("ready"))),
                                "tracks": p.get("tracks") or [], "readers": len(p.get("readers") or [])} for p in paths}
    for c in conns:
        if c.get("state") == "publish" and c.get("remoteAddr"):
            ip = str(c["remoteAddr"]).rsplit(":", 1)[0].strip("[]")
            out["publishers"][ip] = c.get("path")
    return out


def camera_view(cam_id: str, ip: str, mtx: Mapping[str, Any]) -> Dict[str, Any]:
    """Where the dashboard finds this camera's picture."""
    path = (mtx.get("publishers") or {}).get(ip)
    expected = stream_path(cam_id)
    if path is None and (mtx.get("paths") or {}).get(expected, {}).get("online"):
        path = expected
    online = bool(path) and bool((mtx.get("paths") or {}).get(path, {}).get("online", True))
    return {"path": path if online else None, "expected_path": expected, "online": online,
            "unexpected_path": bool(online and path != expected)}


async def gather_status(cams: List[BlackmagicCamera]) -> List[Dict[str, Any]]:
    return list(await asyncio.gather(*(status(c) for c in cams)))
