"""Memory yield: when the machine runs low on RAM, cap the heavy jobs shifts started - never kill them.

Observed on a 16 GB workstation: with under 1 GB free, the owner's foreground froze for more than
0.1 s on one input in four. Capping a 12 GB render at 5 GB took that to 0% at the cost of roughly
10% longer render time. Nothing is stopped; the OS pages the overflow out, and the cap is lifted
when memory is back.

This file is only the decision (`plan`). Reading free memory and applying a per-process cap
(a Windows Job Object `ProcessMemoryLimit`, `cgroup memory.high` on Linux) are the caller's job.
"""
from __future__ import annotations

from dataclasses import dataclass

KEEP_GB = 3.0          # owner is at the machine: keep at least this much free
KEEP_AWAY_GB = 1.5     # owner has been idle for a while
FLOOR_GB = 1.5         # never squeeze a job below this; smaller jobs are not "heavy"
RELEASE_MARGIN_GB = 1.5


@dataclass
class Big:
    pid: int
    used: float        # resident GB now
    want: float        # GB it has asked the OS for
    cap: float         # current cap in GB; 0 = none


def keep_gb(idle_seconds: float, away_after: float = 300.0) -> float:
    return KEEP_AWAY_GB if idle_seconds >= away_after else KEEP_GB


def plan(free: float, keep: float, bigs: list[Big]) -> dict[int, float]:
    """Return `{pid: new cap GB (0 = lift the cap)}`, listing only what must change."""
    # a job that already has a cap and still cannot get under it will not shrink further: ignore it
    bigs = [b for b in bigs if not 0 < b.cap < b.used - 0.5]
    squeeze = free < keep
    release = free >= keep + RELEASE_MARGIN_GB and any(b.cap for b in bigs)
    if not bigs or not (squeeze or release):
        return {}
    if release:
        return {b.pid: 0.0 for b in bigs if b.cap}
    left, cap = free + sum(b.used for b in bigs) - keep - 0.4, 0.0
    wants = sorted(max(b.want, b.used) for b in bigs)
    for i, w in enumerate(wants):          # small jobs are satisfied first, the rest share the remainder
        share = left / (len(wants) - i)
        if w > share:
            cap = max(FLOOR_GB, share)
            break
        left -= w
    return {b.pid: cap for b in bigs if abs(b.cap - cap) > 0.1}
