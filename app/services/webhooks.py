"""
Outgoing webhooks. Each request is signed so the receiver can prove it came from us and was not replayed:
    X-PriceHawk-Signature: sha256=HMAC_SHA256(secret, "<timestamp>.<raw body>")
Delivery is retried with exponential backoff on network errors / 5xx / 429, and a per-webhook circuit breaker
stops us from hammering an endpoint that is down.
"""
import asyncio
import hashlib
import hmac
import json
import logging
import secrets
import time
import uuid
from dataclasses import dataclass
from typing import Awaitable, Callable

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.errors import NotFoundError, UnprocessableError
from app.events import AlertTriggered, PriceRecorded, event_to_dict
from app.models import Webhook, WebhookDelivery
from app.netsafety import BlockedTargetError, check_target
from app.resilience import CircuitBreaker, retry_async
from app.schemas import WebhookCreate
from app.timeutil import iso_z, utcnow

logger = logging.getLogger("pricehawk.webhooks")


def create_webhook(db: Session, data: WebhookCreate, settings: Settings) -> tuple[Webhook, str]:
    try:
        check_target(
            data.url, allow_private=settings.webhook_allow_private_targets, require_https=settings.webhooks_require_https,
        )
    except BlockedTargetError as exc:
        raise UnprocessableError(f"Webhook URL rejected: {exc}") from exc
    secret = secrets.token_hex(24)
    hook = Webhook(url=data.url, secret=secret, events=",".join(data.events))
    db.add(hook)
    db.flush()
    return hook, secret


def get_webhook(db: Session, webhook_id: int) -> Webhook:
    hook = db.get(Webhook, webhook_id)
    if hook is None:
        raise NotFoundError(f"Webhook {webhook_id} does not exist")
    return hook


def list_webhooks(db: Session) -> list[Webhook]:
    return list(db.scalars(select(Webhook).order_by(Webhook.id)).all())


def delete_webhook(db: Session, webhook_id: int) -> None:
    db.delete(get_webhook(db, webhook_id))
    db.flush()


def list_deliveries(db: Session, webhook_id: int, limit: int) -> list[WebhookDelivery]:
    get_webhook(db, webhook_id)
    query = select(WebhookDelivery).where(WebhookDelivery.webhook_id == webhook_id).order_by(WebhookDelivery.id.desc()).limit(limit)
    return list(db.scalars(query).all())


def sign(secret: str, timestamp: int | str, body: bytes) -> str:
    mac = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    return "sha256=" + mac.hexdigest()


def verify_signature(secret: str, timestamp: str, body: bytes, header: str, *, tolerance_seconds: int = 300, now: float | None = None) -> bool:
    """What a RECEIVER should do: constant-time compare + reject old timestamps (replay protection)."""
    try:
        age = abs((now if now is not None else time.time()) - int(timestamp))
    except ValueError:
        return False
    return age <= tolerance_seconds and hmac.compare_digest(sign(secret, timestamp, body), header)


class _TemporaryFailure(Exception):
    pass


@dataclass
class DeliveryResult:
    delivery_id: int
    success: bool
    attempts: int
    status_code: int | None
    error: str | None
    duration_ms: int


class WebhookDispatcher:
    def __init__(
        self, session_factory: sessionmaker[Session], client: httpx.AsyncClient, settings: Settings,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        self._session_factory = session_factory
        self._client = client
        self._settings = settings
        self._sleep = sleep
        self._breakers: dict[int, CircuitBreaker] = {}

    def breaker_for(self, webhook_id: int) -> CircuitBreaker:
        if webhook_id not in self._breakers:
            self._breakers[webhook_id] = CircuitBreaker(
                self._settings.webhook_breaker_threshold, self._settings.webhook_breaker_cooldown_seconds,
            )
        return self._breakers[webhook_id]

    async def on_event(self, event: PriceRecorded | AlertTriggered) -> None:
        hooks = await asyncio.to_thread(self._matching_hooks, event.type)
        if hooks:
            data = event_to_dict(event)
            await asyncio.gather(*(self.deliver(h_id, url, secret, event.type, data) for h_id, url, secret in hooks))

    def _matching_hooks(self, event_type: str) -> list[tuple[int, str, str]]:
        with self._session_factory() as db:
            hooks = db.scalars(select(Webhook).where(Webhook.is_active.is_(True))).all()
            return [(h.id, h.url, h.secret) for h in hooks if event_type in h.events.split(",")]

    async def deliver(self, webhook_id: int, url: str, secret: str, event_type: str, data: dict) -> DeliveryResult:
        delivery_uuid = str(uuid.uuid4())
        body = json.dumps({"id": delivery_uuid, "type": event_type, "created_at": iso_z(utcnow()), "data": data}).encode()
        timestamp = int(time.time())
        headers = {
            "Content-Type": "application/json",
            "User-Agent": f"PriceHawk/{self._settings.version}",
            "X-PriceHawk-Event": event_type,
            "X-PriceHawk-Delivery": delivery_uuid,
            "X-PriceHawk-Timestamp": str(timestamp),
            "X-PriceHawk-Signature": sign(secret, timestamp, body),
        }
        breaker = self.breaker_for(webhook_id)
        started = time.monotonic()
        attempts, status, error, success = 0, None, None, False

        # Checked on EVERY delivery, not only at registration: DNS can change after the URL was accepted.
        blocked = await asyncio.to_thread(self._blocked_reason, url)
        if blocked:
            error = f"blocked target: {blocked}"
        elif not breaker.allow():
            error = "circuit open: endpoint failed repeatedly, delivery skipped"
        else:
            async def attempt() -> httpx.Response:
                nonlocal attempts, status
                attempts += 1
                try:
                    response = await self._client.post(url, content=body, headers=headers)
                except httpx.HTTPError as exc:
                    raise _TemporaryFailure(f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__) from exc
                status = response.status_code
                if status >= 500 or status == 429:
                    raise _TemporaryFailure(f"HTTP {status}")
                return response

            try:
                response = await retry_async(
                    attempt, attempts=self._settings.webhook_max_attempts,
                    base_delay=self._settings.webhook_backoff_seconds,
                    should_retry=lambda exc: isinstance(exc, _TemporaryFailure), sleep=self._sleep,
                )
                success = 200 <= response.status_code < 300
                error = None if success else f"HTTP {response.status_code}"
            except _TemporaryFailure as exc:
                error = str(exc)
            breaker.record_success() if success else breaker.record_failure()

        duration_ms = int((time.monotonic() - started) * 1000)
        delivery_id = await asyncio.to_thread(
            self._save, webhook_id, delivery_uuid, event_type, success, attempts, status, error, duration_ms,
        )
        if not success:
            logger.warning("webhook %s delivery failed: %s", webhook_id, error)
        return DeliveryResult(delivery_id, success, attempts, status, error, duration_ms)

    def _blocked_reason(self, url: str) -> str | None:
        try:
            check_target(
                url, allow_private=self._settings.webhook_allow_private_targets,
                require_https=self._settings.webhooks_require_https,
            )
        except BlockedTargetError as exc:
            return str(exc)
        return None

    def _save(self, webhook_id, delivery_uuid, event_type, success, attempts, status, error, duration_ms) -> int:
        with self._session_factory() as db:
            row = WebhookDelivery(
                webhook_id=webhook_id, delivery_uuid=delivery_uuid, event_type=event_type, success=success,
                attempts=attempts, status_code=status, error=error, duration_ms=duration_ms,
            )
            db.add(row)
            try:
                db.commit()
            except Exception:
                db.rollback()
                return 0
            return row.id
