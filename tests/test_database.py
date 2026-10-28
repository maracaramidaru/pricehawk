"""The database enforces integrity by itself - Python validation is a convenience, not the only defence."""
from datetime import datetime

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.models import AlertRule, Asset, PricePoint
from tests.conftest import make_asset


def test_foreign_keys_are_enforced(db):
    db.add(PricePoint(asset_id=999, price=1.0, recorded_at=datetime(2020, 1, 1)))
    with pytest.raises(IntegrityError):
        db.commit()


def test_price_must_be_positive(db, asset):
    db.add(PricePoint(asset_id=asset.id, price=0, recorded_at=datetime(2021, 1, 1)))
    with pytest.raises(IntegrityError):
        db.commit()


def test_one_price_per_asset_per_instant(db, asset):
    db.add(PricePoint(asset_id=asset.id, price=5, recorded_at=datetime(2020, 1, 1, 10)))
    with pytest.raises(IntegrityError):
        db.commit()


def test_unknown_source_is_rejected(db):
    db.add(Asset(name="x", source="scraper"))
    with pytest.raises(IntegrityError):
        db.commit()


def test_same_source_ref_cannot_repeat_but_manual_assets_can(db):
    make_asset(db, name="A", source="simulator", source_ref="100@0.01")
    make_asset(db, name="m1")
    make_asset(db, name="m2")
    db.add(Asset(name="B", source="simulator", source_ref="100@0.01"))
    with pytest.raises(IntegrityError):
        db.commit()


def test_deleting_an_asset_cascades_to_prices_and_rules(db, asset):
    db.add(AlertRule(asset_id=asset.id, direction="below", threshold=100))
    db.commit()
    db.delete(db.get(Asset, asset.id))
    db.commit()
    assert db.scalar(text("SELECT COUNT(*) FROM price_history")) == 0
    assert db.scalar(text("SELECT COUNT(*) FROM alert_rules")) == 0


def test_latest_price_lookup_uses_an_index_not_a_table_scan(db, asset):
    plan = " ".join(
        row[3] for row in db.execute(text(
            "EXPLAIN QUERY PLAN SELECT price FROM price_history WHERE asset_id = :a ORDER BY recorded_at DESC LIMIT 1"
        ), {"a": asset.id})
    )
    assert "USING" in plan and "INDEX" in plan.upper()
    assert "SCAN price_history" not in plan


def test_summary_view_exists(db, asset):
    row = db.execute(text("SELECT * FROM v_asset_summary WHERE asset_id = :a"), {"a": asset.id}).mappings().one()
    assert (row["min_price"], row["max_price"], row["avg_price"], row["points"]) == (139.99, 249.99, 184.99, 4)
