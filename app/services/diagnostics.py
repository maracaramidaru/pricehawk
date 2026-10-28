from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import ErrorLog


def log_error(
    db: Session, *, endpoint: str, status_code: int, message: str,
    request_id: str | None = None, method: str | None = None,
) -> None:
    db.add(ErrorLog(
        endpoint=endpoint[:255], status_code=status_code, error_message=message[:2000],
        request_id=request_id, method=method,
    ))
    db.commit()


def recent_errors(db: Session, limit: int) -> list[ErrorLog]:
    return list(db.scalars(select(ErrorLog).order_by(ErrorLog.id.desc()).limit(limit)).all())


def database_is_up(db: Session) -> bool:
    try:
        db.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
