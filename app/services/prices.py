"""Recording prices. Functions here change the database inside the caller's transaction and RETURN the events
to publish; the caller commits first and publishes after (so listeners never hear about rolled-back data)."""
import csv
import io
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.errors import ConflictError, UnprocessableError
from app.events import AlertTriggered, EventBus, PriceRecorded
from app.models import AlertRule, Asset, PricePoint
from app.schemas import ImportErrorOut, ImportResultOut
from app.services.alerts import crossed
from app.timeutil import iso_z, to_utc_naive, utcnow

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
        raise ConflictError("A price for this asset already exists at that exact time") from None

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


def _parse_when(raw: str) -> datetime:
    raw = raw.strip()
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    return to_utc_naive(datetime.fromisoformat(raw))


def import_csv(db: Session, asset: Asset, content: str, max_rows: int) -> ImportResultOut:
    """Bulk-load history from CSV (header `recorded_at,price`). Valid rows are inserted together; bad rows are reported."""
    reader = csv.DictReader(io.StringIO(content))
    fields = {(name or "").strip().lower(): name for name in (reader.fieldnames or [])}
    time_col = fields.get("recorded_at") or fields.get("date")
    price_col = fields.get("price")
    if not time_col or not price_col:
        raise UnprocessableError("CSV must have a header with the columns: recorded_at,price")

    existing = set(db.scalars(select(PricePoint.recorded_at).where(PricePoint.asset_id == asset.id)).all())
    errors: list[ImportErrorOut] = []
    to_add: list[PricePoint] = []
    skipped = 0
    now = utcnow()
    rows = 0
    for row in reader:
        rows += 1
        if rows > max_rows:
            raise UnprocessableError(f"CSV has more than {max_rows} rows")
        line = reader.line_num
        try:
            when = _parse_when(row[time_col] or "")
            price = float((row[price_col] or "").strip())
        except (ValueError, TypeError):
            errors.append(ImportErrorOut(line=line, error="invalid date or price"))
            continue
        if not 0 < price < 1_000_000_000:
            errors.append(ImportErrorOut(line=line, error="price must be > 0"))
        elif when > now + FUTURE_TOLERANCE:
            errors.append(ImportErrorOut(line=line, error="date is in the future"))
        elif when in existing:
            skipped += 1
        else:
            existing.add(when)
            to_add.append(PricePoint(asset_id=asset.id, price=price, recorded_at=when))
    db.add_all(to_add)
    db.flush()
    return ImportResultOut(imported=len(to_add), skipped_duplicates=skipped, errors=errors[:50])
