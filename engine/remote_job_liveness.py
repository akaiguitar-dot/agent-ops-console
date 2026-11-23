"""Liveness bookkeeping for jobs on a remote, preemptible worker (a rented GPU VM, a cloud notebook, ...).

Three small pure functions, no network and no clock of their own (callers pass `now`), so every
branch is unit-testable:

* `is_transient_error`   - "retrying might help" (resets, timeouts, 5xx) versus a real failure.
* `RetryPlan`            - bounded retries with growing delays. A retry is allowed only after the
                           driver has *confirmed the previous worker is gone*; that single rule is
                           what prevents a double launch.
* `diagnose_lost_worker` - the worker vanished and left no result. Say *when* it was last seen alive
                           and *when* we noticed, and never treat the gap as uptime.

The last point was learned the hard way: the local scheduler does not poll while the owner's PC
sleeps or is off, so "noticed_at - launched_at" silently includes sleep time. Only the last
confirmed-alive heartbeat is evidence of how long the worker really lived.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_TRANSIENT_WORDS = (
    "timeout", "timed out", "connection", "10054", "reset by peer", "broken pipe",
    "bad gateway", "service unavailable", "gateway time",
)
_HTTP_5XX = re.compile(r"(http(?: error)?|status(?: code)?|code)\D{0,3}5\d\d", re.I)

#: Preemptible workers get reclaimed after a hard wall-clock limit; plan jobs well below it.
DEFAULT_MAX_MINUTES = 18.0
#: If we did not poll for this long before noticing, the gap is probably sleep / power-off.
SUSPECT_GAP_MINUTES = 10.0


def is_transient_error(exc: BaseException | str) -> bool:
    """True for connection resets / timeouts / 5xx, including when they are the `__cause__`."""
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    if isinstance(exc, BaseException):
        cause = exc.__cause__ or exc.__context__
        if cause is not None and is_transient_error(cause):
            return True
    message = str(exc)
    return any(w in message.lower() for w in _TRANSIENT_WORDS) or bool(_HTTP_5XX.search(message))


@dataclass
class RetryPlan:
    """Bounded retry schedule. `delays` has one entry per allowed retry (seconds)."""

    delays: tuple[float, ...] = (60.0, 300.0)
    used: int = 0
    history: list[str] = field(default_factory=list)

    def next_retry(self, *, error: BaseException | str, worker_confirmed_gone: bool, now: float) -> float | None:
        """Return the epoch time to retry at, or None when we must not retry.

        None when: the error is not transient, the budget is spent, or the previous worker is not
        *confirmed* gone (unknown is not gone - relaunching could run the job twice).
        """
        if not is_transient_error(error):
            self.history.append("not-transient")
            return None
        if self.used >= len(self.delays):
            self.history.append("budget-spent")
            return None
        if not worker_confirmed_gone:
            self.history.append("worker-not-confirmed-gone")
            return None
        delay = self.delays[self.used]
        self.used += 1
        self.history.append(f"retry-{self.used}-in-{delay:g}s")
        return now + delay


def diagnose_lost_worker(
    launched_at: float | None,
    last_alive_at: float | None,
    now: float,
    max_minutes: float = DEFAULT_MAX_MINUTES,
) -> tuple[float | None, str, bool]:
    """Explain a worker that disappeared without leaving a result.

    Returns `(confirmed_alive_minutes, explanation, over_limit)`.
    `over_limit` is True only when we *saw* the worker alive past `max_minutes`; every other case is
    treated as reclaimed-or-failed-to-start and is safe to resubmit.
    """
    base = "worker is gone and no result was found"
    if not isinstance(launched_at, (int, float)):
        return None, base + " (no launch time recorded, cannot compute uptime)", False
    hi = round(max(0.0, now - launched_at) / 60, 1)
    if isinstance(last_alive_at, (int, float)) and last_alive_at >= launched_at:
        lo = round((last_alive_at - launched_at) / 60, 1)
        gap = round(max(0.0, now - last_alive_at) / 60, 1)
    else:
        lo, gap = 0.0, hi  # never confirmed alive
    text = (
        f"{base}: lost between minute {lo} and {hi} after launch "
        f"(last confirmed alive at minute {lo}); noticed {gap} min after that"
    )
    if gap >= SUSPECT_GAP_MINUTES:
        text += " (no polling in that window - likely the host slept or was off; do not count it as uptime)"
    over = lo >= max_minutes
    if over:
        text += f". Confirmed alive past {max_minutes:g} min, so it hit the platform time limit: split the job"
    else:
        text += ". Not confirmed past the limit: treat as reclaimed or failed to start; safe to resubmit"
    return lo, text, over
