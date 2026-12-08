import hashlib
import hmac
import secrets
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.errors import ConflictError, NotFoundError
from app.models import ApiKey
from app.timeutil import utcnow

TOUCH_INTERVAL = timedelta(seconds=60)


def hash_key(secret_key: str, raw_key: str) -> str:
    """Keyed hash (HMAC-SHA256). Keys are long random tokens, so a fast hash is right; for passwords use argon2/bcrypt."""
    return hmac.new(secret_key.encode(), raw_key.encode(), hashlib.sha256).hexdigest()


def create_key(db: Session, secret_key: str, name: str) -> tuple[ApiKey, str]:
    raw = "phk_" + secrets.token_urlsafe(32)
    key = ApiKey(name=name, key_prefix=raw[:8], key_hash=hash_key(secret_key, raw))
    db.add(key)
    db.flush()
    return key, raw


MIN_BOOTSTRAP_KEY_LENGTH = 32


def ensure_bootstrap_key(db: Session, secret_key: str, raw: str) -> bool:
    """Make sure the operator-chosen key exists (stored hashed, like every key). Returns True if it was created."""
    if len(raw) < MIN_BOOTSTRAP_KEY_LENGTH:
        raise ValueError(f"BOOTSTRAP_API_KEY must be at least {MIN_BOOTSTRAP_KEY_LENGTH} characters")
    key_hash = hash_key(secret_key, raw)
    if db.scalar(select(ApiKey).where(ApiKey.key_hash == key_hash)) is not None:
        return False
    db.add(ApiKey(name="bootstrap", key_prefix=raw[:8], key_hash=key_hash))
    db.commit()
    return True


def verify_key(db: Session, secret_key: str, raw: str) -> ApiKey | None:
    key = db.scalar(select(ApiKey).where(ApiKey.key_hash == hash_key(secret_key, raw), ApiKey.is_active.is_(True)))
    if key is not None:
        now = utcnow()
        if key.last_used_at is None or now - key.last_used_at > TOUCH_INTERVAL:
            key.last_used_at = now
            db.commit()
    return key


def any_key_ever_created(db: Session) -> bool:
    return (db.scalar(select(func.count()).select_from(ApiKey)) or 0) > 0


def list_keys(db: Session) -> list[ApiKey]:
    return list(db.scalars(select(ApiKey).order_by(ApiKey.id)).all())


def revoke_key(db: Session, key_id: int) -> None:
    key = db.get(ApiKey, key_id)
    if key is None:
        raise NotFoundError(f"API key {key_id} does not exist")
    active = db.scalar(select(func.count()).select_from(ApiKey).where(ApiKey.is_active.is_(True))) or 0
    if key.is_active and active <= 1:
        raise ConflictError("Cannot revoke the last active API key (you would lock yourself out)")
    key.is_active = False
    db.flush()
