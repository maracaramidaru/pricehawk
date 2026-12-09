from typing import Annotated

from fastapi import APIRouter, Query, Request, Response

from app.api.deps import DB, ApiKeyAuth, AppSettings
from app.schemas import DeliveryOut, WebhookCreate, WebhookCreated, WebhookOut
from app.services import webhooks

router = APIRouter(prefix="/api/v1/webhooks", tags=["Webhooks"])


def _out(hook) -> WebhookOut:
    return WebhookOut(id=hook.id, url=hook.url, events=hook.events.split(","), is_active=hook.is_active, created_at=hook.created_at)


@router.post("", status_code=201, response_model=WebhookCreated, summary="Register a URL to be called on events")
def create_webhook(data: WebhookCreate, response: Response, db: DB, settings: AppSettings, _key: ApiKeyAuth):
    hook, secret = webhooks.create_webhook(db, data, settings)
    db.commit()
    response.headers["Location"] = f"/api/v1/webhooks/{hook.id}"
    return WebhookCreated(**_out(hook).model_dump(), secret=secret)


@router.get("", response_model=list[WebhookOut], summary="List webhooks")
def list_webhooks(db: DB, _key: ApiKeyAuth):
    return [_out(h) for h in webhooks.list_webhooks(db)]


@router.delete("/{webhook_id}", status_code=204, summary="Delete a webhook")
def delete_webhook(webhook_id: int, db: DB, _key: ApiKeyAuth):
    webhooks.delete_webhook(db, webhook_id)
    db.commit()
    return Response(status_code=204)


@router.get("/{webhook_id}/deliveries", response_model=list[DeliveryOut], summary="Delivery log (attempts, status, errors)")
def deliveries(webhook_id: int, db: DB, _key: ApiKeyAuth, limit: Annotated[int, Query(ge=1, le=200)] = 50):
    return webhooks.list_deliveries(db, webhook_id, limit)


@router.post("/{webhook_id}/test", response_model=DeliveryOut, summary="Send a signed 'ping' now and see what happened")
async def test_webhook(webhook_id: int, request: Request, db: DB, _key: ApiKeyAuth):
    hook = webhooks.get_webhook(db, webhook_id)
    result = await request.app.state.dispatcher.deliver(hook.id, hook.url, hook.secret, "ping", {"message": "hello from RateHawk"})
    db.expire_all()
    return db.get(webhooks.WebhookDelivery, result.delivery_id)
