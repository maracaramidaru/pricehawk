import json
from datetime import datetime
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Header, Query, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError

from app.api.deps import ApiKeyAuth, AppSettings, Bus, DB
from app.errors import UnprocessableError
from app.schemas import (
    AssetCreate, AssetOut, AssetPage, AssetUpdate, ImportResultOut, PriceCreate, PricePage,
    PricePointOut, PriceRecordedOut, TriggeredAlertOut, UtcDatetime,
)
from app.services import assets, idempotency, prices

router = APIRouter(prefix="/api/v1/assets", tags=["Assets & prices"])
MAX_IMPORT_BYTES = 5 * 1024 * 1024


def _link_header(request: Request, total: int, limit: int, offset: int) -> str | None:
    """RFC 8288 pagination links, so clients can follow `next` without building URLs."""
    def url(new_offset: int) -> str:
        params = {**dict(request.query_params), "limit": limit, "offset": new_offset}
        return f"{request.url.path}?{urlencode(params)}"

    links = []
    if offset + limit < total:
        links.append(f'<{url(offset + limit)}>; rel="next"')
    if offset > 0:
        links.append(f'<{url(max(0, offset - limit))}>; rel="prev"')
    return ", ".join(links) or None


def _recorded_out(result: prices.RecordResult) -> PriceRecordedOut:
    return PriceRecordedOut(
        price_point=PricePointOut.model_validate(result.point), previous_price=result.previous_price,
        change=result.change, change_percent=result.change_percent, is_latest=result.is_latest,
        alerts_triggered=[TriggeredAlertOut(rule_id=r.id, direction=r.direction, threshold=r.threshold) for r in result.triggered],
    )


@router.post("", status_code=201, response_model=AssetOut, summary="Start tracking something")
def create_asset(data: AssetCreate, response: Response, db: DB, bus: Bus, _key: ApiKeyAuth):
    asset = assets.create_asset(db, data)
    result = prices.record_price(db, asset, data.initial_price) if data.initial_price else None
    db.commit()
    if result:
        prices.publish(bus, result)
    response.headers["Location"] = f"/api/v1/assets/{asset.id}"
    return asset


@router.get("", response_model=AssetPage, summary="List tracked assets (paginated)")
def list_assets(
    request: Request, response: Response, db: DB,
    limit: Annotated[int, Query(ge=1, le=200)] = 50, offset: Annotated[int, Query(ge=0)] = 0,
    source: str | None = None, q: Annotated[str | None, Query(max_length=60)] = None,
):
    items, total = assets.list_assets(db, source=source, q=q, limit=limit, offset=offset)
    response.headers["X-Total-Count"] = str(total)
    if link := _link_header(request, total, limit, offset):
        response.headers["Link"] = link
    return AssetPage(items=items, total=total, limit=limit, offset=offset)


@router.get("/{asset_id}", response_model=AssetOut)
def get_asset(asset_id: int, db: DB):
    return assets.get_asset(db, asset_id)


@router.patch("/{asset_id}", response_model=AssetOut)
def update_asset(asset_id: int, data: AssetUpdate, db: DB, _key: ApiKeyAuth):
    asset = assets.update_asset(db, assets.get_asset(db, asset_id), data)
    db.commit()
    return asset


@router.delete("/{asset_id}", status_code=204, summary="Delete an asset with its whole history")
def delete_asset(asset_id: int, db: DB, _key: ApiKeyAuth):
    assets.delete_asset(db, assets.get_asset(db, asset_id))
    db.commit()
    return Response(status_code=204)


@router.post(
    "/{asset_id}/prices", status_code=201, response_model=PriceRecordedOut,
    summary="Record a price (supports the Idempotency-Key header)",
)
def add_price(
    asset_id: int, data: PriceCreate, request: Request, db: DB, bus: Bus, key: ApiKeyAuth,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
):
    asset = assets.get_asset(db, asset_id)
    scope = fp = None
    if idempotency_key:
        if not 1 <= len(idempotency_key) <= 128:
            raise UnprocessableError("Idempotency-Key must be 1-128 characters")
        scope, fp = f"{key.id}:{request.url.path}", idempotency.fingerprint(data.model_dump_json().encode())
        if replay := _replay(db, idempotency_key, scope, fp):
            return replay

    result = prices.record_price(db, asset, data.price, data.recorded_at)
    body = _recorded_out(result).model_dump_json()
    if idempotency_key:
        idempotency.store(db, idempotency_key, scope, fp, 201, body)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if idempotency_key and (replay := _replay(db, idempotency_key, scope, fp)):
            return replay
        raise
    prices.publish(bus, result)
    return Response(content=body, status_code=201, media_type="application/json")


def _replay(db, key: str, scope: str, fp: str) -> Response | None:
    record = idempotency.find(db, key, scope)
    if record is None:
        return None
    if record.request_hash != fp:
        raise UnprocessableError("This Idempotency-Key was already used with a different request body")
    return Response(content=record.response_body, status_code=record.status_code,
                    media_type="application/json", headers={"Idempotent-Replay": "true"})


@router.get("/{asset_id}/prices", response_model=PricePage, summary="Price history (JSON, or CSV with Accept: text/csv)")
def list_prices(
    asset_id: int, request: Request, response: Response, db: DB,
    start: Annotated[UtcDatetime | None, Query(alias="from")] = None,
    end: Annotated[UtcDatetime | None, Query(alias="to")] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100, offset: Annotated[int, Query(ge=0)] = 0,
):
    assets.get_asset(db, asset_id)
    if "text/csv" in request.headers.get("accept", ""):
        content = prices.export_csv(db, asset_id, start, end)
        return Response(content, media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="asset-{asset_id}-prices.csv"'})
    items, total = prices.list_prices(db, asset_id, start=start, end=end, limit=limit, offset=offset)
    response.headers["X-Total-Count"] = str(total)
    if link := _link_header(request, total, limit, offset):
        response.headers["Link"] = link
    return PricePage(items=items, total=total, limit=limit, offset=offset)


@router.post("/{asset_id}/prices/import", response_model=ImportResultOut, summary="Bulk-import history from CSV (Content-Type: text/csv)")
async def import_prices(asset_id: int, request: Request, db: DB, settings: AppSettings, _key: ApiKeyAuth):
    body = await request.body()
    if len(body) > MAX_IMPORT_BYTES:
        return JSONResponse({"detail": "CSV is larger than 5 MB"}, status_code=413, media_type="application/problem+json")
    try:
        content = body.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise UnprocessableError("CSV must be UTF-8 encoded") from None
    asset = assets.get_asset(db, asset_id)
    result = prices.import_csv(db, asset, content, settings.max_import_rows)
    db.commit()
    return result
