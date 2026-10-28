from datetime import datetime, timedelta

import pytest

from app.errors import ConflictError, UnprocessableError
from app.events import AlertTriggered, PriceRecorded
from app.models import AlertRule
from app.services import prices
from app.services.alerts import crossed
from app.timeutil import utcnow
from tests.conftest import make_asset


@pytest.mark.parametrize("direction,threshold,previous,current,expected", [
    ("below", 100, 120, 99, True),
    ("below", 100, 120, 100, True),
    ("below", 100, 90, 80, False),
    ("below", 100, 120, 110, False),
    ("below", 100, None, 80, True),
    ("above", 100, 80, 101, True),
    ("above", 100, 120, 130, False),
    ("above", 100, 80, 90, False),
    ("above", 100, None, 80, False),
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


def test_import_csv_reports_good_bad_and_duplicate_rows(db):
    asset = make_asset(db, series=[100.0])
    csv_text = (
        "recorded_at,price\n"
        "2020-02-01T09:00:00Z,10.5\n"
        "2020-02-02,11\n"
        "2020-01-01T10:00:00,99\n"
        "not-a-date,5\n"
        "2020-02-03,-4\n"
        "2020-02-04,abc\n"
    )
    result = prices.import_csv(db, asset, csv_text, max_rows=100)
    db.commit()
    assert (result.imported, result.skipped_duplicates) == (2, 1)
    assert [e.line for e in result.errors] == [5, 6, 7]
    points, total = prices.list_prices(db, asset.id, start=None, end=None, limit=10, offset=0)
    assert total == 3


def test_import_csv_validates_header_and_size(db):
    asset = make_asset(db)
    with pytest.raises(UnprocessableError):
        prices.import_csv(db, asset, "foo,bar\n1,2\n", max_rows=10)
    with pytest.raises(UnprocessableError):
        prices.import_csv(db, asset, "recorded_at,price\n" + "2020-01-01,1\n" * 11, max_rows=10)


def test_export_csv_roundtrip(db, asset):
    text = prices.export_csv(db, asset.id, None, None)
    assert text.splitlines()[0] == "recorded_at,price"
    assert text.splitlines()[1] == "2020-01-01T10:00:00Z,189.99"
    assert len(text.splitlines()) == 5
