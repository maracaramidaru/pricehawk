"""FastAPI dependencies: everything a route needs is injected, never imported as a global (so tests can swap it)."""
from typing import Annotated, Iterator

from fastapi import Depends, Request
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.config import Settings
from app.errors import UnauthorizedError
from app.events import EventBus
from app.models import ApiKey
from app.services import auth


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_bus(request: Request) -> EventBus:
    return request.app.state.bus


def get_db(request: Request) -> Iterator[Session]:
    with request.app.state.session_factory() as session:
        yield session


DB = Annotated[Session, Depends(get_db)]
Bus = Annotated[EventBus, Depends(get_bus)]
AppSettings = Annotated[Settings, Depends(get_settings)]


api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False, description="Key from POST /auth/keys or `python -m app.cli create-key`")
bearer_scheme = HTTPBearer(auto_error=False, description="Same key, sent as `Authorization: Bearer <key>`")


def _extract_key(header_key: str | None, bearer: HTTPAuthorizationCredentials | None) -> str | None:
    if header_key and header_key.strip():
        return header_key.strip()
    if bearer and bearer.credentials.strip():
        return bearer.credentials.strip()
    return None


def require_api_key(
    db: DB, settings: AppSettings,
    header_key: Annotated[str | None, Depends(api_key_header)] = None,
    bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)] = None,
) -> ApiKey:
    raw = _extract_key(header_key, bearer)
    key = auth.verify_key(db, settings.secret_key, raw) if raw else None
    if key is None:
        raise UnauthorizedError("Missing or invalid API key. Send it in the X-API-Key header.")
    return key


def optional_api_key(
    db: DB, settings: AppSettings,
    header_key: Annotated[str | None, Depends(api_key_header)] = None,
    bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)] = None,
) -> ApiKey | None:
    raw = _extract_key(header_key, bearer)
    return auth.verify_key(db, settings.secret_key, raw) if raw else None


ApiKeyAuth = Annotated[ApiKey, Depends(require_api_key)]
