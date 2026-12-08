"""
The receiving end of our own webhooks. Anyone can POST to /hooks/receive, so nothing is trusted until the signature
checks out: the same rule a customer's server would apply to us. Valid requests are stored (the newest KEEP rows).
"""
import hashlib
import hmac
import json
import logging

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings
from app.errors import UnauthorizedError, UnprocessableError
from app.models import ReceivedEvent, Webhook
from app.netsafety import BlockedTargetError, check_target
from app.services.webhooks import verify_signature

logger = logging.getLogger("pricehawk.receiver")
MAX_BODY_BYTES = 64 * 1024
KEEP = 200


def receiver_secret(settings: Settings) -> str:
    """The shared secret of the built-in webhook. Derived from SECRET_KEY, so it needs no extra setting or storage."""
    return hmac.new(settings.secret_key.encode(), b"ratehawk-receiver", hashlib.sha256).hexdigest()[:48]


def summarize(event_type: str, data: dict) -> str:
    if event_type == "alert.triggered":
        direction = "below" if data.get("direction") == "below" else "above"
        return f"{data.get('asset_name')} at {data.get('price')} {data.get('quote_currency')} crossed {direction} {data.get('threshold')}"
    if event_type == "ping":
        return f"test message: {data.get('message', '')}"[:200]
    return f"{event_type} for {data.get('asset_name', 'unknown')}"[:200]


def accept(db: Session, settings: Settings, *, body: bytes, timestamp: str | None, signature: str | None) -> bool:
    """Verify and store one delivery. Returns False when it was a repeat of one we already have (retries are harmless)."""
    if len(body) > MAX_BODY_BYTES:
        raise UnprocessableError("Body is larger than 64 KB")
    if not timestamp or not signature or not verify_signature(receiver_secret(settings), timestamp, body, signature):
        raise UnauthorizedError("Invalid or missing signature")
    try:
        envelope = json.loads(body)
        delivery_uuid, event_type, data = str(envelope["id"])[:36], str(envelope["type"])[:40], envelope.get("data") or {}
    except (ValueError, KeyError, TypeError):
        raise UnprocessableError("Body is not a webhook envelope") from None
    db.add(ReceivedEvent(
        delivery_uuid=delivery_uuid, event_type=event_type, summary=summarize(event_type, data if isinstance(data, dict) else {}),
        payload=body.decode("utf-8", "replace"),
    ))
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        return False
    newest = select(ReceivedEvent.id).order_by(ReceivedEvent.id.desc()).limit(KEEP)
    db.execute(delete(ReceivedEvent).where(ReceivedEvent.id.not_in(newest)))
    db.commit()
    return True


def list_received(db: Session, limit: int) -> list[ReceivedEvent]:
    return list(db.scalars(select(ReceivedEvent).order_by(ReceivedEvent.id.desc()).limit(limit)).all())


def ensure_receiver_webhook(db: Session, settings: Settings) -> bool:
    """Registers our own /hooks/receive as a webhook for alerts (once). Same address checks as any other webhook."""
    if not settings.public_url:
        return False
    url = settings.public_url.rstrip("/") + "/hooks/receive"
    if db.scalar(select(Webhook).where(Webhook.url == url)):
        return False
    try:
        check_target(url, allow_private=settings.webhook_allow_private_targets, require_https=settings.webhooks_require_https)
    except BlockedTargetError as exc:
        logger.warning("built-in webhook not registered: %s", exc)
        return False
    db.add(Webhook(url=url, secret=receiver_secret(settings), events="alert.triggered"))
    db.commit()
    return True
