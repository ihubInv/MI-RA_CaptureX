"""Shared services for the API process."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from fastapi import Request

from ..acquisition.sessions import SessionStore
from ..camera.poller import Poller
from ..config import Inventory, data_root, settings
from ..db.session import Database
from ..jobs.events import EventHub


@dataclass
class AppState:
    db: Database
    hub: EventHub
    runner: Any
    inventory: Inventory
    poller: Optional[Poller] = None
    root: Path = data_root()
    live_capture: Any = None  # acquisition.live_capture.LiveCapture, made on first use
    live_task: Any = None  # asyncio task running auto capture
    inventory_file: Optional[Path] = None  # the cameras.yaml this process loaded (rig setup saves there)
    poller_factory: Any = None  # cameras -> Poller; rig setup uses it to restart polling with a new inventory
    spatial_watch: Any = None  # spatial.watch.WatchState: periodic spatial check

    @property
    def sessions(self) -> SessionStore:
        return SessionStore(self.root)

    @property
    def profiles_root(self) -> Path:
        return self.root / settings()["paths"]["profiles_root"]


def get_state(request: Request) -> AppState:
    return request.app.state.vrcs  # type: ignore[no-any-return]
