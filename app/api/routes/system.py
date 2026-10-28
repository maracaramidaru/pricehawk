import time
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse

from app.api.deps import ApiKeyAuth, DB
from app.schemas import ErrorLogOut, HealthOut, InfoOut
from app.services import diagnostics

router = APIRouter()
STATIC_DIR = Path(__file__).resolve().parents[2] / "static"


@router.get("/", include_in_schema=False)
def web_ui():
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


@router.get("/health", response_model=HealthOut, tags=["Diagnostics"], summary="Liveness + database check (503 when degraded)")
def health(request: Request, db: DB):
    state, up = request.app.state, diagnostics.database_is_up(db)
    body = HealthOut(
        status="ok" if up else "degraded", database="up" if up else "down", version=state.settings.version,
        environment=state.settings.environment, uptime_seconds=round(time.monotonic() - state.started_at, 1),
    )
    return JSONResponse(body.model_dump(mode="json"), status_code=200 if up else 503)


@router.get("/api/v1/diagnostics/info", response_model=InfoOut, tags=["Diagnostics"])
def info(request: Request):
    state = request.app.state
    scheduler = getattr(state, "scheduler", None)
    return InfoOut(
        app=state.settings.app_name, version=state.settings.version, environment=state.settings.environment,
        scheduler_enabled=scheduler is not None, scheduler_last_tick_at=getattr(scheduler, "last_tick_at", None),
        scheduler_polled_total=getattr(scheduler, "polled_total", 0), sources=state.sources.names(),
        websocket_clients=state.ws_manager.count,
        rate_limit_per_minute=state.settings.rate_limit_per_minute if state.settings.rate_limit_enabled else None,
    )


@router.get("/api/v1/diagnostics/errors", response_model=list[ErrorLogOut], tags=["Diagnostics"], summary="Last recorded errors (for support)")
def errors(db: DB, _key: ApiKeyAuth, limit: Annotated[int, Query(ge=1, le=200)] = 20):
    return diagnostics.recent_errors(db, limit)


@router.get("/metrics", response_class=PlainTextResponse, tags=["Diagnostics"], summary="Prometheus metrics")
def metrics(request: Request):
    state = request.app.state
    gauges = {"pricehawk_websocket_clients": state.ws_manager.count, "pricehawk_uptime_seconds": round(time.monotonic() - state.started_at, 1)}
    return PlainTextResponse(state.metrics.render(gauges), media_type="text/plain; version=0.0.4")


@router.websocket("/ws/prices")
async def prices_stream(websocket: WebSocket, asset_id: int | None = None):
    """Live events: {"type": "price.recorded" | "alert.triggered", "data": {...}}. Optional ?asset_id= filter."""
    manager = websocket.app.state.ws_manager
    await manager.connect(websocket, asset_id)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket)
