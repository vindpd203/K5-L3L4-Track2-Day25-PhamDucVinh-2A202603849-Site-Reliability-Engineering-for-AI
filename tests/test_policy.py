"""Policy invariants, including concurrent admission and breaker recovery."""
import random
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest

from submission import policy


def test_retry_respects_provider_wait_and_uses_full_jitter():
    rng = random.Random(25)
    samples = [policy.backoff_delay(1, None, rng) for _ in range(100)]
    assert min(samples) < 0.005 and max(samples) > 0.02
    assert all(0 <= value <= 0.025 for value in samples)
    assert policy.backoff_delay(50, None, rng) <= 0.12
    assert policy.backoff_delay(1, 2.0, rng) >= 2.0
    assert all(policy.is_retryable(s) for s in (408, 500, 502, 503, 504))
    assert all(not policy.is_retryable(s) for s in (200, 400, 401, 403, 404, 429))


def test_bucket_refill_capacity_and_concurrency():
    with patch.object(policy, "now", return_value=10.0) as clock:
        bucket = policy.TokenBucket(2, 5)
        with ThreadPoolExecutor(max_workers=20) as pool:
            assert sum(pool.map(lambda _: bucket.allow(), range(40))) == 5
        clock.return_value = 10.25
        assert not bucket.allow()
        clock.return_value = 10.5
        assert bucket.allow()
        assert not bucket.allow()
        clock.return_value = 100.0
        assert sum(bucket.allow() for _ in range(20)) == 5


def test_breaker_one_probe_and_reopen_then_recover():
    with patch.object(policy, "now", return_value=10.0) as clock:
        breaker = policy.CircuitBreaker(2, 3)
        for _ in range(2):
            assert breaker.allow()
            breaker.record(False)
        assert breaker.state == "open" and not breaker.allow()
        clock.return_value = 12.9
        assert not breaker.allow()
        clock.return_value = 13.0
        assert breaker.allow() and breaker.state == "half-open"
        with ThreadPoolExecutor(max_workers=10) as pool:
            assert not any(pool.map(lambda _: breaker.allow(), range(20)))
        breaker.record(False)
        assert breaker.state == "open"
        clock.return_value = 16.0
        assert breaker.allow()
        breaker.record(True)
        assert breaker.state == "closed" and breaker.allow()


def test_late_success_does_not_close_a_newly_opened_breaker():
    breaker = policy.CircuitBreaker(1, 10)
    assert breaker.allow()
    with ThreadPoolExecutor(max_workers=1) as pool:
        def fail():
            assert breaker.allow()
            breaker.record(False)
        pool.submit(fail).result()
    breaker.record(True)
    assert breaker.state == "open" and not breaker.allow()


def test_shedding_does_not_latch_on_stale_latency():
    assert not policy.should_shed(0, None)
    assert not policy.should_shed(0, 5000)
    assert policy.should_shed(policy.CONFIG["max_inflight"], None)


@pytest.mark.parametrize("rate,burst", [(0, 1), (-1, 1), (1, 0)])
def test_invalid_bucket_configuration(rate, burst):
    with pytest.raises(ValueError):
        policy.TokenBucket(rate, burst)
