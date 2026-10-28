from typing import Annotated, Literal

from fastapi import APIRouter, Query

from app.api.deps import DB
from app.schemas import (
    AssetSummaryOut, MovingAveragePoint, OhlcOut, OverviewItem, PriceChangeOut, UtcDatetime, VolatilityOut,
)
from app.services import analytics, assets

router = APIRouter(prefix="/api/v1", tags=["Analytics (SQL)"])


@router.get("/analytics/overview", response_model=list[OverviewItem], summary="Every asset with its latest move (ROW_NUMBER)")
def overview(db: DB, limit: Annotated[int, Query(ge=1, le=500)] = 200):
    return analytics.overview(db, limit)


@router.get("/analytics/changes", response_model=list[PriceChangeOut], summary="Change between consecutive prices (LAG)")
def changes(db: DB, asset_id: int | None = None, limit: Annotated[int, Query(ge=1, le=1000)] = 100):
    return analytics.changes(db, asset_id, limit)


@router.get("/analytics/volatility", response_model=list[VolatilityOut], summary="Ups / downs / flats per asset (conditional aggregation)")
def volatility(db: DB, asset_id: int | None = None):
    return analytics.volatility(db, asset_id)


@router.get("/analytics/summary", response_model=list[AssetSummaryOut], summary="min / max / avg per asset (reads a SQL VIEW)")
def summary(db: DB):
    return analytics.summaries(db)


@router.get("/assets/{asset_id}/ohlc", response_model=list[OhlcOut], summary="Open/High/Low/Close candles")
def ohlc(
    asset_id: int, db: DB, bucket: Literal["day", "hour"] = "day",
    start: Annotated[UtcDatetime | None, Query(alias="from")] = None,
    end: Annotated[UtcDatetime | None, Query(alias="to")] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
):
    assets.get_asset(db, asset_id)
    return analytics.ohlc(db, asset_id, bucket, start, end, limit)


@router.get("/assets/{asset_id}/moving-average", response_model=list[MovingAveragePoint], summary="Simple moving average (window function)")
def moving_average(
    asset_id: int, db: DB, window: Annotated[int, Query(ge=2, le=200)] = 7,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
):
    assets.get_asset(db, asset_id)
    return analytics.moving_average(db, asset_id, window, limit)
