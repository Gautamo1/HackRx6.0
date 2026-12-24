"""Small in-process sliding-window rate limiter.

The original API blocked each request with ``asyncio.sleep`` to enforce a
global 30 second cooldown (and even padded the response to 30 seconds). This
limiter rejects excess requests immediately with a retry delay so the route
can return HTTP 429 + ``Retry-After`` instead of holding worker slots.

Pure standard-library code with an injectable clock so it is unit-testable.
"""
from __future__ import annotations

import math
import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, Deque, Dict

DEFAULT_MAX_REQUESTS = 10
DEFAULT_WINDOW_SECONDS = 60.0
_SWEEP_THRESHOLD = 1024


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    retry_after: int = 0


class SlidingWindowRateLimiter:
    """Allow at most ``max_requests`` per ``window_seconds`` for each key."""

    def __init__(
        self,
        max_requests: int = DEFAULT_MAX_REQUESTS,
        window_seconds: float = DEFAULT_WINDOW_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_requests < 1:
            raise ValueError("max_requests must be at least 1")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be positive")
        self.max_requests = int(max_requests)
        self.window_seconds = float(window_seconds)
        self._clock = clock
        self._hits: Dict[str, Deque[float]] = {}
        self._lock = threading.Lock()

    def check(self, key: str) -> RateLimitDecision:
        """Record a request for ``key`` if allowed; otherwise return a delay."""
        now = self._clock()
        cutoff = now - self.window_seconds
        with self._lock:
            bucket = self._hits.get(key)
            if bucket is None:
                bucket = deque()
                self._hits[key] = bucket
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= self.max_requests:
                oldest = bucket[0]
                retry_after = max(1, math.ceil(self.window_seconds - (now - oldest)))
                return RateLimitDecision(False, retry_after)

            bucket.append(now)
            if len(self._hits) > _SWEEP_THRESHOLD:
                self._sweep(cutoff)
            return RateLimitDecision(True, 0)

    def _sweep(self, cutoff: float) -> None:
        """Drop buckets with no hits inside the window (caller holds the lock)."""
        stale = []
        for key, bucket in self._hits.items():
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if not bucket:
                stale.append(key)
        for key in stale:
            del self._hits[key]


def _env_number(name: str, default, cast):
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = cast(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def build_limiter_from_env() -> SlidingWindowRateLimiter:
    """Build a limiter from ``RATE_LIMIT_MAX_REQUESTS`` / ``RATE_LIMIT_WINDOW_SECONDS``."""
    max_requests = _env_number("RATE_LIMIT_MAX_REQUESTS", DEFAULT_MAX_REQUESTS, int)
    window_seconds = _env_number(
        "RATE_LIMIT_WINDOW_SECONDS", DEFAULT_WINDOW_SECONDS, float
    )
    return SlidingWindowRateLimiter(max_requests=max_requests, window_seconds=window_seconds)
