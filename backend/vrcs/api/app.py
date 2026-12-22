"""FastAPI application: REST under /api, one WebSocket at /ws, the dashboard at / (spec 5, 11).

Run:  uvicorn vrcs.api.app:app --host <lab-LAN address> --port 8080
Serve on the lab LAN only (NFR-11); nginx in docker-compose does this.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from pathlib import Path
from typing import Any, AsyncIterator, Dict, Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select

from .. import __version__
from ..calibration.charuco import BoardSpec
from ..calibration.intrinsic import CalibrationError
from ..camera.poller import CameraStatus, Health, Poller
from ..config import REPO_ROOT, board_files, data_root, inventory_path as default_inventory_path, load_inventory, settings
from ..db import models as m
from ..db import repository as repo
from ..db.session import Database
from ..jobs.events import hub
from ..jobs.runner import make_runner
from . import routes_calibration, routes_cameras, routes_live, routes_monitoring, routes_sessions, routes_setup, routes_spatial, routes_system
from .state import AppState

log = logging.getLogger("vrcs")


def _error(code: str, message: str, status: int, details: Optional[Dict[str, Any]] = None) -> JSONResponse:
    """One error body everywhere, so the UI can show readable guidance (spec 11)."""
    return JSONResponse({"error": {"code": code, "message": message, "details": repo.to_jsonable(details or {})}}, status_code=status)


def _bootstrap(db: Database, inventory: Any) -> None:
    with db.session() as s:
        repo.sync_inventory(s, inventory)
        for _name, path in board_files().items():
            try:
                repo.board_row_from_spec(s, BoardSpec.from_yaml(path))
            except Exception:  # noqa: BLE001 - a bad board file must not stop the API
                log.exception("could not register board %s", path)
        pw = os.environ.get("VRCS_BOOTSTRAP_ADMIN_PASSWORD")
        if pw and not s.scalar(select(m.User).limit(1)):
            repo.create_user(s, os.environ.get("VRCS_BOOTSTRAP_ADMIN_NAME", "admin"), "admin", pw)
            log.warning("created bootstrap admin user; change its password")


def _make_on_status(db: Database) -> Any:
    async def on_status(st: CameraStatus, changed: bool) -> None:
        d = st.to_dict()
        alert = None
        with db.session() as s:
            repo.record_status(s, d)
            if changed and st.state in (Health.OFFLINE, Health.DEGRADED):
                text = f"{st.state.value.capitalize()}: no answer from the camera" if st.state == Health.OFFLINE else "Degraded: camera reachable but its API is failing"
                a = repo.create_alert(s, "medium", "poller", text + ". No geometry claim is made.", st.camera_id)
                alert = {"type": "alert", "severity": a.severity, "camera_id": st.camera_id, "text": a.text, "id": a.id}
            elif changed and st.optics_changed:
                a = repo.create_alert(s, "high", "poller", "Optics changed: " + "; ".join(st.optics_reasons) + ". Intrinsics may be out of date.", st.camera_id)
                alert = {"type": "alert", "severity": a.severity, "camera_id": st.camera_id, "text": a.text, "id": a.id}
        hub.publish({"type": "camera_status", "changed": changed, **d})
        if alert:
            hub.publish(alert)

    return on_status


def create_app(db_url: Optional[str] = None, start_poller: Optional[bool] = None, inventory_path: Optional[Path] = None) -> FastAPI:
    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db = Database(db_url)
        inventory = load_inventory(inventory_path)
        _bootstrap(db, inventory)
        hub.bind_loop(asyncio.get_running_loop())
        runner = make_runner(db, hub)
        n = runner.recover_interrupted()
        if n:
            log.warning("%d interrupted job(s) marked failed", n)
        state = AppState(db=db, hub=hub, runner=runner, inventory=inventory, root=data_root(),
                         inventory_file=Path(inventory_path) if inventory_path else default_inventory_path())
        poll_on = start_poller if start_poller is not None else os.environ.get("VRCS_POLLER", "on") != "off"
        tasks = [asyncio.create_task(hub.relay_from_redis())]
        if poll_on:
            cfg = settings()

            def lens() -> Dict[str, Any]:
                with db.session() as s:
                    return repo.baseline_lens(s)

            def make_poller(cameras: Any) -> Poller:
                return Poller(
                    cameras, _make_on_status(db), float(cfg["polling"]["interval_s"]), float(cfg["polling"]["timeout_s"]),
                    int(cfg["polling"]["fail_count"]), str(cfg["polling"].get("ping_method", "auto")),
                    baseline_lens=lens, optics_tolerance=cfg["monitoring"]["optics_tolerance"],
                )

            state.poller_factory = make_poller
        if poll_on and inventory.cameras:
            state.poller = state.poller_factory(inventory.cameras)
            state.poller.start()
            if settings().get("live", {}).get("autostart_mediamtx", True):
                async def _mtx() -> None:
                    try:
                        await routes_live.ensure_mediamtx(routes_live.live_cfg(state), state.root)
                    except Exception:  # noqa: BLE001 - live view is optional
                        log.exception("could not start MediaMTX")

                tasks.append(asyncio.create_task(_mtx()))

        async def prune_daily() -> None:
            while True:
                with db.session() as s:
                    n = repo.prune_status(s, 30)
                if n:
                    log.info("pruned %d camera_status rows older than 30 days", n)
                await asyncio.sleep(24 * 3600)

        tasks.append(asyncio.create_task(prune_daily()))
        if poll_on:
            from ..spatial import watch as spatial_watch

            tasks.append(asyncio.create_task(spatial_watch.run(state, routes_spatial.watch_state(state))))
        app.state.vrcs = state
        try:
            yield
        finally:
            for t in tasks:
                t.cancel()
            if state.poller:
                await state.poller.stop()
            if state.live_capture is not None:
                state.live_capture.stop()  # ends the ffmpeg decoders
            runner.shutdown()

    app = FastAPI(
        title="MI-RA CaptureX API",
        version=__version__,
        description="MI-RA CaptureX - Advanced Multimodal Data Capture (rig calibration and camera monitoring)",
        lifespan=lifespan,
    )
    origins = [o for o in os.environ.get("VRCS_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",") if o]
    app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["*"], allow_headers=["*"])

    @app.exception_handler(repo.DomainError)
    async def domain_error(_r: Request, e: repo.DomainError) -> JSONResponse:
        return _error(e.code, e.message, e.status, e.details)

    @app.exception_handler(CalibrationError)
    async def calibration_error(_r: Request, e: CalibrationError) -> JSONResponse:
        return _error(e.code, e.message, 422, e.details)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_r: Request, e: RequestValidationError) -> JSONResponse:
        return _error("VALIDATION_ERROR", "the request is not valid", 422, {"errors": repo.to_jsonable(e.errors())})

    for r in (routes_system, routes_cameras, routes_sessions, routes_calibration, routes_monitoring, routes_setup, routes_spatial):
        app.include_router(r.router)
    app.include_router(routes_cameras.sync_router)
    app.include_router(routes_live.router)

    dist = Path(os.environ.get("VRCS_FRONTEND_DIST", REPO_ROOT / "frontend" / "dist"))
    if dist.exists():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        root = dist.resolve()

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str) -> FileResponse:
            f = (root / path).resolve()
            # Only files inside dist/ are served; everything else is the app shell.
            if path and f.is_file() and root in f.parents:
                return FileResponse(f)
            return FileResponse(root / "index.html")

    return app


app = create_app()
