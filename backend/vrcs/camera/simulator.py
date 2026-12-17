"""PYXIS 6K simulator: the subset of the Camera Control REST API VRCS uses.

One process serves many cameras at http://<host>:<port>/sim/<CAM_ID>/control/api/v1/...
Responses follow the shapes in docs/camera_api/openapi/*.yaml, so the client and
poller can be developed and tested without the rig (contract tests, spec 17).

Test hooks (not part of the camera API):
  GET  /sim/<id>/_ping                 200, or 503 when the camera is "unplugged"
  POST /sim/<id>/_fault  {"offline": bool, "api_error": bool, "focus": float, "zoom": float,
                          "locked": bool, "tc_source": str, "tc_offset_frames": int,
                          "frame_rate": str, "shutter_angle": int,
                          "clock_offset_s": float, "drift_ppm": float, "stream_stop_refused": bool}

Run:  python -m vrcs.camera.simulator --port 9000 --count 16
"""

from __future__ import annotations

import argparse
import math
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse


@dataclass
class SimCamera:
    cam_id: str
    serial: str
    focus: float = 0.42
    zoom_mm: float = 35.0
    iris_stop: float = 5.6
    recording: bool = False
    offline: bool = False
    api_error: bool = False
    record_started: Optional[float] = None
    clips: List[Dict[str, Any]] = field(default_factory=list)
    take: int = 1
    # Sync state: a genlocked rig with shared external timecode by default.
    locked: bool = True
    tc_source: str = "External"
    tc_offset_frames: int = 0
    clock_offset_s: float = 0.0  # sub-frame offset of this camera's own clock (software sync tests)
    drift_ppm: float = 0.0  # how fast its crystal runs against true time
    frame_rate: str = "25"
    shutter_angle: int = 18000
    # Livestream, with the two habits of firmware 10.1 seen on the lab rig.
    stream_status: str = "Idle"
    stream_started: Optional[float] = None
    active_platform: Dict[str, Any] = field(default_factory=lambda: {"platform": "YouTubeRTMP", "server": "Primary", "quality": "StreamingHigh"})
    custom_platforms: Dict[str, str] = field(default_factory=dict)  # file -> xml
    platform_quirk: bool = False  # first activePlatform PUT after an upload answers 400 and changes nothing
    stream_stop_refused: bool = True  # PUT stop answers 403 "different destination"


def create_app(count: int = 16, firmware: str = "9.6") -> FastAPI:
    app = FastAPI(title="PYXIS 6K simulator", version=firmware)
    cams: Dict[str, SimCamera] = {
        f"CAM_{i:02d}": SimCamera(f"CAM_{i:02d}", f"SIM{i:04d}") for i in range(1, count + 1)
    }
    t0 = time.time()

    def cam(cam_id: str) -> SimCamera:
        c = cams.get(cam_id)
        if c is None:
            raise HTTPException(404)
        if c.offline:
            # An unplugged camera never answers; the client sees a timeout/connection error.
            raise HTTPException(503, "offline")
        if c.api_error:
            raise HTTPException(500, "simulated API fault")
        return c

    P = "/sim/{cam_id}/control/api/v1"

    @app.get("/sim/{cam_id}/_ping")
    def ping(cam_id: str) -> Response:
        c = cams.get(cam_id)
        return Response(status_code=503 if (c is None or c.offline) else 200)

    @app.post("/sim/{cam_id}/_fault")
    async def fault(cam_id: str, request: Request) -> Dict[str, Any]:
        c = cams[cam_id]
        body = await request.json()
        for k in ("offline", "api_error"):
            if k in body:
                setattr(c, k, bool(body[k]))
        if "focus" in body:
            c.focus = float(body["focus"])
        if "zoom" in body:
            c.zoom_mm = float(body["zoom"])
        for k, conv in (("locked", bool), ("tc_source", str), ("tc_offset_frames", int), ("frame_rate", str), ("shutter_angle", int),
                         ("clock_offset_s", float), ("drift_ppm", float), ("stream_stop_refused", bool)):
            if k in body:
                setattr(c, k, conv(body[k]))
        return {"ok": True}

    @app.get(P + "/system")
    def system(cam_id: str) -> Dict[str, Any]:
        cam(cam_id)
        return {
            "codecFormat": {"codec": "ProRes:HQ", "container": "MOV"},
            "videoFormat": {"name": "6048x4032p25", "frameRate": "25", "height": 4032, "width": 6048, "interlaced": False},
        }

    @app.get(P + "/system/product")
    def product(cam_id: str) -> Dict[str, Any]:
        c = cam(cam_id)
        return {"deviceName": f"{c.cam_id} ({c.serial})", "productName": "Blackmagic PYXIS 6K", "softwareVersion": firmware}

    @app.get(P + "/system/format")
    def fmt(cam_id: str) -> Dict[str, Any]:
        c = cam(cam_id)
        return {
            "codec": "ProRes:HQ",
            "frameRate": c.frame_rate,
            "offSpeedEnabled": False,
            "recordResolution": {"width": 6048, "height": 4032},
            "sensorResolution": {"width": 6048, "height": 4032},
        }

    @app.get(P + "/lens/focus")
    def focus(cam_id: str) -> Dict[str, Any]:
        return {"normalised": cam(cam_id).focus}

    @app.get(P + "/lens/zoom")
    def zoom(cam_id: str) -> Dict[str, Any]:
        c = cam(cam_id)
        return {"focalLength": c.zoom_mm, "normalised": 0.0}

    @app.get(P + "/lens/iris")
    def iris(cam_id: str) -> Dict[str, Any]:
        c = cam(cam_id)
        return {"continuousApertureAutoExposure": False, "apertureStop": c.iris_stop, "normalised": 0.4, "apertureNumber": 56}

    @app.get(P + "/video/iso")
    def iso(cam_id: str) -> Dict[str, Any]:
        cam(cam_id)
        return {"iso": 400}

    @app.get(P + "/video/shutter")
    def shutter(cam_id: str) -> Dict[str, Any]:
        return {"shutterAngle": cam(cam_id).shutter_angle}

    @app.get(P + "/video/whiteBalance")
    def wb(cam_id: str) -> Dict[str, Any]:
        cam(cam_id)
        return {"whiteBalance": 5600}

    @app.get(P + "/transports/0/record")
    def get_record(cam_id: str) -> Dict[str, Any]:
        return {"recording": cam(cam_id).recording}

    def clock(c: SimCamera, t: Optional[float] = None) -> float:
        """This camera's timecode clock, in seconds, at true time t."""
        el = (time.time() if t is None else t) - t0
        return el * (1.0 + c.drift_ppm * 1e-6) + c.tc_offset_frames / 25.0 + c.clock_offset_s

    def _start(c: SimCamera, clip_name: Optional[str]) -> None:
        c.recording = True
        c.record_started = time.time()
        c.clips.append({"name": clip_name or f"A001_C{c.take:03d}.mov"})

    def _stop(c: SimCamera) -> None:
        if c.recording and c.record_started is not None:
            dur = max(1, int((time.time() - c.record_started) * 25))
            clip = c.clips[-1]
            clip.update(
                {
                    "clipUniqueId": c.take,
                    "filePath": clip.pop("name"),
                    "fileSize": dur * 2_500_000,
                    "codecFormat": {"codec": "ProRes:HQ", "container": "MOV"},
                    "videoFormat": {"name": "6048x4032p25", "frameRate": "25", "width": 6048, "height": 4032, "interlaced": False},
                    "startTimecode": _tc(clock(c, c.record_started)),
                    "durationTimecode": _tc(dur / 25.0),
                    "frameCount": dur,
                }
            )
            c.take += 1
        c.recording = False

    @app.post(P + "/transports/0/record", status_code=204)
    async def post_record(cam_id: str, request: Request) -> Response:
        c = cam(cam_id)
        body = await request.json() if (await request.body()) else {}
        _start(c, body.get("clipName"))
        return Response(status_code=204)

    @app.put(P + "/transports/0/record", status_code=204)
    async def put_record(cam_id: str, request: Request) -> Response:
        c = cam(cam_id)
        body = await request.json()
        _start(c, body.get("clipName")) if body.get("recording") else _stop(c)
        return Response(status_code=204)

    @app.post(P + "/transports/0/stop", status_code=204)
    def post_stop(cam_id: str) -> Response:
        _stop(cam(cam_id))
        return Response(status_code=204)

    @app.get(P + "/transports/0/timecode")
    def timecode(cam_id: str) -> Dict[str, Any]:
        c = cam(cam_id)
        tc = _tc(clock(c))
        return {"display": tc, "timeline": tc}

    @app.get(P + "/transports/0/timecode/source")
    def tc_source(cam_id: str) -> Dict[str, Any]:
        return {"source": "Clip", "timecodeInputSource": cam(cam_id).tc_source}

    @app.get(P + "/camera/timingReferenceLock")
    def lock(cam_id: str) -> Dict[str, Any]:
        return {"locked": cam(cam_id).locked}

    @app.get(P + "/clips")
    def clips(cam_id: str) -> Dict[str, Any]:
        c = cam(cam_id)
        return {"clips": [k for k in c.clips if "filePath" in k]}

    @app.get(P + "/media/workingset")
    def workingset(cam_id: str) -> Dict[str, Any]:
        cam(cam_id)
        return {"size": 1, "workingset": [{"index": 0, "activeDisk": True, "volume": "CFX1", "deviceName": "cfx1", "remainingRecordTime": 7200, "totalSpace": 2_000_000_000_000, "remainingSpace": 1_500_000_000_000, "clipCount": 0}]}

    # -- livestream -------------------------------------------------------------
    def _known_platforms(c: SimCamera) -> Dict[str, Dict[str, str]]:
        out = {"YouTube RTMP": {"server": "Primary", "quality": "Streaming High"}}
        for xml in c.custom_platforms.values():
            name = re.search(r"<service>\s*<name>([^<]+)</name>", xml)
            srv = re.search(r"<server>\s*<name>([^<]+)</name>", xml)
            prof = re.search(r"<profile>\s*<name>([^<]+)</name>", xml)
            if name and srv and prof:
                out[name.group(1)] = {"server": srv.group(1), "quality": prof.group(1)}
        return out

    @app.get(P + "/livestreams/0")
    def stream_state(cam_id: str) -> Dict[str, Any]:
        c = cam(cam_id)
        live = c.stream_status != "Idle"
        dur = int((time.time() - (c.stream_started or time.time())) * 1000) if live else 0
        return {"status": c.stream_status, "bitrate": 6_000_000 if live else 0, "cache": 3.0 if live else 0.0,
                "duration": dur, "effectiveVideoFormat": "1920x1080p25"}

    @app.get(P + "/livestreams/0/activePlatform")
    def get_platform(cam_id: str) -> Dict[str, Any]:
        return {k: "".join(v.split()) for k, v in cam(cam_id).active_platform.items()}  # the camera drops spaces

    @app.put(P + "/livestreams/0/activePlatform")
    async def put_platform(cam_id: str, request: Request) -> Response:
        c = cam(cam_id)
        if c.stream_status != "Idle":
            return JSONResponse({"error": "Stream control cannot be performed: stream is active to a different destination"}, 403)
        body = await request.json()
        if c.platform_quirk:
            c.platform_quirk = False
            return JSONResponse({"error": "Invalid server"}, 400)
        known = _known_platforms(c).get(body.get("platform", ""))
        if known is None or known["server"] != body.get("server") or known["quality"] != body.get("quality"):
            return JSONResponse({"error": "Invalid profile"}, 400)
        c.active_platform = {"platform": body["platform"], "server": body["server"], "quality": body["quality"]}
        return Response(status_code=204)

    @app.put(P + "/livestreams/customPlatforms/{filename}")
    async def put_custom(cam_id: str, filename: str, request: Request) -> Response:
        c = cam(cam_id)
        c.custom_platforms[filename] = (await request.body()).decode("utf-8")
        c.platform_quirk = True
        return Response(status_code=204)

    @app.put(P + "/livestreams/0/start")
    def stream_start(cam_id: str) -> Response:
        c = cam(cam_id)
        if c.stream_status == "Idle":
            c.stream_status, c.stream_started = "Streaming", time.time()
        return Response(status_code=204)

    @app.put(P + "/livestreams/0/stop")
    def stream_stop(cam_id: str) -> Response:
        c = cam(cam_id)
        if c.stream_status != "Idle" and c.stream_stop_refused:
            return JSONResponse({"error": "Stream control cannot be performed: stream is active to a different destination"}, 403)
        c.stream_status, c.stream_started = "Idle", None
        return Response(status_code=204)

    @app.exception_handler(HTTPException)
    async def http_exc(_req: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)

    app.state.cameras = cams
    return app


def _tc(seconds: float, fps: int = 25) -> str:
    f = int(math.floor(seconds * fps + 1e-9))  # a timecode shows the frame in progress
    return f"{f // (3600 * fps) % 24:02d}:{f // (60 * fps) % 60:02d}:{f // fps % 60:02d}:{f % fps:02d}"


def write_inventory(path: str, host: str = "127.0.0.1", port: int = 9000, count: int = 16) -> None:
    """A cameras.sim.yaml pointing VRCS at this simulator."""
    import yaml

    cams = []
    for i in range(1, count + 1):
        cid = f"CAM_{i:02d}"
        cams.append(
            {
                "id": cid,
                "ip": f"192.168.10.{100 + i}",
                "api_base": f"http://{host}:{port}/sim/{cid}/control/api/v1",
                "mount_label": f"Ring {'A' if i <= count // 2 else 'B'}, {((i - 1) % (count // 2)) * 45 + (22.5 if i > count // 2 else 0)} deg",
                "model": "Blackmagic PYXIS 6K",
                "lens": {"model": "simulated", "focal_mm": 35},
            }
        )
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump({"network": {"workstation_ip": host}, "cameras": cams}, f, sort_keys=False)


def main() -> None:
    import uvicorn

    ap = argparse.ArgumentParser(description="PYXIS 6K REST API simulator")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9000)
    ap.add_argument("--count", type=int, default=16)
    ap.add_argument("--write-inventory", metavar="PATH", help="also write a cameras.sim.yaml for VRCS")
    a = ap.parse_args()
    if a.write_inventory:
        write_inventory(a.write_inventory, a.host, a.port, a.count)
    uvicorn.run(create_app(a.count), host=a.host, port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
