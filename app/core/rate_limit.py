"""Rate limiting and client-identity resolution.

Two limits protect the API:

* **General traffic** — ``rate_limit_requests`` per ``rate_limit_window_seconds`` per client IP,
  enforced by :class:`RateLimitMiddleware` before routing. Health probes are exempt so an
  orchestrator can never be locked out of a restart decision.
* **Authentication attempts** — failed logins are counted per ``(IP, email)`` and successful
  logins clear the counter, so one office NAT cannot burn another user's budget. Registration is
  counted per IP.

Counters live in Redis when ``CLOUDDOC_REDIS_URL`` is configured, so every worker and replica
shares one window. If Redis is unavailable the limiter falls back to per-process memory and logs
the degradation rather than taking the API down; limits are then approximate until Redis returns.
Without a Redis URL, memory remains the only backend. See ``docs/security.md`` §6.
"""

from __future__ import annotations

import ipaddress
import logging
import math
import threading
import time
import uuid
from collections import deque
from typing import Protocol

from redis import Redis
from redis.exceptions import RedisError
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.core.config import Settings
from app.core.errors import error_payload

logger = logging.getLogger(__name__)

_EXEMPT_PATHS = frozenset({"/healthz", "/readyz"})
_MAX_TRACKED_KEYS = 50_000
_WARNING_INTERVAL_SECONDS = 60.0


def client_ip(request: Request, *, trust_forwarded_for: bool) -> str:
    """Resolve the rate-limit identity of a request.

    ``X-Forwarded-For`` is only trusted when explicitly enabled, because any client can set that
    header and otherwise choose its own bucket.
    """

    host = request.client.host if request.client else "unknown"
    if trust_forwarded_for:
        candidate = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        try:
            return str(ipaddress.ip_address(candidate))
        except ValueError:
            return host
    return host


class Limiter(Protocol):
    def retry_after(self, key: str) -> int | None: ...

    def record(self, key: str) -> None: ...

    def hit(self, key: str) -> int | None: ...

    def reset(self, key: str) -> None: ...


class SlidingWindowLimiter:
    """Per-process sliding window counter, safe for cross-thread use."""

    def __init__(self, *, limit: int, window_seconds: int) -> None:
        if limit < 1 or window_seconds < 1:
            raise ValueError("limit and window_seconds must be positive")
        self._limit = limit
        self._window = float(window_seconds)
        self._events: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    @property
    def limit(self) -> int:
        return self._limit

    @property
    def window_seconds(self) -> float:
        return self._window

    def retry_after(self, key: str) -> int | None:
        """Seconds to wait if ``key`` is already at its limit, otherwise ``None``."""

        with self._lock:
            now = time.monotonic()
            events = self._prune(key, now)
            if events is None or len(events) < self._limit:
                return None
            return self._retry_after(events, now)

    def record(self, key: str) -> None:
        """Count one event (a failed login or a registration)."""

        with self._lock:
            self._append(key)

    def hit(self, key: str) -> int | None:
        """Count one request; return ``retry_after`` once the limit is exceeded."""

        with self._lock:
            events = self._append(key)
            if len(events) > self._limit:
                return self._retry_after(events, time.monotonic())
            return None

    def reset(self, key: str) -> None:
        with self._lock:
            self._events.pop(key, None)

    def _append(self, key: str) -> deque[float]:
        now = time.monotonic()
        if len(self._events) >= _MAX_TRACKED_KEYS:
            self._sweep(now)
        events = self._prune(key, now)
        if events is None:
            events = self._events[key] = deque()
        events.append(now)
        return events

    def _retry_after(self, events: deque[float], now: float) -> int:
        return max(1, math.ceil(events[0] + self._window - now))

    def _prune(self, key: str, now: float) -> deque[float] | None:
        events = self._events.get(key)
        if events is None:
            return None
        cutoff = now - self._window
        while events and events[0] <= cutoff:
            events.popleft()
        if not events:
            del self._events[key]
            return None
        return events

    def _sweep(self, now: float) -> None:
        cutoff = now - self._window
        stale = [key for key, events in self._events.items() if not events or events[-1] <= cutoff]
        for key in stale:
            del self._events[key]


class RedisSlidingWindowLimiter:
    """Sliding window stored in a Redis sorted set, shared by every process.

    Each request is a member scored by its wall-clock timestamp. A MULTI/EXEC pipeline prunes
    expired members, inserts the new one, counts and refreshes the key TTL atomically, so two
    workers cannot both see a stale count.
    """

    def __init__(
        self,
        client: Redis,
        *,
        limit: int,
        window_seconds: int,
        prefix: str = "clouddoc:ratelimit",
        clock=time.time,
    ) -> None:
        if limit < 1 or window_seconds < 1:
            raise ValueError("limit and window_seconds must be positive")
        self._client = client
        self._limit = limit
        self._window = float(window_seconds)
        self._prefix = prefix.rstrip(":")
        self._clock = clock

    def retry_after(self, key: str) -> int | None:
        now = self._clock()
        redis_key = self._key(key)
        self._client.zremrangebyscore(redis_key, "-inf", now - self._window)
        count = int(self._client.zcard(redis_key))
        if count < self._limit:
            return None
        return self._retry_from_oldest(redis_key, now)

    def record(self, key: str) -> None:
        now = self._clock()
        redis_key = self._key(key)
        pipe = self._client.pipeline(transaction=True)
        pipe.zremrangebyscore(redis_key, "-inf", now - self._window)
        pipe.zadd(redis_key, {self._member(now): now})
        pipe.expire(redis_key, int(self._window) + 1)
        pipe.execute()

    def hit(self, key: str) -> int | None:
        now = self._clock()
        redis_key = self._key(key)
        member = self._member(now)
        pipe = self._client.pipeline(transaction=True)
        pipe.zremrangebyscore(redis_key, "-inf", now - self._window)
        pipe.zadd(redis_key, {member: now})
        pipe.zcard(redis_key)
        pipe.expire(redis_key, int(self._window) + 1)
        results = pipe.execute()
        if int(results[2]) <= self._limit:
            return None
        # Do not count the rejected request itself.
        self._client.zrem(redis_key, member)
        return self._retry_from_oldest(redis_key, now)

    def reset(self, key: str) -> None:
        self._client.delete(self._key(key))

    def close(self) -> None:
        self._client.close()

    def _key(self, key: str) -> str:
        return f"{self._prefix}:{key}"

    def _member(self, now: float) -> str:
        return f"{now:.6f}:{uuid.uuid4().hex}"

    def _retry_from_oldest(self, redis_key: str, now: float) -> int:
        oldest = self._client.zrange(redis_key, 0, 0, withscores=True)
        if not oldest:
            return 1
        return max(1, math.ceil(float(oldest[0][1]) + self._window - now))


class ResilientLimiter:
    """Redis-first limiter that degrades to a per-process window during an outage."""

    def __init__(self, primary: RedisSlidingWindowLimiter, fallback: SlidingWindowLimiter) -> None:
        self._primary = primary
        self._fallback = fallback
        self._last_warning = 0.0

    def retry_after(self, key: str) -> int | None:
        return self._run("retry_after", key)

    def record(self, key: str) -> None:
        self._run("record", key)

    def hit(self, key: str) -> int | None:
        return self._run("hit", key)

    def reset(self, key: str) -> None:
        self._run("reset", key)

    def close(self) -> None:
        self._primary.close()

    def _run(self, method: str, key: str):
        try:
            return getattr(self._primary, method)(key)
        except (RedisError, OSError) as exc:
            now = time.monotonic()
            if now - self._last_warning >= _WARNING_INTERVAL_SECONDS:
                self._last_warning = now
                logger.warning(
                    "Redis rate limiter unavailable; falling back to per-process counters: %s",
                    exc,
                )
            return getattr(self._fallback, method)(key)


def build_limiter(
    settings: Settings,
    *,
    limit: int,
    window_seconds: int,
    namespace: str,
) -> Limiter:
    """Use Redis when configured; otherwise keep counters in this process."""

    fallback = SlidingWindowLimiter(limit=limit, window_seconds=window_seconds)
    if not settings.redis_url:
        return fallback

    client: Redis = Redis.from_url(
        settings.redis_url,
        decode_responses=True,
        socket_timeout=0.25,
        socket_connect_timeout=0.25,
        health_check_interval=30,
    )
    primary = RedisSlidingWindowLimiter(
        client,
        limit=limit,
        window_seconds=window_seconds,
        prefix=f"{settings.rate_limit_redis_prefix}:{namespace}",
    )
    return ResilientLimiter(primary, fallback)


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Reject a burst with the standard error envelope and a ``Retry-After`` header."""

    def __init__(
        self,
        app,
        *,
        settings: Settings,
        limiter: Limiter,
    ) -> None:
        super().__init__(app)
        self._settings = settings
        self._limiter = limiter

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        if (
            not self._settings.rate_limit_enabled
            or request.method == "OPTIONS"
            or request.url.path in _EXEMPT_PATHS
        ):
            return await call_next(request)

        key = client_ip(request, trust_forwarded_for=self._settings.trust_forwarded_for)
        # The limiter may talk to Redis; keep that I/O off the event loop.
        retry_after = await run_in_threadpool(self._limiter.hit, key)
        if retry_after is not None:
            return JSONResponse(
                status_code=429,
                content=error_payload(
                    request,
                    "RATE_LIMITED",
                    "Too many requests; retry later.",
                    details={"retry_after": retry_after},
                ),
                headers={"Retry-After": str(retry_after)},
            )
        return await call_next(request)
