"""实时事件总线（默认内存 asyncio Pub/Sub + WebSocket 连接管理，可平滑接入 Redis Pub/Sub）。"""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from typing import Any

from fastapi import WebSocket


class EventBus:
    def __init__(self) -> None:
        self._connections: dict[str, set[WebSocket]] = defaultdict(set)
        self._lock = asyncio.Lock()

    async def register(self, channel: str, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            self._connections[channel].add(ws)

    async def unregister(self, channel: str, ws: WebSocket) -> None:
        async with self._lock:
            self._connections[channel].discard(ws)

    async def publish(self, channel: str, payload: dict[str, Any]) -> None:
        async with self._lock:
            targets = list(self._connections.get(channel, set()))
        text = json.dumps(payload, ensure_ascii=False)
        stale: list[WebSocket] = []
        for ws in targets:
            try:
                await ws.send_text(text)
            except Exception:
                stale.append(ws)
        if stale:
            async with self._lock:
                for ws in stale:
                    self._connections[channel].discard(ws)
