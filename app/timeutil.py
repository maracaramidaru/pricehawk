"""Time helpers. The whole app stores naive UTC datetimes and exposes them as ISO-8601 with a 'Z' suffix."""
from datetime import datetime, timezone


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def to_utc_naive(value: datetime) -> datetime:
    """Convert any datetime (aware or naive-UTC) to naive UTC."""
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def iso_z(value: datetime) -> str:
    return value.isoformat() + "Z"
