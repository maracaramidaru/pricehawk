"""
Hand-written SQL (bound parameters only). The database does the work: window functions, CTEs, conditional
aggregation and a view, instead of pulling rows into Python and looping.
"""
from datetime import timedelta

from sqlalchemy import DateTime, bindparam, select, text
from sqlalchemy.orm import Session

from app.errors import NotFoundError, UnprocessableError
from app.models import Asset, PricePoint
from app.schemas import (
    AssetSummaryOut, ConvertOut, MovingAveragePoint, OverviewItem, PositionOut, PriceChangeOut,
)

OVERVIEW_SQL = text("""
WITH ranked AS (
    SELECT asset_id, price, recorded_at,
           ROW_NUMBER() OVER (PARTITION BY asset_id ORDER BY recorded_at DESC) AS rn
    FROM price_history
),
stats AS (
    SELECT asset_id, MIN(price) AS min_price, MAX(price) AS max_price, COUNT(*) AS points
    FROM price_history GROUP BY asset_id
),
rules AS (
    SELECT r.asset_id,
           COUNT(*) AS alerts_active,
           SUM(CASE WHEN cur.price IS NOT NULL AND (
                        (r.direction = 'below' AND cur.price <= r.threshold) OR
                        (r.direction = 'above' AND cur.price >= r.threshold)
                    ) THEN 1 ELSE 0 END) AS alerts_met
    FROM alert_rules r
    LEFT JOIN ranked cur ON cur.asset_id = r.asset_id AND cur.rn = 1
    WHERE r.is_active = 1
    GROUP BY r.asset_id
)
SELECT a.id, a.name, a.source, a.quote_currency, a.refresh_seconds,
       cur.price AS current_price, cur.recorded_at AS last_price_at, prev.price AS previous_price,
       s.min_price, s.max_price, COALESCE(s.points, 0) AS points,
       COALESCE(ru.alerts_active, 0) AS alerts_active, COALESCE(ru.alerts_met, 0) AS alerts_met
FROM assets a
LEFT JOIN ranked cur  ON cur.asset_id  = a.id AND cur.rn  = 1
LEFT JOIN ranked prev ON prev.asset_id = a.id AND prev.rn = 2
LEFT JOIN stats s     ON s.asset_id    = a.id
LEFT JOIN rules ru    ON ru.asset_id   = a.id
ORDER BY a.id DESC
LIMIT :limit
""")

CHANGES_SQL = text("""
WITH ordered AS (
    SELECT asset_id, price, recorded_at,
           LAG(price) OVER (PARTITION BY asset_id ORDER BY recorded_at) AS previous_price
    FROM price_history
    WHERE (:asset_id IS NULL OR asset_id = :asset_id)
)
SELECT o.asset_id, a.name AS asset_name, o.recorded_at, o.price, o.previous_price,
       ROUND(o.price - o.previous_price, 6) AS difference,
       CASE WHEN o.previous_price <> 0
            THEN ROUND((o.price - o.previous_price) * 100.0 / o.previous_price, 4) END AS change_percent
FROM ordered o
JOIN assets a ON a.id = o.asset_id
WHERE o.previous_price IS NOT NULL
ORDER BY o.recorded_at DESC
LIMIT :limit
""")

SUMMARY_SQL = text("SELECT * FROM v_asset_summary ORDER BY asset_id")


def overview(db: Session, limit: int = 200) -> list[OverviewItem]:
    items = []
    for row in db.execute(OVERVIEW_SQL, {"limit": limit}).mappings():
        current, previous = row["current_price"], row["previous_price"]
        change = change_percent = None
        if current is None:
            direction = "none"
        elif previous is None:
            direction = "new"
        else:
            change = round(current - previous, 6)
            change_percent = round(change * 100 / previous, 4) if previous else None
            direction = "up" if change > 0 else "down" if change < 0 else "same"
        points = int(row["points"])
        items.append(OverviewItem(
            id=row["id"], name=row["name"], source=row["source"],
            quote_currency=row["quote_currency"], refresh_seconds=row["refresh_seconds"],
            current_price=current, previous_price=previous, change=change, change_percent=change_percent,
            direction=direction, min_price=row["min_price"], max_price=row["max_price"], points=points,
            last_price_at=row["last_price_at"],
            is_lowest=current is not None and points >= 2 and current <= row["min_price"],
            alerts_active=row["alerts_active"], alerts_met=row["alerts_met"],
        ))
    return items


def changes(db: Session, asset_id: int | None, limit: int) -> list[PriceChangeOut]:
    rows = db.execute(CHANGES_SQL, {"asset_id": asset_id, "limit": limit}).mappings()
    return [PriceChangeOut(**row) for row in rows]


def moving_average(db: Session, asset_id: int, window: int, limit: int) -> list[MovingAveragePoint]:
    preceding = int(window) - 1
    query = text(f"""
        SELECT recorded_at, price, sma FROM (
            SELECT recorded_at, price,
                   CASE WHEN COUNT(*) OVER w >= :window THEN ROUND(AVG(price) OVER w, 6) END AS sma
            FROM price_history
            WHERE asset_id = :asset_id
            WINDOW w AS (ORDER BY recorded_at ROWS BETWEEN {preceding} PRECEDING AND CURRENT ROW)
        )
        ORDER BY recorded_at DESC
        LIMIT :limit
    """)
    rows = db.execute(query, {"asset_id": asset_id, "window": window, "limit": limit}).mappings().all()
    return [MovingAveragePoint(**row) for row in reversed(rows)]


def summaries(db: Session) -> list[AssetSummaryOut]:
    return [AssetSummaryOut(**row) for row in db.execute(SUMMARY_SQL).mappings()]


POSITION_SQL = text("""
    SELECT COUNT(*)                                          AS days_available,
           MIN(price)                                        AS lowest,
           MAX(price)                                        AS highest,
           SUM(CASE WHEN price < :today THEN 1 ELSE 0 END)   AS lower_days
    FROM price_history
    WHERE asset_id = :asset_id AND recorded_at >= :since
""")


def _latest(db: Session, asset_id: int) -> PricePoint | None:
    return db.scalar(select(PricePoint).where(PricePoint.asset_id == asset_id).order_by(PricePoint.recorded_at.desc()).limit(1))


def position(db: Session, asset: Asset, days: int) -> PositionOut:
    """Where today's rate sits among the last `days` days: the database counts the days with a lower rate."""
    latest = _latest(db, asset.id)
    if latest is None:
        return PositionOut(asset_id=asset.id, rate=None, as_of=None, window_days=days, days_available=0, lowest=None, highest=None, share_lower=None)
    row = db.execute(POSITION_SQL.bindparams(bindparam("since", type_=DateTime)), {"asset_id": asset.id, "since": latest.recorded_at - timedelta(days=days), "today": latest.price}).mappings().one()
    available = int(row["days_available"])
    others = available - 1                                       # today does not count against itself
    share = round(int(row["lower_days"]) / others, 4) if others > 0 else None
    return PositionOut(
        asset_id=asset.id, rate=latest.price, as_of=latest.recorded_at, window_days=days, days_available=available,
        lowest=row["lowest"], highest=row["highest"], share_lower=share,
    )


def _rate_for(db: Session, base: str, quote: str) -> tuple[Asset, bool]:
    """The tracked pair that answers base->quote: either BASE/QUOTE itself, or QUOTE/BASE used the other way round."""
    for ref, inverted in ((f"{base}/{quote}", False), (f"{quote}/{base}", True)):
        asset = db.scalar(select(Asset).where(Asset.source == "frankfurter", Asset.source_ref == ref))
        if asset is not None and _latest(db, asset.id) is not None:
            return asset, inverted
    raise NotFoundError(f"No tracked rate for {base}/{quote} (or {quote}/{base}) yet")


def convert(db: Session, base: str, quote: str, amount: float, compare_days: int) -> ConvertOut:
    if base == quote:
        raise UnprocessableError("Choose two different currencies")
    asset, inverted = _rate_for(db, base, quote)
    latest = _latest(db, asset.id)

    def oriented(price: float) -> float:
        return 1 / price if inverted else price

    rate = oriented(latest.price)
    # the last rate published on or before the day we compare with (rates are not published at weekends)
    earlier = db.scalar(
        select(PricePoint).where(PricePoint.asset_id == asset.id, PricePoint.recorded_at <= latest.recorded_at - timedelta(days=compare_days))
        .order_by(PricePoint.recorded_at.desc()).limit(1)
    )
    earlier_rate = oriented(earlier.price) if earlier else None
    return ConvertOut(
        base=base, quote=quote, amount=amount, rate=rate, as_of=latest.recorded_at, result=amount * rate,
        compare_days=compare_days, earlier_rate=earlier_rate, earlier_as_of=earlier.recorded_at if earlier else None,
        earlier_result=amount * earlier_rate if earlier_rate else None,
        difference=amount * (rate - earlier_rate) if earlier_rate else None,
    )
