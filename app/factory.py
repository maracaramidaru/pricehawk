"""Application factory: builds a fully wired app from Settings. Tests build their own with a temp database."""
import asyncio
import contextlib
import logging
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

from app.api.routes import alerts, analytics, assets, auth, system, webhooks
from app.cli import add_fx_demo_alerts, backfill_fx_session, seed_demo_session
from app.config import DEFAULT_SECRET, Settings
from app.db import init_db, make_engine, make_session_factory
from app.events import AlertTriggered, EventBus, PriceRecorded
from app.services import auth as auth_service
from app.metrics import Metrics
from app.middleware import ConditionalGetMiddleware, RateLimiter, RateLimitMiddleware, RequestContextMiddleware
from app.problems import register_handlers
from app.realtime import ConnectionManager
from app.scheduler import Scheduler
from app.services.webhooks import WebhookDispatcher
from app.sources import SourceRegistry, build_sources

DESCRIPTION = """
Track prices (products you check by hand, or simulated instruments), get **alerts** when a price crosses a threshold,
stream changes over **WebSocket**, receive **signed webhooks**, and explore the history with **SQL analytics**.
Write endpoints need an `X-API-Key` header; reads are public.
"""


def _seed_demo(session_factory) -> None:
    with session_factory() as db:
        seed_demo_session(db)


def _seed_fx_demo(session_factory, settings: Settings) -> None:
    """Real exchange rates for the public demo. Needs the network, so a failure only costs the demo some data."""
    log = logging.getLogger("pricehawk")
    for pair in settings.demo_fx_pair_list:
        try:
            with session_factory() as db:
                backfill_fx_session(db, settings, pair)
                add_fx_demo_alerts(db, pair)
        except Exception as exc:                       # a demo must start even when the rates API is down
            log.warning("could not load exchange-rate history for %s: %s", pair, exc)


async def _seed_fx_demo_async(session_factory, settings: Settings) -> None:
    await asyncio.to_thread(_seed_fx_demo, session_factory, settings)


def create_app(
    settings: Settings | None = None, *, sources: SourceRegistry | None = None, http_client: httpx.AsyncClient | None = None,
) -> FastAPI:
    settings = settings or Settings()
    if settings.is_production and (settings.secret_key == DEFAULT_SECRET or len(settings.secret_key) < 32):
        raise RuntimeError("Refusing to start in production: set SECRET_KEY to a random value of at least 32 characters")
    logging.basicConfig(level=settings.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    engine = make_engine(settings.database_url)
    session_factory = make_session_factory(engine)
    bus, ws_manager = EventBus(), ConnectionManager()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        init_db(engine)
        if settings.bootstrap_api_key:
            with session_factory() as db:
                if auth_service.ensure_bootstrap_key(db, settings.secret_key, settings.bootstrap_api_key):
                    logging.getLogger("pricehawk").info("bootstrap API key created")
        fx_task = None
        if settings.demo_mode:
            await asyncio.to_thread(_seed_demo, session_factory)
            if settings.demo_fx_pair_list:
                fx_task = asyncio.create_task(_seed_fx_demo_async(session_factory, settings))   # does not delay startup
        if settings.secret_key == DEFAULT_SECRET:
            logging.getLogger('pricehawk').warning('SECRET_KEY is the default value: set your own in .env (API key hashes depend on it)')
        bus.bind_loop(asyncio.get_running_loop())
        client = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(settings.http_timeout_seconds, connect=3.0),
            follow_redirects=False,      # a 302 to an internal address would bypass the SSRF check
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        )
        dispatcher = WebhookDispatcher(session_factory, client, settings)
        app.state.dispatcher = dispatcher
        for event_type in (PriceRecorded, AlertTriggered):
            bus.subscribe(event_type, ws_manager.on_event)
            bus.subscribe(event_type, dispatcher.on_event)

        task = None
        if settings.scheduler_enabled:
            app.state.scheduler = Scheduler(session_factory, app.state.sources, bus, settings)
            task = asyncio.create_task(app.state.scheduler.run_forever())
        try:
            yield
        finally:
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            if fx_task:
                fx_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await fx_task
            await app.state.sources.aclose()
            if http_client is None:
                await client.aclose()
            bus.bind_loop(None)
            engine.dispose()

    app = FastAPI(title=settings.app_name, version=settings.version, description=DESCRIPTION, lifespan=lifespan)
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.bus = bus
    app.state.ws_manager = ws_manager
    app.state.metrics = Metrics()
    app.state.sources = sources or build_sources(settings)
    app.state.started_at = time.monotonic()
    if settings.rate_limit_enabled:
        app.state.rate_limiter = RateLimiter(settings.rate_limit_per_minute)

    register_handlers(app)
    app.add_middleware(ConditionalGetMiddleware)
    app.add_middleware(RateLimitMiddleware)
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    if settings.cors_origins:
        app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_methods=["*"], allow_headers=["*"],
                           expose_headers=["Link", "X-Total-Count", "ETag", "X-Request-ID", "Retry-After"])
    app.add_middleware(RequestContextMiddleware)

    for module in (system, auth, assets, alerts, analytics, webhooks):
        app.include_router(module.router)
    return app
