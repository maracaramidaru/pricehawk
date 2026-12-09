import csv
import io
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.errors import ConflictError, UnprocessableError
from app.events import AlertTriggered, EventBus, PriceRecorded
from app.models import AlertRule, Asset, PricePoint
from app.services.alerts import crossed
from app.timeutil import iso_z, utcnow

FUTURE_TOLERANCE = timedelta(minutes=5)


@dataclass
class RecordResult:
    point: PricePoint
    previous_price: float | None
    is_latest: bool
    triggered: list[AlertRule] = field(default_factory=list)
    events: list[object] = field(default_factory=list)

    @property
    def change(self) -> float | None:
        return None if self.previous_price is None else round(self.point.price - self.previous_price, 6)

    @property
    def change_percent(self) -> float | None:
        if self.previous_price in (None, 0):
            return None
        return round((self.point.price - self.previous_price) * 100 / self.previous_price, 4)


def record_price(db: Session, asset: Asset, price: float, recorded_at: datetime | None = None) -> RecordResult:
    now = utcnow()
    when = recorded_at or now
    if when > now + FUTURE_TOLERANCE:
        raise UnprocessableError("recorded_at is in the future")

    previous = db.scalar(
        select(PricePoint.price)
        .where(PricePoint.asset_id == asset.id, PricePoint.recorded_at < when)
        .order_by(PricePoint.recorded_at.desc()).limit(1)
    )
    is_latest = db.scalar(
        select(func.count()).select_from(PricePoint).where(PricePoint.asset_id == asset.id, PricePoint.recorded_at > when)
    ) == 0

    point = PricePoint(asset_id=asset.id, price=price, recorded_at=when)
    db.add(point)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise ConflictError("A rate for this pair already exists at that time") from None

    result = RecordResult(point=point, previous_price=previous, is_latest=is_latest)
    if not is_latest:
        return result

    result.events.append(PriceRecorded(
        asset_id=asset.id, asset_name=asset.name, price=price, previous_price=previous,
        recorded_at=when, quote_currency=asset.quote_currency, source=asset.source,
    ))
    rules = db.scalars(select(AlertRule).where(AlertRule.asset_id == asset.id, AlertRule.is_active.is_(True))).all()
    for rule in rules:
        if crossed(rule.direction, rule.threshold, previous, price):
            rule.last_triggered_at = now
            rule.trigger_count += 1
            result.triggered.append(rule)
            result.events.append(AlertTriggered(
                asset_id=asset.id, asset_name=asset.name, rule_id=rule.id, direction=rule.direction,
                threshold=rule.threshold, price=price, quote_currency=asset.quote_currency, triggered_at=now,
            ))
    db.flush()
    return result


def publish(bus: EventBus, result: RecordResult) -> None:
    for event in result.events:
        bus.publish(event)


def list_prices(
    db: Session, asset_id: int, *, start: datetime | None, end: datetime | None,
    limit: int, offset: int, newest_first: bool = True,
) -> tuple[list[PricePoint], int]:
    query = select(PricePoint).where(PricePoint.asset_id == asset_id)
    if start:
        query = query.where(PricePoint.recorded_at >= start)
    if end:
        query = query.where(PricePoint.recorded_at <= end)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    order = PricePoint.recorded_at.desc() if newest_first else PricePoint.recorded_at.asc()
    return list(db.scalars(query.order_by(order).limit(limit).offset(offset)).all()), total


def export_csv(db: Session, asset_id: int, start: datetime | None, end: datetime | None) -> str:
    points, _ = list_prices(db, asset_id, start=start, end=end, limit=1_000_000, offset=0, newest_first=False)
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["recorded_at", "price"])
    for point in points:
        writer.writerow([iso_z(point.recorded_at), point.price])
    return buffer.getvalue()


def import_rates(db: Session, asset: Asset, rates: list[tuple[date, float]]) -> tuple[int, int]:
    existing = set(db.scalars(select(PricePoint.recorded_at).where(PricePoint.asset_id == asset.id)).all())
    new = []
    for day, rate in rates:
        when = datetime(day.year, day.month, day.day)
        if when not in existing:
            existing.add(when)
            new.append(PricePoint(asset_id=asset.id, price=rate, recorded_at=when))
    db.add_all(new)
    db.flush()
    return len(new), len(rates) - len(new)
