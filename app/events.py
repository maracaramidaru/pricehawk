"""
A tiny in-process event bus (Observer pattern).

Writing a price is a *synchronous* database change; telling the world about it (WebSocket clients,
webhooks) is *asynchronous* best-effort work. The service publishes an event and does not know who listens.
Sync endpoints run in a thread pool, so handlers are marshalled onto the main event loop.
"""
import asyncio
import concurrent.futures
import logging
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Awaitable, Callable

logger = logging.getLogger("pricehawk.events")


@dataclass(frozen=True)
class PriceRecorded:
    type = "price.recorded"
    asset_id: int
    asset_name: str
    price: float
    previous_price: float | None
    recorded_at: datetime
    quote_currency: str
    source: str


@dataclass(frozen=True)
class AlertTriggered:
    type = "alert.triggered"
    asset_id: int
    asset_name: str
    rule_id: int
    direction: str
    threshold: float
    price: float
    quote_currency: str
    triggered_at: datetime


Handler = Callable[[object], Awaitable[None]]


class EventBus:
    def __init__(self) -> None:
        self._handlers: dict[type, list[Handler]] = defaultdict(list)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._pending: set[concurrent.futures.Future] = set()

    def bind_loop(self, loop: asyncio.AbstractEventLoop | None) -> None:
        self._loop = loop

    def subscribe(self, event_type: type, handler: Handler) -> None:
        self._handlers[event_type].append(handler)

    def publish(self, event: object) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        for handler in self._handlers.get(type(event), []):
            future = asyncio.run_coroutine_threadsafe(self._safe(handler, event), loop)
            self._pending.add(future)
            future.add_done_callback(self._pending.discard)

    @staticmethod
    async def _safe(handler: Handler, event: object) -> None:
        try:
            await handler(event)
        except Exception:
            logger.exception("event handler %s failed", getattr(handler, "__qualname__", handler))

    def wait_idle(self, timeout: float = 5.0) -> bool:
        """Block (from a non-loop thread) until all handlers finished. Used by tests."""
        pending = list(self._pending)
        done, not_done = concurrent.futures.wait(pending, timeout=timeout)
        return not not_done


def event_to_dict(event: object) -> dict:
    """JSON-friendly view of an event (datetimes become ISO-8601 UTC strings)."""
    from app.timeutil import iso_z

    data = asdict(event)
    return {key: (iso_z(value) if isinstance(value, datetime) else value) for key, value in data.items()}
