# RateHawk

RateHawk shows real exchange rates (EUR/RON, USD/RON, ...) with a year of history, a currency converter and a bar that
says whether today's rate is high or low compared with the last 90 days. It can also call a URL, with a signed webhook,
when a rate crosses a threshold.

**Live demo:** https://pricehawk-demo.onrender.com/ · API docs: https://pricehawk-demo.onrender.com/docs

The demo runs on a free plan: it sleeps after about 15 minutes without visitors, so the first load can take a minute, and
its data is reloaded from [Frankfurter](https://frankfurter.dev) (the source of every rate) when it restarts.

This is a portfolio project, built with AI assistance (Claude).

## What it does

- **Shows what a visitor cares about.** A converter ("500 EUR = 2,600 RON; 30 days ago it would have been 2,580"),
  a bar showing where today's rate sits among the last 90 days (calculated in SQL, not advice), and a personal
  threshold: set "tell me when EUR/RON goes above 5.10" and the page checks the stored days at every visit.
- **Visitors read, the owner decides.** The public page is read-only. With the owner's API key (kept in the browser,
  never in the page) the owner chooses which pairs are tracked and gets the developer tools: server-side alerts,
  webhooks and the list of received events.
- **Tracks real exchange rates** (EUR/RON, USD/RON, ...) from a public API. It checks every hour, keeps each day's rate
  once, and can load up to a year of history so charts and statistics have something to show from day one.
- **Alerts on crossing, not on every value.** "Tell me when EUR/RON goes above 5.10" fires once when the rate crosses
  5.10, and re-arms when it falls back, instead of repeating for every value above the line.
- **Pushes events out**: live to the browser over WebSocket, and to any URL you register as a webhook, signed with
  HMAC-SHA256 so the receiver can check who sent it. The app also receives its own alerts at `/hooks/receive`, verifies
  the signature and lists them in the page, so the whole path is visible: new rate, alert, signed webhook, receiver.
- **Keeps working when other systems don't.** Webhook deliveries retry with backoff and stop calling a dead endpoint
  for a while (circuit breaker). The exchange-rate source has a timeout and a circuit breaker of its own, and checks
  every number it receives before storing it.
- **Answers questions with SQL**: where today's rate sits in a window (counted in the database), changes between
  consecutive days, moving averages, a min/max/average view.

## Try it

Reading is public, so these work against the live demo as they are:

```bash
curl https://pricehawk-demo.onrender.com/health
curl https://pricehawk-demo.onrender.com/api/v1/analytics/overview
curl "https://pricehawk-demo.onrender.com/api/v1/convert?from=EUR&to=RON&amount=500"
```

Writing (tracking a pair, creating alerts and webhooks) needs an API key in an `X-API-Key` header. Run it yourself to get one.

### Run it locally with Docker

```bash
cp .env.example .env            # Windows PowerShell: Copy-Item .env.example .env
# put your own SECRET_KEY in .env (the comment in the file shows how)
docker compose up --build
```

Open http://localhost:8000. To get a key and a year of real rates:

```bash
docker compose exec api python -m app.cli create-key
docker compose exec api python -m app.cli backfill-fx --pair EUR/RON --pair USD/RON   # needs internet
```

### Run it without Docker (Python 3.12+)

```bash
python -m venv venv
source venv/bin/activate        # Windows PowerShell: .\venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
pytest
cp .env.example .env
python -m app.cli create-key
python -m app.cli backfill-fx --pair EUR/RON --pair USD/RON   # needs internet
uvicorn app.main:app --no-access-log
```

## How it fits together

```
 browser / API client ──HTTP──▶ middleware (request id, rate limit, ETag) ──▶ routes ──▶ services ──▶ database
        ▲                                                                                    │
        │                                                                          commit, then publish
        └──── WebSocket ◀──── event bus ────▶ webhook sender ──signed HTTP──▶ your server
                                                                                  
 scheduler ──▶ rate source (Frankfurter) ──▶ the same "record a rate" code path
```

- `app/services/receiver.py` is the receiving end of our own webhooks: nothing is stored unless the signature and timestamp check out.
- `app/services/` holds the rules (what an alert is, how a rate is recorded); it knows nothing about HTTP.
- `app/api/` is the thin HTTP layer; `app/problems.py` turns domain errors into standard `problem+json` responses.
- `app/sources.py` has the Frankfurter source; another provider would be one class plus tests.
- `app/scheduler.py` decides what is due from the database, so a restart picks up where it left off.

## Design decisions

- **Commit first, announce after.** A rate is saved and committed before any event is published, so a WebSocket client
  or a webhook receiver never hears about something that was rolled back.
- **A daily rate asked for twice is not an error.** Rates carry the date they were published, not "now". Asking again
  the same day, or on a weekend when Friday's rate comes back, produces the same timestamp; the database refuses the
  duplicate (`UNIQUE(asset_id, recorded_at)`) and the scheduler treats that as "nothing new".
- **Webhooks can't be used to attack the server's own network.** URLs are resolved and refused if any address is
  private, loopback, link-local or similar (including tricks like `::ffff:127.0.0.1` or `2130706433`). The check is
  repeated at every delivery, because a hostname can change what it points to after registration.
- **Signatures cover the timestamp.** The signed text is `"<timestamp>.<body>"`, so a captured request can't be
  replayed later.
- **API keys are stored as keyed hashes** and shown once. In production the first key comes from an environment
  variable; the open "create the first key" endpoint is closed.
- **Retry only what can succeed later.** Network errors, `5xx` and `429` are retried; other `4xx` are not.

## Testing

```bash
pytest
```

The tests use no internet: webhook receivers are real servers on local ports, the exchange-rate API is replaced by a
fake HTTP transport, and code that depends on time takes a clock that the test controls. I checked that the important
tests fail when the thing they protect is removed (for example, turning off the private-address check makes the
webhook tests fail).

## Known limits

Things I know about and have not done:

- **One source.** Only Frankfurter is wired in. The code is built so another provider is one class, but I have not added one.
- **One process.** The rate limiter, WebSocket list and event bus live in memory. Several workers would need Redis or a
  message broker.
- **SQLite, and no migrations.** Fine for one node. PostgreSQL would need a few queries ported (`strftime`). Tables are
  created with `create_all`, so a change to the schema means starting from a fresh database; Alembic would fix that.
- **No user accounts.** There is one shared set of data; reads are public and writes need a key. API keys have no
  expiry or scopes. A visitor's personal threshold lives only in their browser: it is not synced between devices and
  nothing is sent while the page is closed (rates are daily, so it checks the stored days when the page is opened).
  Server-side alerts and webhooks are for the owner and for other systems, not for visitors.
- **`overview` reads the whole rate history.** Fine for a few pairs. Reading only the latest two rates through the index
  would be cheaper; I have not changed it.
- **Rates are floats.** Fine for tracking; money in an accounting system should use `Decimal` or integer cents.
- **Webhook secrets are stored in plain text** in the database (HMAC needs the secret), unlike API keys.
- **The rate limiter counts per client address.** Behind a proxy all visitors share one bucket; trusting `X-Forwarded-For`
  safely needs a known proxy.
- **DNS rebinding window.** A webhook address is checked right before delivery, but the HTTP client resolves the name again
  when it connects. Connecting to the checked IP would close that gap.
- **The free demo** sleeps and resets, as described at the top.

Exchange rates: [Frankfurter](https://frankfurter.dev).

The repository is called `pricehawk` because the project started as a price tracker; that first version is tagged `v1-price-tracker`.
