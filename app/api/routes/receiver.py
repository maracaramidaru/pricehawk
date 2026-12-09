from typing import Annotated

from fastapi import APIRouter, Header, Query, Request, Response

from app.api.deps import DB, AppSettings
from app.schemas import ReceivedEventOut
from app.services import receiver

router = APIRouter(tags=["Webhook receiver"])


@router.post("/hooks/receive", summary="Receives this app's own signed webhooks (the signature is the only credential)")
async def receive(
    request: Request, response: Response, db: DB, settings: AppSettings,
    timestamp: Annotated[str | None, Header(alias="X-PriceHawk-Timestamp")] = None,
    signature: Annotated[str | None, Header(alias="X-PriceHawk-Signature")] = None,
):
    stored = receiver.accept(db, settings, body=await request.body(), timestamp=timestamp, signature=signature)
    return {"accepted": True, "duplicate": not stored}


@router.get("/api/v1/received", response_model=list[ReceivedEventOut], summary="Webhooks received and verified by this app (newest first)")
def received(db: DB, limit: Annotated[int, Query(ge=1, le=100)] = 20):
    return receiver.list_received(db, limit)
