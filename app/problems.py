"""Errors are returned as RFC 9457 `application/problem+json` documents, with the request id for support."""
import asyncio
import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.errors import DomainError, UnauthorizedError
from app.services import diagnostics

logger = logging.getLogger("pricehawk.errors")
PROBLEM_JSON = "application/problem+json"


def problem_response(request: Request, status: int, title: str, detail: str, headers: dict | None = None, **extra) -> JSONResponse:
    body = {
        "type": "about:blank", "title": title, "status": status, "detail": detail,
        "instance": request.url.path, "request_id": getattr(request.state, "request_id", None),
        **extra,
    }
    return JSONResponse(body, status_code=status, media_type=PROBLEM_JSON, headers=headers)


def persist_error(request: Request, status: int, message: str) -> None:
    try:
        with request.app.state.session_factory() as db:
            diagnostics.log_error(
                db, endpoint=request.url.path, status_code=status, message=message,
                request_id=getattr(request.state, "request_id", None), method=request.method,
            )
    except Exception:
        logger.exception("could not persist error log")


def register_handlers(app: FastAPI) -> None:
    @app.exception_handler(DomainError)
    async def _domain(request: Request, exc: DomainError):
        headers = {"WWW-Authenticate": "ApiKey"} if isinstance(exc, UnauthorizedError) else None
        return problem_response(request, exc.status_code, exc.title, exc.detail, headers)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):
        errors = [{"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
        return problem_response(request, 422, "Validation Error", "The request is not valid.", errors=errors)

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException):
        if exc.status_code >= 500:
            await asyncio.to_thread(persist_error, request, exc.status_code, str(exc.detail))
        from http import HTTPStatus
        try:
            title = HTTPStatus(exc.status_code).phrase
        except ValueError:
            title = "Error"
        return problem_response(request, exc.status_code, title, str(exc.detail), dict(exc.headers or {}))
