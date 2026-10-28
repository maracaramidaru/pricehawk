"""
Hand-written SQL (bound parameters only). The database does the work: window functions, CTEs, conditional
aggregation and a view, instead of pulling rows into Python and looping.
"""
from datetime import datetime
from typing import Literal

from sqlalchemy import DateTime, bindparam, text
from sqlalchemy.orm import Session

from app.schemas import (
    AssetSummaryOut, MovingAveragePoint, OhlcOut, OverviewItem, PriceChangeOut, VolatilityOut,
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
SELECT a.id, a.name, a.url, a.source, a.quote_currency, a.refresh_seconds,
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

VOLATILITY_SQL = text("""
WITH moves AS (
    SELECT asset_id, price,
           LAG(price) OVER (PARTITION BY asset_id ORDER BY recorded_at) AS previous_price
    FROM price_history
    WHERE (:asset_id IS NULL OR asset_id = :asset_id)
),
deltas AS (
    SELECT asset_id, price - previous_price AS diff,
           (price - previous_price) * 100.0 / previous_price AS pct
    FROM moves
    WHERE previous_price IS NOT NULL AND previous_price <> 0
)
SELECT a.id AS asset_id, a.name AS asset_name,
       COUNT(*) AS moves,
       SUM(CASE WHEN d.diff > 0 THEN 1 ELSE 0 END) AS ups,
       SUM(CASE WHEN d.diff < 0 THEN 1 ELSE 0 END) AS downs,
       SUM(CASE WHEN d.diff = 0 THEN 1 ELSE 0 END) AS flat,
       ROUND(AVG(ABS(d.pct)), 4) AS avg_abs_change_percent,
       ROUND(MAX(d.pct), 4) AS biggest_rise_percent,
       ROUND(MIN(d.pct), 4) AS biggest_drop_percent
FROM deltas d
JOIN assets a ON a.id = d.asset_id
GROUP BY a.id, a.name
ORDER BY a.id
""")

_OHLC_TEMPLATE = """
WITH b AS (
    SELECT strftime('{fmt}', recorded_at) AS bucket, price,
           ROW_NUMBER() OVER (PARTITION BY strftime('{fmt}', recorded_at) ORDER BY recorded_at ASC)  AS rn_first,
           ROW_NUMBER() OVER (PARTITION BY strftime('{fmt}', recorded_at) ORDER BY recorded_at DESC) AS rn_last
    FROM price_history
    WHERE asset_id = :asset_id
      AND (:start IS NULL OR recorded_at >= :start)
      AND (:end   IS NULL OR recorded_at <= :end)
)
SELECT bucket,
       MAX(CASE WHEN rn_first = 1 THEN price END) AS open,
       MAX(price) AS high,
       MIN(price) AS low,
       MAX(CASE WHEN rn_last = 1 THEN price END) AS close,
       COUNT(*) AS points
FROM b
GROUP BY bucket
ORDER BY bucket DESC
LIMIT :limit
"""
_OHLC_FORMATS = {"day": "%Y-%m-%d 00:00:00", "hour": "%Y-%m-%d %H:00:00"}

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
            id=row["id"], name=row["name"], url=row["url"], source=row["source"],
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


def volatility(db: Session, asset_id: int | None) -> list[VolatilityOut]:
    return [VolatilityOut(**row) for row in db.execute(VOLATILITY_SQL, {"asset_id": asset_id}).mappings()]


def ohlc(
    db: Session, asset_id: int, bucket: Literal["day", "hour"],
    start: datetime | None, end: datetime | None, limit: int,
) -> list[OhlcOut]:
    query = text(_OHLC_TEMPLATE.format(fmt=_OHLC_FORMATS[bucket])).bindparams(
        bindparam("start", type_=DateTime), bindparam("end", type_=DateTime),
    )
    rows = db.execute(query, {"asset_id": asset_id, "start": start, "end": end, "limit": limit}).mappings()
    return [OhlcOut(**row) for row in rows]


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
