import asyncio
import logging
from datetime import datetime, timedelta
from typing import Callable

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.errors import ConflictError
from app.events import EventBus
from app.models import Asset
from app.services import diagnostics, prices
from app.sources import SourceRegistry
from app.timeutil import utcnow

logger = logging.getLogger("pricehawk.scheduler")
MAX_BACKOFF = timedelta(hours=6)


class Scheduler:
    def __init__(
        self, session_factory: sessionmaker[Session], sources: SourceRegistry, bus: EventBus,
        settings: Settings, clock: Callable[[], datetime] = utcnow,
    ):
        self._session_factory = session_factory
        self._sources = sources
        self._bus = bus
        self._settings = settings
        self._clock = clock
        self.last_tick_at: datetime | None = None
        self.polled_total = 0

    async def run_forever(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("scheduler tick failed")
            await asyncio.sleep(self._settings.scheduler_tick_seconds)

    async def tick(self) -> int:
        now = self._clock()
        due = await asyncio.to_thread(self._select_due, now)
        self.last_tick_at = now
        for asset_id, source_name, ref in due:
            self.polled_total += 1
            await self._poll_one(asset_id, source_name, ref, now)
        return len(due)

    def _select_due(self, now: datetime) -> list[tuple[int, str, str | None]]:
        with self._session_factory() as db:
            query = select(Asset).where(or_(Asset.next_poll_at.is_(None), Asset.next_poll_at <= now))
            return [(a.id, a.source, a.source_ref) for a in db.scalars(query)]

    async def _poll_one(self, asset_id: int, source_name: str, ref: str | None, now: datetime) -> None:
        try:
            source = self._sources.get(source_name)
            quote = await asyncio.wait_for(source.fetch(ref), timeout=self._settings.http_timeout_seconds)
            await asyncio.to_thread(self._record_success, asset_id, quote.price, quote.as_of, now)
        except Exception as exc:
            logger.warning("polling asset %s failed: %s", asset_id, exc)
            await asyncio.to_thread(self._record_failure, asset_id, exc, now)

    def _record_success(self, asset_id: int, price: float, as_of: datetime, now: datetime) -> None:
        with self._session_factory() as db:
            asset = db.get(Asset, asset_id)
            if asset is None:
                return
            try:
                result = prices.record_price(db, asset, price, as_of)
            except ConflictError:
                # same rate again (weekend or second check of the day): nothing new, not an error
                result = None
            asset.failure_count = 0
            asset.next_poll_at = now + timedelta(seconds=asset.refresh_seconds or 60)
            db.commit()
            if result is not None:
                prices.publish(self._bus, result)

    def _record_failure(self, asset_id: int, exc: Exception, now: datetime) -> None:
        with self._session_factory() as db:
            asset = db.get(Asset, asset_id)
            if asset is None:
                return
            asset.failure_count += 1
            delay = min(timedelta(seconds=(asset.refresh_seconds or 60) * 2 ** asset.failure_count), MAX_BACKOFF)
            asset.next_poll_at = now + delay
            db.commit()
            diagnostics.log_error(
                db, endpoint=f"scheduler/assets/{asset_id}", status_code=502,
                message=f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__,
            )
