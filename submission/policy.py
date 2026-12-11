"""Gateway reliability policy — THIS is the file you edit (Parts B and C).

The frozen gateway (vlab/gateway.py) imports this module and calls its hooks
to decide when to retry, switch models, limit a tenant, or shed load.

Rules: standard library only; do not import from vlab/; keep hook signatures.
"""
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
    "max_attempts": 2,               # total tries per model (1 = no retry)
    "request_timeout_s": 10.0,       # per provider call
    "max_inflight": 12,              # gateway concurrency cap (C)
    "tenant_rate_per_s": 9.5,        # token-bucket refill per tenant, requests/s (C)
    "tenant_burst": 12,              # token-bucket capacity per tenant (C)
    "breaker_failure_threshold": 5,  # consecutive failures that open the breaker (B)
    "breaker_reset_s": 2.0,          # how long the breaker stays open (B)
}


# --------------------------------------------------------------------------
# B1 · Retry with backoff
# --------------------------------------------------------------------------
def backoff_delay(attempt: int, retry_after_s: float | None, rng: random.Random) -> float:
    """Seconds to wait before retry number `attempt` (1 = first retry).

    Cap the jitter window at 200 ms. If the provider sent Retry-After,
    wait at least as long as it requested.
    """
    window_s = min(0.20, 0.04 * 2 ** min(attempt - 1, 3))
    jitter_s = rng.uniform(0.0, window_s)
    if retry_after_s is None:
        return jitter_s
    return max(retry_after_s, jitter_s)


def is_retryable(status: int) -> bool:
    """Retry transient upstream failures within the per-model attempt limit.

    A quota rejection would require waiting past the TTFT target in this setup.
    """
    return status in (502, 503, 504)


# --------------------------------------------------------------------------
# B2 · Circuit breaker (one instance per model)
# --------------------------------------------------------------------------
class CircuitBreaker:
    """Open on consecutive failures and allow one recovery probe after cooldown."""

    def __init__(self, failure_threshold: int, reset_s: float):
        self.failure_threshold = failure_threshold
        self.reset_s = reset_s
        self.state = "closed"
        self._failures = 0
        self._retry_at = 0.0
        self._lock = threading.Lock()
        self._generation = 0
        self._admission = threading.local()

    def allow(self) -> bool:
        with self._lock:
            if self.state == "open" and time.monotonic() >= self._retry_at:
                self.state = "half-open"
            elif self.state != "closed":
                return False
            self._admission.generation = self._generation
            return True

    def record(self, success: bool) -> None:
        with self._lock:
            # Calls admitted before the breaker opened can still finish.
            generation = getattr(self._admission, "generation", None)
            if self.state == "open" or (generation is not None and generation != self._generation):
                return
            if self.state == "half-open" and generation is None:
                return
            if success:
                self.state = "closed"
                self._failures = 0
                return

            self._failures += 1
            if self.state == "half-open" or self._failures >= self.failure_threshold:
                self.state = "open"
                self._retry_at = time.monotonic() + self.reset_s
                self._generation += 1


# --------------------------------------------------------------------------
# C1 · Per-tenant token bucket
# --------------------------------------------------------------------------
class TokenBucket:
    """Thread-safe request quota with a bounded burst for each tenant."""

    def __init__(self, rate_per_s: float, burst: int):
        self.rate_per_s = rate_per_s
        self.burst = burst
        self.lock = threading.Lock()
        self._tokens = float(burst)
        self._updated_at = time.monotonic()

    def allow(self) -> bool:
        with self.lock:
            current = time.monotonic()
            elapsed = current - self._updated_at
            self._tokens = min(self.burst, self._tokens + elapsed * self.rate_per_s)
            self._updated_at = current
            if self._tokens < 1.0:
                return False
            self._tokens -= 1.0
            return True


# --------------------------------------------------------------------------
# C2 · Admission control / load shedding
# --------------------------------------------------------------------------
def should_shed(inflight: int, recent_p95_ttft_ms: float | None) -> bool:
    """Reject excess concurrent requests before they join the provider queue."""
    return inflight >= CONFIG["max_inflight"]


def now() -> float:
    return time.monotonic()
