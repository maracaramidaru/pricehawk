from fastapi import APIRouter, Response

from app.api.deps import ApiKeyAuth, AppSettings, DB, optional_api_key
from app.errors import UnauthorizedError
from app.schemas import ApiKeyCreate, ApiKeyCreated, ApiKeyOut
from app.services import auth
from fastapi import Depends
from typing import Annotated
from app.models import ApiKey

router = APIRouter(prefix="/auth", tags=["API keys"])


@router.post("/keys", status_code=201, response_model=ApiKeyCreated, summary="Create an API key (open only until the first key exists)")
def create_key(data: ApiKeyCreate, db: DB, settings: AppSettings, caller: Annotated[ApiKey | None, Depends(optional_api_key)]):
    if caller is None:
        if not settings.http_bootstrap_enabled:
            raise UnauthorizedError("Key creation without a key is disabled in production. Authenticate with an existing key.")
        if auth.any_key_ever_created(db):
            raise UnauthorizedError("An API key already exists. Authenticate with it (X-API-Key) to create another.")
    key, raw = auth.create_key(db, settings.secret_key, data.name)
    db.commit()
    return ApiKeyCreated(**ApiKeyOut.model_validate(key).model_dump(), key=raw)


@router.get("/keys", response_model=list[ApiKeyOut])
def list_keys(db: DB, _key: ApiKeyAuth):
    return auth.list_keys(db)


@router.delete("/keys/{key_id}", status_code=204)
def revoke_key(key_id: int, db: DB, _key: ApiKeyAuth):
    auth.revoke_key(db, key_id)
    db.commit()
    return Response(status_code=204)
