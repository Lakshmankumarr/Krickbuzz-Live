import asyncio
import json
import logging
from collections import defaultdict
from typing import Any, Dict, Optional, Set

from fastapi import WebSocket
from app.config import settings

logger = logging.getLogger("krikbuzz.realtime")


class MatchHub:
    """
    In-memory WebSocket fan-out hub with optional Redis pub/sub (G1) for multi-instance scaling.
    Guarantees non-blocking concurrent fan-out to 50+ clients well under 1 second.
    """

    def __init__(self) -> None:
        self._rooms: Dict[str, Set[WebSocket]] = defaultdict(set)
        self._lock = asyncio.Lock()
        self._redis = None
        self._pubsub = None
        self._listener_task: Optional[asyncio.Task] = None
        self._redis_channel = "krikbuzz:events"

    async def start(self) -> None:
        if not settings.redis_url:
            logger.info("WebSocket hub running in single-instance in-memory mode.")
            return
        try:
            import redis.asyncio as aioredis  # type: ignore

            self._redis = aioredis.from_url(settings.redis_url, decode_responses=True)
            await self._redis.ping()
            self._pubsub = self._redis.pubsub()
            await self._pubsub.subscribe(self._redis_channel)
            self._listener_task = asyncio.create_task(self._redis_listener())
            logger.info("WebSocket hub connected to Redis pub/sub at %s", settings.redis_url)
        except Exception as exc:
            logger.warning("Redis unavailable (%s); falling back to in-memory hub.", exc)
            self._redis = None
            self._pubsub = None

    async def stop(self) -> None:
        if self._listener_task:
            self._listener_task.cancel()
            try:
                await self._listener_task
            except asyncio.CancelledError:
                pass
        if self._pubsub:
            try:
                await self._pubsub.unsubscribe(self._redis_channel)
                await self._pubsub.close()
            except Exception:
                pass
        if self._redis:
            try:
                await self._redis.close()
            except Exception:
                pass

    async def _redis_listener(self) -> None:
        assert self._pubsub is not None
        async for msg in self._pubsub.listen():
            if msg.get("type") != "message":
                continue
            try:
                envelope = json.loads(msg["data"])
                await self._local_broadcast(envelope["match_id"], envelope["payload"])
            except Exception as exc:
                logger.debug("Invalid Redis pub/sub envelope: %s", exc)

    async def register(self, match_id: str, ws: WebSocket) -> None:
        async with self._lock:
            self._rooms[match_id].add(ws)

    async def unregister(self, match_id: str, ws: WebSocket) -> None:
        async with self._lock:
            room = self._rooms.get(match_id)
            if room and ws in room:
                room.discard(ws)
                if not room:
                    self._rooms.pop(match_id, None)

    async def client_count(self, match_id: str) -> int:
        async with self._lock:
            return len(self._rooms.get(match_id, ()))

    async def broadcast(self, match_id: str, payload: Dict[str, Any]) -> None:
        if self._redis is not None:
            try:
                envelope = json.dumps({"match_id": match_id, "payload": payload})
                await self._redis.publish(self._redis_channel, envelope)
                return
            except Exception as exc:
                logger.warning("Redis publish failed (%s); sending locally.", exc)
        await self._local_broadcast(match_id, payload)

    async def _local_broadcast(self, match_id: str, payload: Dict[str, Any]) -> None:
        async with self._lock:
            targets = list(self._rooms.get(match_id, ()))
        if not targets:
            return

        message = json.dumps(payload)

        async def _send(ws: WebSocket) -> Optional[WebSocket]:
            try:
                await asyncio.wait_for(ws.send_text(message), timeout=1.0)
                return None
            except Exception:
                return ws

        results = await asyncio.gather(*(_send(ws) for ws in targets), return_exceptions=False)
        dead = [ws for ws in results if ws is not None]
        if dead:
            async with self._lock:
                room = self._rooms.get(match_id)
                if room:
                    for ws in dead:
                        room.discard(ws)


hub = MatchHub()
