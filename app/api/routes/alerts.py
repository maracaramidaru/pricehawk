from fastapi import APIRouter, Response

from app.api.deps import DB, ApiKeyAuth
from app.schemas import AlertCreate, AlertOut
from app.services import alerts

router = APIRouter(prefix="/api/v1/alerts", tags=["Alerts"])


@router.post("", status_code=201, response_model=AlertOut, summary="Create an alert: fires when a pair crosses a rate")
def create_alert(data: AlertCreate, response: Response, db: DB, _key: ApiKeyAuth):
    rule = alerts.create_rule(db, data)
    db.commit()
    response.headers["Location"] = f"/api/v1/alerts/{rule.id}"
    return rule


@router.get("", response_model=list[AlertOut], summary="List alerts (optionally for one pair)")
def list_alerts(db: DB, asset_id: int | None = None):
    return alerts.list_rules(db, asset_id)


@router.delete("/{rule_id}", status_code=204, summary="Delete an alert")
def delete_alert(rule_id: int, db: DB, _key: ApiKeyAuth):
    alerts.delete_rule(db, rule_id)
    db.commit()
    return Response(status_code=204)
