"""Reliability hooks for the frozen gateway; measurements and tradeoffs in REPORT.md."""
from __future__ import annotations

import random
import threading
import time

# --------------------------------------------------------------------------
# Tunables. The lab reads these; justify each value in REPORT.md.
# --------------------------------------------------------------------------
CONFIG = {
    "primary_model": "main-large",
    "fallback_model": "fallback-small",
    "max_attempts": 2,               # total tries per model
    "request_timeout_s": 1.0,        # socket-operation timeout, not a total deadline
    "max_inflight": 12,
    "tenant_rate_per_s": 9.0,
    "tenant_burst": 16,
    "breaker_failure_threshold": 5,  # consecutive failures that open the breaker (B)
    "breaker_reset_s": 2.0,          # how long the breaker stays open (B)
}


# --------------------------------------------------------------------------
# B1 · Retry with backoff
# --------------------------------------------------------------------------
def backoff_delay(attempt: int, retry_after_s: float | None, rng: random.Random) -> float:
    """Seconds to wait before retry number `attempt` (1 = first retry).

    `retry_after_s` is the provider's `retry-after` header when it sent a 429,
    else None. Ordinary jitter is capped; an explicit provider minimum wins.
    The retry classifier declines 429 rather than retrying before that minimum.
    """
    # Never shorten a provider's minimum wait. The caller may choose not to retry 429.
    delay = rng.uniform(0.0, min(0.12, 0.025 * 2 ** min(max(attempt - 1, 0), 10)))
    return max(delay, retry_after_s or 0.0)


def is_retryable(status: int) -> bool:
    """Retry transient failures for this mock chat operation, never auth/input errors."""
    # 429 has a shared per-key quota: retry/fallback cannot create more quota.
    return status in (408, 500, 502, 503, 504)


# --------------------------------------------------------------------------
# B2 · Circuit breaker (one instance per model)
# --------------------------------------------------------------------------
class CircuitBreaker:
    """Thread-safe breaker; stale in-flight results cannot undo a newer trip."""

    def __init__(self, failure_threshold: int, reset_s: float):
        if failure_threshold < 1 or reset_s <= 0:
            raise ValueError("breaker threshold and reset must be positive")
        self.failure_threshold = failure_threshold
        self.reset_s = reset_s
        self.state = "closed"
        self.failures = 0
        self.opened_at = 0.0
        self.generation = 0
        self.lock = threading.Lock()
        self.local = threading.local()

    def allow(self) -> bool:
        with self.lock:
            if self.state == "open":
                if now() - self.opened_at < self.reset_s:
                    return False
                self.state = "half-open"
            elif self.state == "half-open":
                return False
            self.local.generation = self.generation
            return True

    def record(self, success: bool) -> None:
        with self.lock:
            if getattr(self.local, "generation", None) != self.generation:
                return
            if success:
                self.failures = 0
                if self.state == "half-open":
                    self.state = "closed"
                    self.generation += 1
            else:
                self.failures += 1
                if self.state == "half-open" or self.failures >= self.failure_threshold:
                    self.state = "open"
                    self.opened_at = now()
                    self.generation += 1


# --------------------------------------------------------------------------
# C1 · Per-tenant token bucket
# --------------------------------------------------------------------------
class TokenBucket:
    """Atomic refill and admission for one tenant, using a monotonic clock."""

    def __init__(self, rate_per_s: float, burst: int):
        if rate_per_s <= 0 or burst < 1:
            raise ValueError("bucket rate and burst must be positive")
        self.rate_per_s = rate_per_s
        self.burst = burst
        self.lock = threading.Lock()
        self.tokens = float(burst)
        self.updated_at = now()

    def allow(self) -> bool:
        with self.lock:
            current = now()
            self.tokens = min(self.burst, self.tokens + max(0.0, current - self.updated_at) * self.rate_per_s)
            self.updated_at = current
            if self.tokens < 1:
                return False
            self.tokens -= 1
            return True


# --------------------------------------------------------------------------
# C2 · Admission control / load shedding
# --------------------------------------------------------------------------
def should_shed(inflight: int, recent_p95_ttft_ms: float | None) -> bool:
    """Called before a request is admitted. Return True to answer 503 now
    (fast failure) instead of queueing a request that will miss the SLO anyway.
    `inflight` = requests currently inside the gateway; `recent_p95_ttft_ms` =
    p95 TTFT of the last ~50 completed requests (None until enough data).
    A fixed concurrency cap keeps a stale p95 from latching admission closed.
    The frozen gateway reads/increments inflight separately, so this is a soft cap.
    """
    return inflight >= CONFIG["max_inflight"]


def now() -> float:
    return time.monotonic()
