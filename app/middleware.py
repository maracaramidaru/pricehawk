"""
HTTP policy, outermost first:  RequestContext -> CORS -> GZip -> RateLimit -> ConditionalGet -> routes
  * RequestContext: request id, timing header, access log, metrics, and the safety net for unhandled errors
  * RateLimit:      token bucket per API key / client IP; 429 + Retry-After
  * ConditionalGet: ETag + If-None-Match -> 304 Not Modified, so unchanged data is not re-sent
"""
import asyncio
import hashlib
import logging
import math
import re
import time
import uuid
from typing import Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from app.problems import persist_error, problem_response

logger = logging.getLogger("pricehawk.http")
_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class RequestContextMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        incoming = request.headers.get("x-request-id", "")
        request_id = incoming if _REQUEST_ID.match(incoming) else uuid.uuid4().hex
        request.state.request_id = request_id
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception as exc:
            logger.exception("unhandled error request_id=%s", request_id)
            await asyncio.to_thread(persist_error, request, 500, f"{type(exc).__name__}: {exc}")
            response = problem_response(
                request, 500, "Internal Server Error",
                "Unexpected error. Quote the request_id when you report it.",
            )
        elapsed = time.perf_counter() - started
        response.headers["X-Request-ID"] = request_id
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers["X-Process-Time-ms"] = f"{elapsed * 1000:.1f}"
        route = request.scope.get("route")
        template = getattr(route, "path", None) or "unmatched"
        request.app.state.metrics.observe(request.method, template, response.status_code, elapsed)
        logger.info("%s %s -> %s %.1fms rid=%s", request.method, request.url.path, response.status_code, elapsed * 1000, request_id)
        return response


class RateLimiter:
    """Token bucket: holds up to `per_minute` tokens, refilled continuously; every request costs one token."""

    def __init__(self, per_minute: int, clock: Callable[[], float] = time.monotonic):
        self.capacity = float(per_minute)
        self.rate = per_minute / 60.0
        self._clock = clock
        self._buckets: dict[str, tuple[float, float]] = {}

    def check(self, key: str) -> tuple[bool, int, float]:
        """Returns (allowed, tokens_left, seconds_until_next_token)."""
        now = self._clock()
        tokens, last = self._buckets.get(key, (self.capacity, now))
        tokens = min(self.capacity, tokens + (now - last) * self.rate)
        if len(self._buckets) > 10_000:
            self._buckets = {k: v for k, v in self._buckets.items() if now - v[1] < 600}
        if tokens >= 1:
            self._buckets[key] = (tokens - 1, now)
            return True, int(tokens - 1), 0.0
        self._buckets[key] = (tokens, now)
        return False, 0, (1 - tokens) / self.rate


class RateLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        limiter: RateLimiter | None = getattr(request.app.state, "rate_limiter", None)
        path = request.url.path
        if limiter is None or not (path.startswith("/api/") or path.startswith("/auth/")):
            return await call_next(request)
        key = request.headers.get("x-api-key") or (request.client.host if request.client else "unknown")
        allowed, remaining, wait = limiter.check(key)
        limit_headers = {"X-RateLimit-Limit": str(int(limiter.capacity)), "X-RateLimit-Remaining": str(remaining)}
        if not allowed:
            retry_after = max(1, math.ceil(wait))
            return problem_response(
                request, 429, "Too Many Requests", f"Rate limit exceeded. Retry in {retry_after}s.",
                {**limit_headers, "Retry-After": str(retry_after)},
            )
        response = await call_next(request)
        response.headers.update(limit_headers)
        return response


class ConditionalGetMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        if request.method != "GET" or response.status_code != 200 or not request.url.path.startswith("/api/"):
            return response
        content_type = response.headers.get("content-type", "")
        if not (content_type.startswith("application/json") or content_type.startswith("text/csv")):
            return response
        body = b"".join([chunk async for chunk in response.body_iterator])
        etag = 'W/"' + hashlib.sha256(body).hexdigest()[:20] + '"'
        headers = {k: v for k, v in response.headers.items() if k.lower() not in ("content-length", "etag")}
        headers.update({"ETag": etag, "Cache-Control": "no-cache", "Vary": "Accept"})
        candidates = [c.strip() for c in request.headers.get("if-none-match", "").split(",") if c.strip()]
        if "*" in candidates or etag in candidates:
            keep = {k: v for k, v in headers.items() if k.lower() in ("etag", "cache-control", "vary", "x-ratelimit-limit", "x-ratelimit-remaining")}
            return Response(status_code=304, headers=keep)
        return Response(content=body, status_code=200, headers=headers)
