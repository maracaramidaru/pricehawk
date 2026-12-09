from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.errors import ConflictError, NotFoundError
from app.models import Asset
from app.schemas import AssetCreate, AssetUpdate
from app.sources import parse_fx_ref


def create_asset(db: Session, data: AssetCreate) -> Asset:
    base, quote = parse_fx_ref(data.pair)
    asset = Asset(
        name=data.pair, source="frankfurter", source_ref=data.pair,
        quote_currency=quote, refresh_seconds=data.refresh_seconds,
    )
    db.add(asset)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise ConflictError("This currency pair is already tracked") from None
    return asset


def get_asset(db: Session, asset_id: int) -> Asset:
    asset = db.get(Asset, asset_id)
    if asset is None:
        raise NotFoundError(f"Currency pair {asset_id} does not exist")
    return asset


def list_assets(db: Session, *, q: str | None, limit: int, offset: int) -> tuple[list[Asset], int]:
    query = select(Asset)
    if q:
        query = query.where(func.lower(Asset.name).like(f"%{q.lower()}%"))
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    items = db.scalars(query.order_by(Asset.id.desc()).limit(limit).offset(offset)).all()
    return list(items), total


def update_asset(db: Session, asset: Asset, data: AssetUpdate) -> Asset:
    changes = data.model_dump(exclude_unset=True)
    if changes.get("refresh_seconds"):
        asset.refresh_seconds = changes["refresh_seconds"]
        asset.next_poll_at = None
    db.flush()
    return asset


def delete_asset(db: Session, asset: Asset) -> None:
    db.delete(asset)
    db.flush()
