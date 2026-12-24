"""Tests for the in-process sliding-window rate limiter."""
import pytest

from utils import rate_limit
from utils.rate_limit import (
    SlidingWindowRateLimiter,
    build_limiter_from_env,
)


class FakeClock:
    def __init__(self, now=0.0):
        self.now = now

    def __call__(self):
        return self.now


def _limiter(max_requests=2, window=30.0):
    clock = FakeClock()
    return SlidingWindowRateLimiter(max_requests, window, clock=clock), clock


def test_allows_requests_up_to_limit_then_blocks_with_retry_after():
    limiter, clock = _limiter(max_requests=2, window=30.0)
    assert limiter.check("a").allowed is True
    clock.now = 10.0
    assert limiter.check("a").allowed is True

    decision = limiter.check("a")
    assert decision.allowed is False
    assert decision.retry_after == 20  # oldest hit at t=0 expires at t=30

    # Requests still in the same window stay blocked; blocked attempts do not extend it.
    clock.now = 29.5
    assert limiter.check("a") == rate_limit.RateLimitDecision(False, 1)


def test_allows_again_after_oldest_hit_leaves_window():
    limiter, clock = _limiter(max_requests=2, window=30.0)
    limiter.check("a")
    clock.now = 10.0
    limiter.check("a")

    clock.now = 30.0
    assert limiter.check("a").allowed is True
    clock.now = 39.0
    decision = limiter.check("a")
    assert decision.allowed is False
    assert decision.retry_after == 1


def test_limit_of_one_returns_full_window_retry_after():
    limiter, clock = _limiter(max_requests=1, window=60.0)
    assert limiter.check("token").allowed is True
    decision = limiter.check("token")
    assert (decision.allowed, decision.retry_after) == (False, 60)


def test_keys_are_isolated():
    limiter, clock = _limiter(max_requests=1, window=30.0)
    assert limiter.check("a").allowed is True
    assert limiter.check("a").allowed is False
    assert limiter.check("b").allowed is True


def test_stale_buckets_are_swept_when_threshold_exceeded(monkeypatch):
    monkeypatch.setattr(rate_limit, "_SWEEP_THRESHOLD", 2)
    limiter, clock = _limiter(max_requests=5, window=10.0)
    limiter.check("old")
    clock.now = 11.0
    limiter.check("k1")
    limiter.check("k2")
    limiter.check("k3")  # triggers sweep, drops the stale "old" bucket

    assert "old" not in limiter._hits
    assert set(limiter._hits) == {"k1", "k2", "k3"}


@pytest.mark.parametrize("max_requests,window", [(0, 10), (-1, 10), (1, 0), (1, -5)])
def test_invalid_configuration_is_rejected(max_requests, window):
    with pytest.raises(ValueError):
        SlidingWindowRateLimiter(max_requests=max_requests, window_seconds=window)


def test_build_limiter_from_env_reads_values(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_MAX_REQUESTS", "3")
    monkeypatch.setenv("RATE_LIMIT_WINDOW_SECONDS", "12.5")
    limiter = build_limiter_from_env()
    assert limiter.max_requests == 3
    assert limiter.window_seconds == 12.5


@pytest.mark.parametrize(
    "max_requests,window,expected_max,expected_window",
    [
        (None, None, 10, 60.0),
        ("abc", "xyz", 10, 60.0),
        ("0", "-1", 10, 60.0),
        (" 4 ", " 2.5 ", 4, 2.5),
    ],
)
def test_build_limiter_from_env_falls_back_on_invalid_values(
    monkeypatch, max_requests, window, expected_max, expected_window
):
    if max_requests is None:
        monkeypatch.delenv("RATE_LIMIT_MAX_REQUESTS", raising=False)
        monkeypatch.delenv("RATE_LIMIT_WINDOW_SECONDS", raising=False)
    else:
        monkeypatch.setenv("RATE_LIMIT_MAX_REQUESTS", max_requests)
        monkeypatch.setenv("RATE_LIMIT_WINDOW_SECONDS", window)
    limiter = build_limiter_from_env()
    assert limiter.max_requests == expected_max
    assert limiter.window_seconds == expected_window
