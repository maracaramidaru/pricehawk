from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import select

from app.errors import ConflictError, UnprocessableError
from app.events import AlertTriggered, PriceRecorded
from app.models import AlertRule, PricePoint
from app.services import prices
from app.services.alerts import crossed
from app.timeutil import utcnow
from tests.conftest import make_asset


@pytest.mark.parametrize("direction,threshold,previous,current,expected", [
    ("below", 100, 120, 99, True),
    ("below", 100, 90, 80, False),
    ("below", 100, None, 80, True),
    ("above", 100, 80, 101, True),
    ("above", 100, 80, 90, False),
])
def test_crossed(direction, threshold, previous, current, expected):
    assert crossed(direction, threshold, previous, current) is expected


def test_record_price_computes_change_and_emits_events(db):
    asset = make_asset(db, series=[100.0])
    result = prices.record_price(db, asset, 110.0, utcnow())
    assert (result.previous_price, result.change, result.change_percent, result.is_latest) == (100.0, 10.0, 10.0, True)
    assert [type(e) for e in result.events] == [PriceRecorded]


def test_backfilling_old_data_does_not_fire_events_or_alerts(db):
    asset = make_asset(db, series=[100.0, 200.0])
    db.add(AlertRule(asset_id=asset.id, direction="below", threshold=150))
    db.commit()
    result = prices.record_price(db, asset, 50.0, datetime(2019, 12, 31))
    assert result.is_latest is False and result.events == [] and result.triggered == []


def test_duplicate_timestamp_is_a_conflict(db):
    asset = make_asset(db, series=[100.0])
    with pytest.raises(ConflictError):
        prices.record_price(db, asset, 5.0, datetime(2020, 1, 1, 10))


def test_future_timestamp_is_rejected(db):
    asset = make_asset(db)
    with pytest.raises(UnprocessableError):
        prices.record_price(db, asset, 5.0, utcnow() + timedelta(hours=1))


def test_alert_fires_once_per_crossing_and_rearms(db):
    asset = make_asset(db, series=[120.0])
    rule = AlertRule(asset_id=asset.id, direction="below", threshold=100)
    db.add(rule)
    db.commit()
    base = utcnow() - timedelta(minutes=10)

    def push(minutes, price):
        result = prices.record_price(db, asset, price, base + timedelta(minutes=minutes))
        db.commit()
        return [e for e in result.events if isinstance(e, AlertTriggered)]

    assert push(1, 110) == []
    assert len(push(2, 95)) == 1
    assert push(3, 90) == []
    assert push(4, 105) == []
    fired = push(5, 99)
    assert len(fired) == 1 and fired[0].threshold == 100 and fired[0].price == 99
    db.refresh(rule)
    assert rule.trigger_count == 2 and rule.last_triggered_at is not None


def test_import_rates_skips_days_that_are_already_stored(db):
    asset = make_asset(db, series=[100.0], hour=0)
    stored_day = db.scalar(select(PricePoint.recorded_at).where(PricePoint.asset_id == asset.id)).date()
    imported, skipped = prices.import_rates(db, asset, [
        (date(2020, 2, 1), 10.5), (date(2020, 2, 2), 11.0), (stored_day, 99.0), (date(2020, 2, 2), 12.0),
    ])
    db.commit()
    assert (imported, skipped) == (2, 2)
    _, total = prices.list_prices(db, asset.id, start=None, end=None, limit=10, offset=0)
    assert total == 3
