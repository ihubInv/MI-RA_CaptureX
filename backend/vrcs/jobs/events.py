"""Live events for the dashboard: camera_status, job_progress, alert (spec 11, 12).

In one process (development) events go straight to WebSocket subscribers.
With a separate worker (Docker Compose), the worker publishes to Redis and
the API relays the channel to its subscribers.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from typing import Any, Dict, Optional, Set

log = logging.getLogger(__name__)
CHANNEL = "vrcs:events"


class EventHub:
    def __init__(self) -> None:
        self._subs: Set["asyncio.Queue[Dict[str, Any]]"] = set()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._redis: Any = None
        url = os.environ.get("VRCS_REDIS_URL")
        if url:
            try:
                import redis  # type: ignore[import-untyped]

                self._redis = redis.Redis.from_url(url)
            except Exception:  # noqa: BLE001 - redis optional
                log.warning("VRCS_REDIS_URL set but redis is unavailable; events stay in-process")

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self) -> "asyncio.Queue[Dict[str, Any]]":
        q: "asyncio.Queue[Dict[str, Any]]" = asyncio.Queue(maxsize=1000)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: "asyncio.Queue[Dict[str, Any]]") -> None:
        self._subs.discard(q)

    def _deliver(self, event: Dict[str, Any]) -> None:
        for q in list(self._subs):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass  # a stalled browser tab must not block everyone else

    def publish(self, event: Dict[str, Any]) -> None:
        """Safe to call from any thread or process."""
        if self._redis is not None and self._loop is None:
            # Worker process: hand off to the API through Redis.
            try:
                self._redis.publish(CHANNEL, json.dumps(event, default=str))
                return
            except Exception:  # noqa: BLE001
                log.exception("redis publish failed")
        if self._loop is None:
            return
        if threading.current_thread() is threading.main_thread() and _running_loop() is self._loop:
            self._deliver(event)
        else:
            self._loop.call_soon_threadsafe(self._deliver, event)

    async def relay_from_redis(self) -> None:
        """API process: forward events published by workers."""
        if self._redis is None:
            return
        pubsub = self._redis.pubsub()
        pubsub.subscribe(CHANNEL)
        loop = asyncio.get_running_loop()
        while True:
            msg = await loop.run_in_executor(None, lambda: pubsub.get_message(timeout=1.0))
            if msg and msg.get("type") == "message":
                try:
                    self._deliver(json.loads(msg["data"]))
                except ValueError:
                    pass

    @property
    def subscribers(self) -> int:
        return len(self._subs)


def _running_loop() -> Optional[asyncio.AbstractEventLoop]:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


hub = EventHub()
