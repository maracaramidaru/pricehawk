"""Every expected number below was computed by hand, not by the code under test."""
from datetime import datetime

import pytest

from app.errors import NotFoundError, UnprocessableError
from app.models import AlertRule, PricePoint
from app.services import analytics
from tests.conftest import make_asset


def test_changes_uses_lag_between_consecutive_prices(db, asset):
    rows = analytics.changes(db, asset.id, limit=10)
    assert [(r.price, r.previous_price, r.difference, r.change_percent) for r in rows] == [
        (139.99, 249.99, -110.0, -44.0018),
        (249.99, 159.99, 90.0, 56.2535),
        (159.99, 189.99, -30.0, -15.7903),
    ]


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


def _rates(db, ref, values, start=datetime(2026, 9, 1)):
    from datetime import timedelta
    asset = make_asset(db, name=ref, source_ref=ref)
    for day, value in enumerate(values):
        db.add(PricePoint(asset_id=asset.id, price=value, recorded_at=start + timedelta(days=day)))
    db.commit()
    return asset


def test_position_counts_the_days_with_a_lower_rate(db):
    asset = _rates(db, "EUR/RON", [5.0, 5.2, 5.1, 4.9, 5.15])         # today 5.15: lower on 3 of the other 4 days
    result = analytics.position(db, asset, days=90)
    assert (result.rate, result.lowest, result.highest, result.days_available, result.share_lower) == (5.15, 4.9, 5.2, 5, 0.75)
    narrow = analytics.position(db, asset, days=2)                     # only the last 3 days count: 5.1, 4.9, 5.15
    assert (narrow.days_available, narrow.share_lower) == (3, 1.0)


def test_position_without_enough_history(db):
    assert analytics.position(db, make_asset(db, name="empty"), 90).rate is None
    one = _rates(db, "USD/RON", [4.6])
    assert analytics.position(db, one, 90).share_lower is None


def test_convert_uses_the_latest_rate_and_compares_with_n_days_ago(db):
    _rates(db, "EUR/RON", [5.00] * 10 + [5.10] * 10 + [5.20] * 11)    # 31 days; day 30 (30 days before the last) is 5.00
    result = analytics.convert(db, "EUR", "RON", 500, compare_days=30)
    assert (result.rate, result.result, result.earlier_rate, result.earlier_result) == (5.20, 2600.0, 5.0, 2500.0)
    assert round(result.difference, 6) == 100.0


def test_convert_the_other_way_round_uses_the_inverse_rate(db):
    _rates(db, "EUR/RON", [5.0, 5.0, 4.0])
    result = analytics.convert(db, "RON", "EUR", 100, compare_days=2)
    assert (round(result.rate, 6), round(result.result, 6), round(result.earlier_rate, 6)) == (0.25, 25.0, 0.2)


def test_convert_refuses_what_it_cannot_answer(db):
    _rates(db, "EUR/RON", [5.0, 5.1])
    with pytest.raises(NotFoundError):
        analytics.convert(db, "USD", "RON", 10, 30)
    with pytest.raises(UnprocessableError):
        analytics.convert(db, "EUR", "EUR", 10, 30)
    assert analytics.convert(db, "EUR", "RON", 10, compare_days=365).earlier_rate is None    # not enough history to compare
