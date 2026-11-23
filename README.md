# PriceHawk

A price-tracking service built with **FastAPI**. You track things that have a price, get **alerts** when a price
crosses a threshold, watch changes **live over WebSocket**, receive **signed webhooks**, and explore the history
with **SQL analytics** (window functions, CTEs, a view). It ships with a small web UI, an admin CLI and a
112-test suite.

> **Where do prices come from?** Three sources, all of which work offline and cannot be blocked:
> prices **you enter** (UI or API), **CSV import**, and a built-in **market simulator** that produces a new price every
> few seconds so alerts and live updates can be seen working. The simulator is *synthetic data*, not real market data.
> There is deliberately **no web scraping**: shops block bots, and an app that depends on it cannot be relied on.

## What it demonstrates

| Area | What is in the code | Where |
|------|--------------------|-------|
| **FastAPI & architecture** | app factory, dependency injection, router → service → model layers, domain errors mapped to HTTP, lifespan-managed background work | `factory.py`, `api/`, `services/`, `errors.py`, `problems.py` |
| **SQL** | constraints enforced by the DB (FKs, `UNIQUE`, `CHECK`), `LAG`, `ROW_NUMBER`, moving-average window frame, OHLC candles, conditional aggregation `SUM(CASE WHEN…)`, a `VIEW`, index usage proven with `EXPLAIN QUERY PLAN` | `models.py`, `db.py`, `services/analytics.py`, `tests/test_database.py` |
| **REST / HTTP** | `201`+`Location`, `204`, `409`, `422`, `429`+`Retry-After`, **`ETag` / `If-None-Match` → `304`**, gzip, `Link` pagination headers, `Accept: text/csv` negotiation, **`Idempotency-Key`**, request ids, RFC 9457 `problem+json` errors | `middleware.py`, `api/routes/assets.py`, `problems.py` |
| **Networking** | **WebSocket** live feed, **HMAC-SHA256 signed webhooks** with retry/backoff and a **circuit breaker**, pooled async HTTP client with timeouts, tests against real local sockets | `realtime.py`, `services/webhooks.py`, `resilience.py` |
| **Reliability** | background scheduler whose state lives in the DB (restart-safe), exponential backoff on failures, every failure recorded for support | `scheduler.py` |
| **Security** | API keys stored only as keyed hashes and shown once, first-key bootstrap that closes itself, cannot revoke the last key, rate limiting, security headers, constant-time signature check | `services/auth.py`, `middleware.py` |
| **Operability** | `/health` (real DB check, `503` when degraded), Prometheus `/metrics`, persistent error log with request ids, access log with request ids | `api/routes/system.py`, `metrics.py` |
| **Packaging** | multi-stage Dockerfile (separate `test` and `runtime` stages), non-root user, healthcheck, data volume, Compose file, CI job that builds the image and checks the running container | `Dockerfile`, `docker-compose.yml`, `.dockerignore`, `.github/workflows/ci.yml` |
| **Testing** | 112 tests: unit, API, SQL with hand-computed expectations, real HTTP receiver, real WebSocket, scheduler with a controllable clock | `tests/` |

## How to study it (for an interview)

You do not need every file. Learn it in this order:

**Core: understand these well**
1. *One request end to end* — `POST /api/v1/assets/{id}/prices` (see **Architecture** below): route → service → database → commit → events.
   Files: `api/routes/assets.py`, `services/prices.py`.
2. *Alerts* — why they fire on **crossing** and not on every price. Files: `services/alerts.py` (+ its tests).
3. *The SQL* — constraints in `models.py`, then `services/analytics.py`: what `LAG`, `ROW_NUMBER` and `SUM(CASE WHEN…)` do here.
4. *Layering* — services raise domain errors, `problems.py` maps them to HTTP; `factory.py` wires everything.

**Bonus: be able to explain each in one sentence**
`ETag`/`304` · `Idempotency-Key` · rate limiting (token bucket) · HMAC-signed webhooks · retry with backoff · circuit breaker ·
WebSocket fan-out · scheduler backoff · Prometheus `/metrics`.
Each one has its own small file and its own tests, so it can be studied on its own.

## Quickstart

Requires **Python 3.12, 3.13 or 3.14**. The test suite was run on all three (on Linux); the pinned dependencies also resolve to prebuilt wheels on Windows, so no compiler is needed.

```powershell
# Windows PowerShell, from the project folder
py -3.14 -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt

pytest                         # expect: 112 passed
Copy-Item .env.example .env    # then put your own SECRET_KEY in it (see the comment in the file)
python -m app.cli seed-demo    # demo assets with 60 days of history and alert rules
uvicorn app.main:app --no-access-log
```

```bash
# macOS / Linux
python3 -m venv venv && source venv/bin/activate
pip install -r requirements-dev.txt
pytest && cp .env.example .env && python -m app.cli seed-demo
uvicorn app.main:app --no-access-log
```

Open **http://localhost:8000**. The simulated assets start moving within seconds and the page updates live
(`● live` in the top-right corner). API documentation (Swagger UI) is at **/docs**.

If `seed-demo` was run, the console prints `Added: Demo: Tech Index (simulated), …`; running it again prints
`Demo data already present - nothing to add.`. The server logs `SECRET_KEY is the default value` until you set your own.

### Using the web UI
1. Click **🔑 Cheie API → Creează cheia mea** (works only until the first key exists; otherwise create one with
   `python -m app.cli create-key` and paste it in). Reading is public; creating/changing/deleting needs the key.
2. **Add** something to track: *Manual* (you type the price when you look at a shop) or *Simulat* (updates itself).
3. On each card: save a new price, add an alert ("below / above X"), open the history, download CSV, delete.
   Green **▼** means the price went down, red **▲** up; a 🎯 appears when an alert is met and a toast pops up
   the moment one fires.

### Using the API (PowerShell examples)
```powershell
$base = "http://localhost:8000"
$key  = python -m app.cli create-key                     # prints a key such as phk_...
$h    = @{ "X-API-Key" = $key }

$asset = Invoke-RestMethod -Method Post "$base/api/v1/assets" -Headers $h -ContentType application/json `
          -Body '{"name":"Laptop","initial_price":3500}'
Invoke-RestMethod -Method Post "$base/api/v1/alerts" -Headers $h -ContentType application/json `
          -Body ('{"asset_id":' + $asset.id + ',"direction":"below","threshold":3000}')
Invoke-RestMethod -Method Post "$base/api/v1/assets/$($asset.id)/prices" -Headers $h -ContentType application/json `
          -Body '{"price":2900}'          # the response lists "alerts_triggered"
Invoke-RestMethod "$base/api/v1/analytics/overview"
```
Everything is also usable interactively from **/docs**: press **Authorize**, paste the key once, then try any operation.

### Receiving webhooks
`POST /api/v1/webhooks` with `{"url": "https://your.server/hook", "events": ["alert.triggered"]}` returns a `secret`
**once**. Each delivery carries `X-PriceHawk-Timestamp` and `X-PriceHawk-Signature: sha256=<hex>` where the hex is
`HMAC_SHA256(secret, "<timestamp>.<raw body>")`. A receiver should recompute it, compare in constant time and reject
old timestamps:

```python
import hashlib, hmac, time

def is_valid(secret: str, timestamp: str, body: bytes, signature: str, tolerance=300) -> bool:
    expected = "sha256=" + hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return abs(time.time() - int(timestamp)) <= tolerance and hmac.compare_digest(expected, signature)
```
`POST /api/v1/webhooks/{id}/test` sends a signed `ping` and returns what happened (status, attempts, error);
`GET /api/v1/webhooks/{id}/deliveries` is the delivery log.

Prefer containers? Skip the virtual environment and see **Run with Docker** below.

### Troubleshooting
* `Activate.ps1` is blocked → `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`, then activate again.
* Port 8000 is busy → `uvicorn app.main:app --port 8001` (and open that port).
* Start from a clean slate → stop the server and delete `pricehawk.db`, `pricehawk.db-wal`, `pricehawk.db-shm`.
* The page says `○ deconectat` → the server is not running or the WebSocket is blocked; it reconnects by itself.
* A write answers `401` → no key, or a wrong one: see *Using the web UI*, step 1.

## Run with Docker

Needs Docker Desktop (Windows / macOS) or Docker Engine with the Compose plugin.

```powershell
Copy-Item .env.example .env       # put your own SECRET_KEY in it; Compose reads .env automatically
docker compose up --build         # builds the image, starts the API on http://localhost:8000
```

| Task | Command |
|---|---|
| run in the background | `docker compose up -d --build` |
| follow the logs | `docker compose logs -f api` |
| demo data | `docker compose exec api python -m app.cli seed-demo` |
| create an API key | `docker compose exec api python -m app.cli create-key` |
| run the tests inside a container | `docker compose --profile test run --rm tests` |
| is it healthy? | `docker compose ps` (the STATUS column says `healthy`) |
| stop, **keep** the data | `docker compose down` |
| stop and **delete** the database | `docker compose down -v` |

**How the image is built** (`Dockerfile`, three stages):
* `base` installs the runtime dependencies *before* copying the code, so editing code does not reinstall packages (Docker layer cache).
* `test` adds pytest and the tests: `docker build --target test -t pricehawk-test . && docker run --rm pricehawk-test`.
* `runtime` (the default, last stage) runs as a **non-root user** (uid 10001). The only writable place is `/data`, a named
  volume holding the SQLite file, so the database survives restarts and rebuilds. A `HEALTHCHECK` calls `/health`, which runs `SELECT 1`.
* The Python version is a build argument: `docker build --build-arg PYTHON_VERSION=3.13 .` (3.12, 3.13 and 3.14 are the tested versions).

**Things worth knowing**
* `.env` and `*.db` are listed in `.dockerignore`, so secrets and local data are never baked into an image.
* Compose forwards only `SECRET_KEY`, `LOG_LEVEL`, `SCHEDULER_ENABLED` and `RATE_LIMIT_PER_MINUTE` from `.env`; to pass more, add them under `environment:` in `docker-compose.yml`.
* The server listens on `0.0.0.0` inside the container (with `127.0.0.1` the published port would not be reachable) and runs **one** worker on purpose, because the rate limiter, WebSocket registry and event bus are in memory.
* Inside a container `127.0.0.1` is the container itself. To deliver a webhook to a receiver running on **your computer**, register
  `http://host.docker.internal:<port>/...` and make that receiver listen on `0.0.0.0`, not only on `127.0.0.1`.
* `.github/workflows/ci.yml` has a `docker` job that builds the image, runs the tests inside it, starts the container and waits for `healthy`.

## Architecture

```
 browser / client ──HTTP──▶ middleware: RequestContext → CORS → GZip → RateLimit → ConditionalGet(ETag)
        ▲  │                                   │
        │  └─WebSocket─▶ /ws/prices            ▼
        │                              routes (api/routes/*)  ── validate input (schemas.py, Pydantic v2)
        │                                   │ Depends(...)
        │                                   ▼
        │                      services/*  (business rules, SQLAlchemy + raw SQL)  ── raise domain errors
        │                                   │                                          (errors.py → problems.py)
        │              commit, THEN publish │
        │                                   ▼
        │                              EventBus (events.py)  ── Observer pattern
        │                          ┌────────┴─────────┐
        └──── ConnectionManager ◀──┘                  └──▶ WebhookDispatcher ──HTTP──▶ your server
              (realtime.py)                                  (HMAC, retry, circuit breaker)

 Scheduler (scheduler.py) ── polls due assets from PriceSource (sources.py) ──▶ same record_price() + events
```

**What happens on `POST /api/v1/assets/{id}/prices`:** the rate limiter spends a token → the API key is verified
(`deps.py`) → the body is validated → `Idempotency-Key` is checked → `prices.record_price` inserts the point, finds the
previous price, and evaluates alert rules by *crossing* logic, all in one transaction → commit → the resulting events
(`PriceRecorded`, `AlertTriggered`) are published → the WebSocket manager and the webhook dispatcher react
asynchronously → the client gets `201` with the change and any triggered alerts.

```
app/
├── factory.py        create_app(): wires settings, DB, middleware, routers, event subscribers, scheduler
├── main.py           `app = create_app()` for uvicorn
├── config.py         Settings (env / .env)            ├── db.py       engine + SQLite pragmas + view
├── models.py         tables and constraints           ├── schemas.py  API contract (Pydantic v2)
├── events.py         EventBus (Observer)              ├── resilience.py  CircuitBreaker, retry_async
├── sources.py        PriceSource protocol + simulator ├── scheduler.py   background polling, backoff
├── middleware.py     request id, rate limit, ETag     ├── problems.py    problem+json error handlers
├── metrics.py        Prometheus text format           ├── realtime.py    WebSocket fan-out
├── cli.py            create-key, seed-demo            ├── api/deps.py, api/routes/*   HTTP layer
├── services/         assets, prices, alerts, analytics (SQL), webhooks, auth, diagnostics, idempotency
└── static/index.html the web UI (no build step)
tests/                pytest suite (+ optional ui_check/ end-to-end browser-simulation script)
Dockerfile            multi-stage image: base -> test (pytest) -> runtime (non-root, healthcheck)
docker-compose.yml    `api` service + named volume for the SQLite file; `tests` profile
.dockerignore         keeps .env, *.db and caches out of the image
```

## API reference

`🔑` = needs the `X-API-Key` header (or `Authorization: Bearer <key>`). Reads are public.

| Method & path | Notes |
|---|---|
| `GET /` · `GET /docs` | web UI · Swagger UI |
| `GET /health` | `200 ok` / `503 degraded` (runs `SELECT 1`) |
| `GET /metrics` | Prometheus text: `http_requests_total{method,route,status}`, duration sum/count, gauges |
| `GET /api/v1/diagnostics/info` | scheduler status, sources, websocket clients |
| `GET /api/v1/diagnostics/errors` 🔑 | last errors (unhandled exceptions, failed polls) with `request_id` |
| `WS /ws/prices?asset_id=` | `{"type":"price.recorded"\|"alert.triggered","data":{…}}` |
| `POST /auth/keys` | open **only until the first key exists**, then needs a key · `GET /auth/keys` 🔑 · `DELETE /auth/keys/{id}` 🔑 (not the last one) |
| `POST /api/v1/assets` 🔑 | `201` + `Location`. `source`: `manual` or `simulator`; optional `initial_price` |
| `GET /api/v1/assets` | `limit` `offset` `source` `q`; `X-Total-Count`, `Link: <…>; rel="next"` |
| `GET·PATCH·DELETE /api/v1/assets/{id}` | `PATCH`/`DELETE` 🔑; delete cascades to prices and alerts |
| `POST /api/v1/assets/{id}/prices` 🔑 | optional `Idempotency-Key`; returns change %, `alerts_triggered` |
| `GET /api/v1/assets/{id}/prices` | `from` `to` `limit` `offset`; **`Accept: text/csv`** returns a CSV file |
| `POST /api/v1/assets/{id}/prices/import` 🔑 | body `text/csv` (`recorded_at,price`); reports bad rows and duplicates |
| `POST·GET /api/v1/alerts` · `DELETE /api/v1/alerts/{id}` | `POST`/`DELETE` 🔑; `direction` is `below` or `above` |
| `GET /api/v1/analytics/overview` | every asset: current/previous price, change, min/max, alert counts |
| `GET /api/v1/analytics/changes` | change between consecutive prices (`LAG`) |
| `GET /api/v1/analytics/volatility` | ups / downs / flats, average and extreme moves (conditional aggregation) |
| `GET /api/v1/analytics/summary` | min / max / avg per asset, read from the `v_asset_summary` view |
| `GET /api/v1/assets/{id}/ohlc?bucket=day\|hour` | open / high / low / close candles |
| `GET /api/v1/assets/{id}/moving-average?window=7` | simple moving average (window function) |
| `POST·GET·DELETE /api/v1/webhooks` 🔑 | `events`: `alert.triggered`, `price.recorded`; secret shown once |
| `GET /api/v1/webhooks/{id}/deliveries` 🔑 · `POST …/test` 🔑 | delivery log · send a signed ping now |

## Design decisions (and why)

- **App factory, no global state.** `create_app(settings)` builds an isolated app. Tests get their own temp database,
  and nothing is imported-and-configured as a side effect. Dependencies reach routes through `Depends`.
- **Services never import FastAPI.** They raise `NotFoundError`/`ConflictError`/…; one place (`problems.py`) turns those
  into HTTP. The business rules can be tested without HTTP and reused by the scheduler and the CLI.
- **Commit first, publish after.** `record_price` changes the DB and *returns* events; the caller commits and then
  publishes. Listeners never hear about data that was rolled back.
- **Synchronous state, asynchronous side effects.** An alert is evaluated inside the price transaction (consistent,
  testable). Telling WebSocket clients and webhooks is best-effort and cannot slow down or fail the write.
- **Alerts fire on *crossing*, not on every price beyond the threshold** (`services/alerts.py::crossed`). The alert
  re-arms itself when the price returns to the other side, so a price sitting under the threshold does not spam you.
- **Back-filled history is silent.** Importing or inserting old prices never triggers alerts or live events.
- **Integrity in the database.** Foreign keys (SQLite needs `PRAGMA foreign_keys=ON`, done in `db.py`), `UNIQUE
  (asset_id, recorded_at)`, `CHECK (price > 0)`. The unique constraint's index also serves "latest price of an asset".
- **SQL where the data is.** Analytics are single queries with window functions instead of loops in Python; all values
  are bound parameters; the only interpolated pieces (`bucket` format, window size) come from a whitelist / a validated int.
- **Idempotency has two layers.** An explicit lookup replays the stored response (`Idempotent-Replay: true`); the
  `UNIQUE(key, scope)` constraint catches two simultaneous requests with the same key.
- **ETag + 304, no-cache.** Clients revalidate cheaply; unchanged lists cost a header, not a body. ETags are weak
  because gzip changes the bytes.
- **Webhook signature covers the timestamp** (`"<ts>.<body>"`), so a captured request cannot be replayed later.
- **Retry only what can succeed later.** Network errors, `5xx` and `429` are retried with exponential backoff; other
  `4xx` are not. After repeated failures the **circuit breaker** stops calling that endpoint for a cool-down, then
  allows a single trial request (half-open).
- **Scheduler state lives in the database** (`next_poll_at`, `failure_count`), so a restart continues where it stopped.
  Failures back off as `refresh × 2^failures` (capped at 6 h) and are written to `error_logs`.
- **API keys are hashed with a server-side secret (HMAC-SHA256).** Keys are long random tokens, so a fast keyed hash is
  appropriate; for human passwords you would use argon2/bcrypt instead.
- **Errors are `application/problem+json`** with the request id, and unexpected exceptions never leak a stack trace to
  the client (the details go to `error_logs`, where support can find them by `request_id`).

## Configuration

Environment variables or a `.env` file (see `.env.example`):

| Variable | Default | Meaning |
|---|---|---|
| `SECRET_KEY` | `change-me-in-.env` | keys the hash of stored API keys. **Set your own.** |
| `DATABASE_URL` | `sqlite:///./pricehawk.db` | SQLAlchemy URL |
| `ENVIRONMENT` / `LOG_LEVEL` | `development` / `INFO` | shown in `/health` / logging level |
| `SCHEDULER_ENABLED` | `true` | poll automatic (simulated) assets in the background |
| `SCHEDULER_TICK_SECONDS` | `5` | how often the scheduler looks for due assets |
| `RATE_LIMIT_ENABLED` / `RATE_LIMIT_PER_MINUTE` | `true` / `600` | token bucket per API key or client IP |
| `HTTP_TIMEOUT_SECONDS` | `5` | timeout of outgoing HTTP (webhooks) and of a source fetch |
| `WEBHOOK_MAX_ATTEMPTS` / `WEBHOOK_BACKOFF_SECONDS` | `3` / `0.5` | retries and first backoff delay |
| `WEBHOOK_BREAKER_THRESHOLD` / `WEBHOOK_BREAKER_COOLDOWN_SECONDS` | `5` / `60` | circuit breaker |
| `MAX_IMPORT_ROWS` | `10000` | CSV import limit |
| `CORS_ORIGINS` | `[]` | JSON list, e.g. `["http://localhost:5173"]` |

## Testing

```powershell
pytest                    # 112 tests, ~15 s
```
* **SQL** expectations were computed by hand (e.g. the series 189.99 → 159.99 → 249.99 → 139.99 gives changes
  −15.7903 %, +56.2535 %, −44.0018 % and a 3-point average of 199.99, 183.323333).
* **Networking** tests use real sockets: a local HTTP server receives webhooks and the signature is verified with the
  secret; failures (`500`, `404`, unreachable port) check the attempt counts; the breaker test asserts the endpoint is
  *not* called again; WebSocket tests use a real session.
* **Time-dependent code** (circuit breaker, scheduler back-off, rate limiter) takes an injectable clock, so tests do not sleep.
* `tests/ui_check/` is an optional end-to-end script that starts the real server and drives the web page in a simulated
  browser (needs Node 18+ and `npm install jsdom` in that folder): `python tests/ui_check/run_ui_check.py`.

## Known limitations & next steps

* **One process.** The rate limiter, WebSocket registry, event bus and circuit breakers are in memory. Several workers
  would need Redis (or a broker) for shared state.
* **SQLite.** Fine for a single node. Moving to PostgreSQL needs the few SQLite-specific bits (`strftime` in the OHLC
  query) ported, and migrations (**Alembic**) instead of `create_all`.
* **Webhook targets are not restricted** (SSRF): acceptable for a self-hosted single-user tool; a multi-tenant service
  must block private address ranges. Webhook secrets are stored in clear (HMAC needs them); API keys are hashed.
* **Prices are floats.** Fine for tracking; accounting would use `Decimal` or integer minor units.
* **Simulated data is not market data.** A real feed (an official API) would be one more `PriceSource` class.
* **Behind a proxy** the rate limiter would see one client IP; honour `X-Forwarded-For` from a trusted proxy first.
* The UI is deliberately minimal and was verified in a simulated browser, not in every real one.
