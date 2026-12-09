# Security notes

This document says what RateHawk defends against, how that is verified, and what it does **not** cover.
Every protection below has an automated test in `tests/test_security.py` (run `pytest`).

## What is protected

| Threat | Defence | Where |
|---|---|---|
| Anyone becoming admin by calling the open "first key" endpoint on a fresh server | In production `POST /auth/keys` without a key is disabled; the first key comes from `BOOTSTRAP_API_KEY` | `routes/auth.py`, `factory.py` |
| Weak or default signing secret in production | The app refuses to start unless `SECRET_KEY` has at least 32 characters | `factory.py` |
| Stolen database revealing API keys | Keys are stored as HMAC-SHA256 hashes (keyed with `SECRET_KEY`); the raw key is shown once | `services/auth.py` |
| SSRF: making the server call `localhost`, private networks or the cloud metadata service (`169.254.169.254`) through a webhook URL | Host names are resolved and every address must be public; checked at registration **and** on every delivery; redirects are not followed; credentials inside URLs are refused; HTTPS required in production | `netsafety.py`, `services/webhooks.py`, `factory.py` |
| Forged or replayed webhook deliveries | HMAC-SHA256 signature over `"<timestamp>.<body>"`, receivers reject timestamps older than 5 minutes | `services/webhooks.py` |
| Abuse of the API | Token-bucket rate limit per key / IP, `429` with `Retry-After` | `middleware.py` |
| SQL injection | Only bound parameters; SQL text is never built from user input | `services/analytics.py` |
| XSS in the web UI | Values are inserted with `textContent`, never as HTML | `static/index.html` |
| Container takeover impact | Runs as a non-root user; only `/data` is writable | `Dockerfile` |

## Known limitations (not covered yet)

- **No user accounts.** Every API key can read and change all data (single-tenant). Reads are public by design.
- **DNS rebinding window.** The address is checked right before delivery, but the HTTP client resolves the name again
  when it connects. A very fast DNS change in between is not prevented (the fix is to connect to the checked IP).
- **Outgoing proxy.** If `HTTP_PROXY`/`HTTPS_PROXY` is set, the proxy resolves the name, not this process.
- **Webhook secrets are stored in clear text** in the database (they must be readable to sign requests); encrypting them
  at rest is a planned step.
- **Rate limiting behind a proxy.** Without trusted `X-Forwarded-For` handling, all visitors behind one proxy share a bucket.
- **Single process.** Rate limiter, WebSocket registry, event bus and circuit breakers live in memory: run one worker.
- **API keys do not expire** and have no scopes.
- **Prices are floats**, not exact decimals.
- **TLS** is terminated by the hosting platform or a reverse proxy, not by the app.

Found a problem? Open an issue or email the repository owner.
