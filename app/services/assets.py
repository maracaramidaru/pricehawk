from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.errors import ConflictError, NotFoundError, UnprocessableError
from app.models import Asset
from app.schemas import AssetCreate, AssetUpdate


def create_asset(db: Session, data: AssetCreate) -> Asset:
    asset = Asset(
        name=data.name, url=data.url, source=data.source, source_ref=data.source_ref,
        quote_currency=data.quote_currency, refresh_seconds=data.refresh_seconds,
    )
    db.add(asset)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise ConflictError("An asset with the same source and source_ref already exists") from None
    return asset


def get_asset(db: Session, asset_id: int) -> Asset:
    asset = db.get(Asset, asset_id)
    if asset is None:
        raise NotFoundError(f"Asset {asset_id} does not exist")
    return asset


def list_assets(db: Session, *, source: str | None, q: str | None, limit: int, offset: int) -> tuple[list[Asset], int]:
    query = select(Asset)
    if source:
        query = query.where(Asset.source == source)
    if q:
        query = query.where(func.lower(Asset.name).like(f"%{q.lower()}%"))
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    items = db.scalars(query.order_by(Asset.id.desc()).limit(limit).offset(offset)).all()
    return list(items), total


def update_asset(db: Session, asset: Asset, data: AssetUpdate) -> Asset:
    changes = data.model_dump(exclude_unset=True)
    if "refresh_seconds" in changes:
        if asset.source == "manual":
            raise UnprocessableError("refresh_seconds only applies to automatic sources")
        asset.refresh_seconds = changes["refresh_seconds"] or asset.refresh_seconds
        asset.next_poll_at = None
    if changes.get("name"):
        asset.name = changes["name"]
    if "url" in changes:
        asset.url = changes["url"]
    db.flush()
    return asset


def delete_asset(db: Session, asset: Asset) -> None:
    db.delete(asset)
    db.flush()
