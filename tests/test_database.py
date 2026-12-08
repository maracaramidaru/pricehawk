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


def test_latest_price_lookup_uses_an_index_not_a_table_scan(db, asset):
    plan = " ".join(
        row[3] for row in db.execute(text(
            "EXPLAIN QUERY PLAN SELECT price FROM price_history WHERE asset_id = :a ORDER BY recorded_at DESC LIMIT 1"
        ), {"a": asset.id})
    )
    assert "USING" in plan and "INDEX" in plan.upper()
    assert "SCAN price_history" not in plan


