from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import DB
from app.schemas import (
    AssetSummaryOut,
    ConvertOut,
    MovingAveragePoint,
    OverviewItem,
    PositionOut,
    PriceChangeOut,
)
from app.services import analytics, assets

router = APIRouter(prefix="/api/v1", tags=["Analytics (SQL)"])


@router.get("/analytics/overview", response_model=list[OverviewItem], summary="Every tracked pair with its latest rate and change")
def overview(db: DB, limit: Annotated[int, Query(ge=1, le=500)] = 200):
    return analytics.overview(db, limit)


@router.get("/analytics/changes", response_model=list[PriceChangeOut], summary="Change between consecutive rates")
def changes(db: DB, asset_id: int | None = None, limit: Annotated[int, Query(ge=1, le=1000)] = 100):
    return analytics.changes(db, asset_id, limit)


@router.get("/analytics/summary", response_model=list[AssetSummaryOut], summary="Min, max and average rate per pair")
def summary(db: DB):
    return analytics.summaries(db)


@router.get("/assets/{asset_id}/moving-average", response_model=list[MovingAveragePoint], summary="Moving average of the rate")
def moving_average(
    asset_id: int, db: DB, window: Annotated[int, Query(ge=2, le=200)] = 7,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
):
    assets.get_asset(db, asset_id)
    return analytics.moving_average(db, asset_id, window, limit)


@router.get("/assets/{asset_id}/position", response_model=PositionOut, summary="Where today's rate sits among the last N days")
def position(asset_id: int, db: DB, days: Annotated[int, Query(ge=7, le=365)] = 90):
    return analytics.position(db, assets.get_asset(db, asset_id), days)


@router.get("/convert", response_model=ConvertOut, summary="Convert an amount with the latest stored rate, and compare with N days ago")
def convert(
    db: DB,
    base: Annotated[str, Query(alias="from", pattern="^[A-Z]{3}$", examples=["EUR"])],
    to: Annotated[str, Query(pattern="^[A-Z]{3}$", examples=["RON"])],
    amount: Annotated[float, Query(gt=0, le=1_000_000_000)] = 1.0,
    compare_days: Annotated[int, Query(ge=1, le=365)] = 30,
):
    return analytics.convert(db, base, to, amount, compare_days)
