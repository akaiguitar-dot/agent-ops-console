from __future__ import annotations

import pytest

from engine.remote_job_liveness import RetryPlan, diagnose_lost_worker, is_transient_error


@pytest.mark.parametrize("msg", [
    "Connection reset by peer", "read timed out", "HTTP error 503", "status code: 502", "[Errno 10054] reset", "Broken pipe",
])
def test_transient_messages(msg):
    assert is_transient_error(msg)


@pytest.mark.parametrize("msg", ["permission denied", "HTTP 404 not found", "quota exceeded", "invalid argument 5000"])
def test_non_transient_messages(msg):
    assert not is_transient_error(msg)


def test_transient_through_cause_chain():
    try:
        try:
            raise TimeoutError("socket")
        except TimeoutError as inner:
            raise RuntimeError("upload failed") from inner
    except RuntimeError as outer:
        assert is_transient_error(outer)


def test_retry_requires_confirmed_gone():
    plan = RetryPlan()
    assert plan.next_retry(error="connection reset", worker_confirmed_gone=False, now=100.0) is None
    assert plan.used == 0  # an unconfirmed worker does not burn budget
    assert plan.next_retry(error="connection reset", worker_confirmed_gone=True, now=100.0) == 160.0


def test_retry_budget_and_growing_delay():
    plan = RetryPlan(delays=(10.0, 20.0))
    assert plan.next_retry(error="timeout", worker_confirmed_gone=True, now=0.0) == 10.0
    assert plan.next_retry(error="timeout", worker_confirmed_gone=True, now=10.0) == 30.0
    assert plan.next_retry(error="timeout", worker_confirmed_gone=True, now=30.0) is None
    assert plan.history[-1] == "budget-spent"


def test_real_failure_never_retried():
    plan = RetryPlan()
    assert plan.next_retry(error="syntax error in job script", worker_confirmed_gone=True, now=0.0) is None
    assert plan.history == ["not-transient"]


def test_sleep_gap_is_not_uptime():
    # launched at t=0, last seen alive at 5 min, host slept, noticed at 3 hours.
    lo, text, over = diagnose_lost_worker(0.0, 5 * 60.0, 180 * 60.0)
    assert lo == 5.0 and over is False
    assert "slept" in text and "safe to resubmit" in text


def test_over_limit_only_when_seen_alive_past_limit():
    lo, text, over = diagnose_lost_worker(0.0, 19 * 60.0, 20 * 60.0)
    assert lo == 19.0 and over is True and "split the job" in text


def test_never_confirmed_alive_counts_zero():
    lo, _, over = diagnose_lost_worker(100.0, None, 100.0 + 25 * 60)
    assert lo == 0.0 and over is False


def test_missing_launch_time():
    lo, text, over = diagnose_lost_worker(None, None, 1.0)
    assert lo is None and over is False and "no launch time" in text
