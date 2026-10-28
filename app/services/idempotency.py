"""Idempotency-Key support: a retried POST (timeout, double click) returns the first result instead of repeating the work."""
import hashlib

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import IdempotencyRecord


def fingerprint(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def find(db: Session, key: str, scope: str) -> IdempotencyRecord | None:
    return db.scalar(select(IdempotencyRecord).where(IdempotencyRecord.key == key, IdempotencyRecord.scope == scope))


def store(db: Session, key: str, scope: str, request_hash: str, status_code: int, body: str) -> None:
    db.add(IdempotencyRecord(key=key, scope=scope, request_hash=request_hash, status_code=status_code, response_body=body))
