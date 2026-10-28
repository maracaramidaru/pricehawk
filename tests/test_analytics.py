"""Every expected number below was computed by hand, not by the code under test."""
from datetime import datetime

from app.models import AlertRule
from app.services import analytics
from tests.conftest import make_asset


def test_changes_uses_lag_between_consecutive_prices(db, asset):
    rows = analytics.changes(db, asset.id, limit=10)
    assert [(r.price, r.previous_price, r.difference, r.change_percent) for r in rows] == [
        (139.99, 249.99, -110.0, -44.0018),
        (249.99, 159.99, 90.0, 56.2535),
        (159.99, 189.99, -30.0, -15.7903),
    ]


def test_changes_do_not_mix_assets(db, asset):
    other = make_asset(db, name="other", series=[10.0, 20.0])
    rows = analytics.changes(db, other.id, limit=10)
    assert len(rows) == 1 and rows[0].asset_id == other.id and rows[0].difference == 10.0


def test_volatility_counts_with_conditional_aggregation(db, asset):
    (row,) = analytics.volatility(db, asset.id)
    assert (row.moves, row.ups, row.downs, row.flat) == (3, 1, 2, 0)
    assert (row.avg_abs_change_percent, row.biggest_rise_percent, row.biggest_drop_percent) == (38.6819, 56.2535, -44.0018)


def test_volatility_counts_flat_moves(db):
    a = make_asset(db, series=[5.0, 5.0, 6.0])
    (row,) = analytics.volatility(db, a.id)
    assert (row.moves, row.ups, row.downs, row.flat) == (2, 1, 0, 1)


def test_ohlc_daily_candles(db):
    asset = make_asset(db)
    from app.models import PricePoint
    for when, price in [
        (datetime(2020, 1, 1, 10), 100), (datetime(2020, 1, 1, 14), 120), (datetime(2020, 1, 1, 18), 90),
        (datetime(2020, 1, 2, 9), 95), (datetime(2020, 1, 2, 20), 110),
    ]:
        db.add(PricePoint(asset_id=asset.id, price=price, recorded_at=when))
    db.commit()
    day2, day1 = analytics.ohlc(db, asset.id, "day", None, None, limit=10)
    assert (day1.bucket, day1.open, day1.high, day1.low, day1.close, day1.points) == (datetime(2020, 1, 1), 100, 120, 90, 90, 3)
    assert (day2.bucket, day2.open, day2.high, day2.low, day2.close, day2.points) == (datetime(2020, 1, 2), 95, 110, 95, 110, 2)
    hourly = analytics.ohlc(db, asset.id, "hour", datetime(2020, 1, 1), datetime(2020, 1, 1, 23), limit=10)
    assert len(hourly) == 3


def test_moving_average_window(db, asset):
    points = analytics.moving_average(db, asset.id, window=3, limit=10)
    assert [p.sma for p in points] == [None, None, 199.99, 183.323333]
    assert [p.price for p in points] == [189.99, 159.99, 249.99, 139.99]


def test_summary_view(db, asset):
    (row,) = analytics.summaries(db)
    assert (row.min_price, row.max_price, row.avg_price, row.points) == (139.99, 249.99, 184.99, 4)


def test_overview_current_previous_direction_and_alerts(db, asset):
    db.add_all([
        AlertRule(asset_id=asset.id, direction="below", threshold=150),
        AlertRule(asset_id=asset.id, direction="above", threshold=200),
    ])
    empty = make_asset(db, name="no prices yet")
    single = make_asset(db, name="single", series=[7.0])
    db.commit()
    items = {i.name: i for i in analytics.overview(db)}
    a = items[asset.name]
    assert (a.current_price, a.previous_price, a.change, a.change_percent, a.direction) == (139.99, 249.99, -110.0, -44.0018, "down")
    assert (a.min_price, a.max_price, a.points, a.is_lowest) == (139.99, 249.99, 4, True)
    assert (a.alerts_active, a.alerts_met) == (2, 1)
    assert items["no prices yet"].direction == "none" and items["no prices yet"].current_price is None
    assert items["single"].direction == "new" and items["single"].is_lowest is False


def test_queries_over_all_assets_never_compare_prices_of_different_assets(db, asset):
    """Without PARTITION BY asset_id, LAG would pair a price with another asset's price. Needs the unfiltered call."""
    other = make_asset(db, name="other", series=[10.0, 20.0])
    by_asset = {}
    for row in analytics.changes(db, None, limit=50):
        by_asset.setdefault(row.asset_id, []).append(row.difference)
    assert sorted(by_asset[asset.id]) == [-110.0, -30.0, 90.0]
    assert by_asset[other.id] == [10.0]
    moves = {v.asset_id: (v.moves, v.ups, v.downs) for v in analytics.volatility(db, None)}
    assert moves == {asset.id: (3, 1, 2), other.id: (1, 1, 0)}
