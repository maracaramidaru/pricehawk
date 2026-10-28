"""WebSocket fan-out: an event-bus subscriber that pushes events to connected browsers."""
import asyncio
import logging

from fastapi import WebSocket

from app.events import event_to_dict

logger = logging.getLogger("pricehawk.realtime")


class ConnectionManager:
    def __init__(self) -> None:
        self._clients: dict[WebSocket, int | None] = {}

    @property
    def count(self) -> int:
        return len(self._clients)

    async def connect(self, websocket: WebSocket, asset_id: int | None = None) -> None:
        await websocket.accept()
        self._clients[websocket] = asset_id

    def disconnect(self, websocket: WebSocket) -> None:
        self._clients.pop(websocket, None)

    async def broadcast(self, message: dict, asset_id: int) -> None:
        for websocket, wanted in list(self._clients.items()):
            if wanted is not None and wanted != asset_id:
                continue
            try:
                await asyncio.wait_for(websocket.send_json(message), timeout=2)
            except Exception:
                self.disconnect(websocket)

    async def on_event(self, event) -> None:
        await self.broadcast({"type": event.type, "data": event_to_dict(event)}, event.asset_id)
