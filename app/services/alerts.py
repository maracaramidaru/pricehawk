from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import NotFoundError
from app.models import AlertRule
from app.schemas import AlertCreate
from app.services.assets import get_asset


def crossed(direction: str, threshold: float, previous: float | None, current: float) -> bool:
    """
    Edge-triggered: an alert fires when the price CROSSES the threshold, not on every price while beyond it.
    It re-arms on its own once the price goes back to the other side. With no previous price, "already
    beyond the threshold" counts as a crossing.
    """
    if direction == "below":
        return current <= threshold and (previous is None or previous > threshold)
    return current >= threshold and (previous is None or previous < threshold)


def create_rule(db: Session, data: AlertCreate) -> AlertRule:
    get_asset(db, data.asset_id)
    rule = AlertRule(asset_id=data.asset_id, direction=data.direction, threshold=data.threshold)
    db.add(rule)
    db.flush()
    return rule


def list_rules(db: Session, asset_id: int | None = None) -> list[AlertRule]:
    query = select(AlertRule).order_by(AlertRule.id.desc())
    if asset_id is not None:
        query = query.where(AlertRule.asset_id == asset_id)
    return list(db.scalars(query).all())


def delete_rule(db: Session, rule_id: int) -> None:
    rule = db.get(AlertRule, rule_id)
    if rule is None:
        raise NotFoundError(f"Alert rule {rule_id} does not exist")
    db.delete(rule)
    db.flush()
