"""Burn-rate watch: alert *which shift and which kind of action* is eating the quota window.

`usage.py` tells you how full the rolling 5-hour window is. This module answers the follow-up
question an owner actually asks after a window empties in an hour: **who did it, and doing what?**

Pure function, no I/O. The caller feeds it priced tool-call records (`Call`) for the current window
and gets back alerts. Dedup is by `key`, so one incident alerts once per window.

Two rules, both measured on the owner's own incident (a window drained in about an hour):

* **pace**    - at the recent burn rate the window is empty at least `early_s` before it resets.
* **hog**     - a single shift spent `shift_share` of the whole window in one 15-minute slot.
"""
from __future__ import annotations

import collections
from dataclasses import dataclass

SLOT_S = 900.0          # the "recent" slot used for the rate
EARLY_S = 30 * 60.0     # alert when exhaustion is predicted this much before reset
FLOOR = 0.15            # below this fraction used, the rate is too noisy to extrapolate
SHIFT_SHARE = 0.07      # one shift taking this fraction of the window in one slot is abnormal
BIG_CONTEXT = 150_000   # a context this large means "hand over to a fresh shift" is the cheaper fix


@dataclass(frozen=True)
class Call:
    """One model call, already priced in the same unit as `cap` (any unit; dollars work)."""

    t: float            # epoch seconds
    shift: str          # shift name
    cost: float
    action: str         # "run command", "read file", "subagent", ... chosen by the caller
    context_tokens: int = 0
    subagent: bool = False


def _describe(shift: str, calls: list[Call], cap: float) -> str:
    by_action: collections.Counter[str] = collections.Counter()
    for c in calls:
        by_action[c.action] += c.cost
    ctx = max((c.context_tokens for c in calls if not c.subagent), default=0)
    share = sum(c.cost for c in calls) / cap
    return (f"'{shift}' used {share:.0%} of the window in 15 min ({len(calls)} steps, "
            f"mostly '{by_action.most_common(1)[0][0]}', context {ctx // 1000}K)")


def _advice(shift: str, calls: list[Call]) -> str:
    total = sum(c.cost for c in calls)
    if total and sum(c.cost for c in calls if c.subagent) > 0.4 * total:
        return f"tell '{shift}' to stop spawning subagents"
    if max((c.context_tokens for c in calls if not c.subagent), default=0) > BIG_CONTEXT:
        return f"have '{shift}' write a handover and restart (context too large)"
    return f"pause '{shift}'"


def judge(calls: list[Call], now: float, reset: float, cap: float, *,
          official_used: float | None = None, early_s: float = EARLY_S,
          shift_share: float = SHIFT_SHARE) -> list[dict]:
    """Return `[{"key", "text"}]` alerts for the window that ends at `reset`.

    `calls` covers the window start up to `now`. `cap` is what a full window is worth in the
    cost unit. If the provider reports an official used-fraction, it wins and `cap` is re-derived
    from it, because the same spend is not always charged at the same rate.
    """
    if cap <= 0 or not calls:
        return []
    spent = sum(c.cost for c in calls)
    if official_used is not None and official_used >= 0.10:
        cap = spent / official_used
    used = official_used if official_used is not None else spent / cap
    recent = [c for c in calls if c.t >= now - SLOT_S]
    per: dict[str, list[Call]] = collections.defaultdict(list)
    for c in recent:
        per[c.shift].append(c)
    ranked = sorted(per.items(), key=lambda kv: -sum(c.cost for c in kv[1]))
    rate = sum(c.cost for c in recent) / cap / SLOT_S          # fraction of window per second

    alerts: list[dict] = []
    eta = now + (1 - used) / rate if rate > 0 and used < 1 else None
    if eta is not None and used >= FLOOR and reset - eta >= early_s and ranked:
        level = "pace75" if used >= 0.75 else "pace"
        alerts.append({"key": f"{int(reset)}:{level}", "text": (
            f"Burn alert: {used:.0%} of the window used, empty {int((reset - eta) // 60)} min "
            f"before reset at the current rate. "
            + "; ".join(_describe(n, cs, cap) for n, cs in ranked[:3])
            + f". Suggested: {_advice(*ranked[0])}.")})
    for name, cs in ranked:
        if sum(c.cost for c in cs) / cap >= shift_share:
            alerts.append({"key": f"{int(reset)}:shift:{name}",
                           "text": f"Single-shift burn: {_describe(name, cs, cap)}. Suggested: {_advice(name, cs)}."})
    return alerts


class Dedup:
    """Remember keys already sent so one incident alerts once per window."""

    def __init__(self) -> None:
        self._seen: set[str] = set()

    def fresh(self, alerts: list[dict]) -> list[dict]:
        out = [a for a in alerts if a["key"] not in self._seen]
        self._seen.update(a["key"] for a in out)
        return out
