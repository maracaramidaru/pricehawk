from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Header, Query, Request, Response
from sqlalchemy.exc import IntegrityError

from app.api.deps import DB, ApiKeyAuth
from app.errors import UnprocessableError
from app.schemas import (
    AssetCreate,
    AssetOut,
    AssetPage,
    AssetUpdate,
    PricePage,
    UtcDatetime,
)
from app.services import assets, idempotency, prices

router = APIRouter(prefix="/api/v1/assets", tags=["Currency pairs & rates"])


def _link_header(request: Request, total: int, limit: int, offset: int) -> str | None:
    def url(new_offset: int) -> str:
        params = {**dict(request.query_params), "limit": limit, "offset": new_offset}
        return f"{request.url.path}?{urlencode(params)}"

    links = []
    if offset + limit < total:
        links.append(f'<{url(offset + limit)}>; rel="next"')
    if offset > 0:
        links.append(f'<{url(max(0, offset - limit))}>; rel="prev"')
    return ", ".join(links) or None


@router.post("", status_code=201, response_model=AssetOut, summary="Track a currency pair (supports the Idempotency-Key header)")
def create_asset(
    data: AssetCreate, request: Request, response: Response, db: DB, key: ApiKeyAuth,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
):
    scope = fp = None
    if idempotency_key:
        if not 1 <= len(idempotency_key) <= 128:
            raise UnprocessableError("Idempotency-Key must be 1-128 characters")
        scope, fp = f"{key.id}:{request.url.path}", idempotency.fingerprint(data.model_dump_json().encode())
        if replay := _replay(db, idempotency_key, scope, fp):
            return replay
    asset = assets.create_asset(db, data)
    body = AssetOut.model_validate(asset).model_dump_json()
    if idempotency_key:
        idempotency.store(db, idempotency_key, scope, fp, 201, body)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if idempotency_key and (replay := _replay(db, idempotency_key, scope, fp)):
            return replay
        raise
    return Response(content=body, status_code=201, media_type="application/json", headers={"Location": f"/api/v1/assets/{asset.id}"})


@router.get("", response_model=AssetPage, summary="List tracked currency pairs (paginated)")
def list_assets(
    request: Request, response: Response, db: DB,
    limit: Annotated[int, Query(ge=1, le=200)] = 50, offset: Annotated[int, Query(ge=0)] = 0,
    q: Annotated[str | None, Query(max_length=60)] = None,
):
    items, total = assets.list_assets(db, q=q, limit=limit, offset=offset)
    response.headers["X-Total-Count"] = str(total)
    if link := _link_header(request, total, limit, offset):
        response.headers["Link"] = link
    return AssetPage(items=items, total=total, limit=limit, offset=offset)


@router.get("/{asset_id}", response_model=AssetOut, summary="One tracked pair")
def get_asset(asset_id: int, db: DB):
    return assets.get_asset(db, asset_id)


@router.patch("/{asset_id}", response_model=AssetOut, summary="Change how often a pair is checked")
def update_asset(asset_id: int, data: AssetUpdate, db: DB, _key: ApiKeyAuth):
    asset = assets.update_asset(db, assets.get_asset(db, asset_id), data)
    db.commit()
    return asset


@router.delete("/{asset_id}", status_code=204, summary="Stop tracking a pair and delete its history")
def delete_asset(asset_id: int, db: DB, _key: ApiKeyAuth):
    assets.delete_asset(db, assets.get_asset(db, asset_id))
    db.commit()
    return Response(status_code=204)


def _replay(db, key: str, scope: str, fp: str) -> Response | None:
    record = idempotency.find(db, key, scope)
    if record is None:
        return None
    if record.request_hash != fp:
        raise UnprocessableError("This Idempotency-Key was already used with a different request body")
    return Response(content=record.response_body, status_code=record.status_code,
                    media_type="application/json", headers={"Idempotent-Replay": "true"})


@router.get("/{asset_id}/prices", response_model=PricePage, summary="Rate history (JSON, or CSV with Accept: text/csv)")
def list_prices(
    asset_id: int, request: Request, response: Response, db: DB,
    start: Annotated[UtcDatetime | None, Query(alias="from")] = None,
    end: Annotated[UtcDatetime | None, Query(alias="to")] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100, offset: Annotated[int, Query(ge=0)] = 0,
):
    assets.get_asset(db, asset_id)
    if "text/csv" in request.headers.get("accept", ""):
        content = prices.export_csv(db, asset_id, start, end)
        return Response(content, media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="pair-{asset_id}-rates.csv"'})
    items, total = prices.list_prices(db, asset_id, start=start, end=end, limit=limit, offset=offset)
    response.headers["X-Total-Count"] = str(total)
    if link := _link_header(request, total, limit, offset):
        response.headers["Link"] = link
    return PricePage(items=items, total=total, limit=limit, offset=offset)
