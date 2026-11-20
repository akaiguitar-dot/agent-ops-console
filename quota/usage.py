"""Rolling 5-Hour & 7-Day Subscription Quota Predictor & Auto-Resume (`usage`).

Prevents multi-agent swarms from slamming into subscription rate-limit walls unannounced:
- Converts per-turn cumulative `costUsd` into rolling 5-hour and 7-day deltas.
- Calibrates effective USD window caps automatically from provider `rate_limit_event`
  utilization telemetry (or falls back to an empirical cap).
- Enforces graduated launch gates:
  * `< 70%`: allow all models;
  * `>= 70%`: attach utilization warning;
  * `>= 85%`: allow lightweight models (`sonnet` / `haiku`) or alternate providers
              (`codex` / `gemini`), queueing heavy models unless `force=True`;
  * `100%` (rate-limit hit): parse reset timestamp (`resets 1:30pm (UTC)`), queue new
              shifts, and automatically resume interrupted shifts `+20s` after reset.
"""
from __future__ import annotations

import datetime as dt
import re
import time
from typing import Any
from zoneinfo import ZoneInfo

WINDOW_5H_SEC = 5 * 3600
WINDOW_7D_SEC = 7 * 86400
RESUME_GRACE_SEC = 20
LIGHT_MODELS = ("sonnet", "haiku")

_HIT_RE = re.compile(r"hit your\s+(?P<kind>[a-z0-9 ]*?)\s*limit", re.I)
_RESETS_RE = re.compile(
    r"resets?\s+(?:(?P<mon>[A-Za-z]{3})[a-z]*\.?\s+(?P<day>\d{1,2}),?\s+)?"
    r"(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>am|pm)\s*(?:\((?P<tz>[^)]+)\))?",
    re.I,
)
_MONTHS = {m: i + 1 for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}


def _resolve_tz(name: str | None) -> dt.tzinfo:
    if name:
        try:
            return ZoneInfo(name.strip())
        except Exception:
            pass
    return dt.timezone.utc


def parse_rate_limit_hit(text: str, ref_at: float) -> dict[str, Any] | None:
    """Parse `'You've hit your session limit · resets 1:30pm (UTC)'` -> `{kind, resets_at}`."""
    if not text or not (h := _HIT_RE.search(text)):
        return None
    kind = (h.group("kind") or "session").strip().lower() or "session"
    r = _RESETS_RE.search(text)
    if not r:
        return {"kind": kind, "resets_at": None}
    hour = int(r.group("h")) % 12 + (12 if r.group("ap").lower() == "pm" else 0)
    minute = int(r.group("m") or 0)
    tz = _resolve_tz(r.group("tz"))
    ref = dt.datetime.fromtimestamp(ref_at, tz)
    if r.group("mon") and r.group("mon").lower()[:3] in _MONTHS:
        cand = ref.replace(
            month=_MONTHS[r.group("mon").lower()[:3]],
            day=int(r.group("day")),
            hour=hour,
            minute=minute,
            second=0,
            microsecond=0,
        )
        if cand <= ref:
            cand = cand.replace(year=cand.year + 1)
    else:
        cand = ref.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if cand <= ref:
            cand += dt.timedelta(days=1)
    return {"kind": kind, "resets_at": cand.timestamp()}


class UsageTracker:
    """Tracks rolling 5-hour / 7-day spend, throttles dispatches, and schedules auto-resumes."""

    def __init__(
        self,
        *,
        cap_5h_usd: float = 60.0,
        cap_week_usd: float = 900.0,
        warn_pct: float = 0.70,
        limit_pct: float = 0.85,
        week_queue_pct: float = 0.95,
        clock=time.time,
    ) -> None:
        self.cap_5h_usd = cap_5h_usd
        self.cap_week_usd = cap_week_usd
        self.warn_pct = warn_pct
        self.limit_pct = limit_pct
        self.week_queue_pct = week_queue_pct
        self.clock = clock
        self._last_cumulative: dict[str, float] = {}
        self.samples: list[tuple[float, str, float]] = []  # (at, shift_id, delta_usd)
        self.official_utilization: tuple[float, float, float] | None = None  # (at, ratio 0..1, spent_5h_at_event)
        self.hit_until: float | None = None
        self.paused_on_hit: dict[str, str] = {}  # shift_id -> last_prompt

    def record_turn_cost(self, shift_id: str, cumulative_usd: float) -> float:
        now = self.clock()
        prev = self._last_cumulative.get(shift_id, 0.0)
        delta = cumulative_usd - prev if cumulative_usd >= prev else cumulative_usd
        self._last_cumulative[shift_id] = cumulative_usd
        if delta > 0:
            self.samples.append((now, shift_id, delta))
        self._prune(now)
        return delta

    def record_rate_limit_event(self, utilization: float, resets_at: float | None = None) -> None:
        now = self.clock()
        u = max(0.0, min(1.0, float(utilization)))
        spent_5h = self.window_spend(WINDOW_5H_SEC, now)
        self.official_utilization = (now, u, spent_5h)
        if u >= 0.25 and spent_5h > 0:
            self.cap_5h_usd = round(spent_5h / u, 2)
        if u >= 1.0 and resets_at:
            self.hit_until = resets_at

    def record_message(self, shift_id: str, text: str, last_prompt: str = "") -> dict[str, Any] | None:
        now = self.clock()
        hit = parse_rate_limit_hit(text, now)
        if not hit:
            return None
        if hit["resets_at"]:
            self.hit_until = hit["resets_at"]
        self.paused_on_hit[shift_id] = last_prompt[:500]
        return hit

    def _prune(self, now: float) -> None:
        cutoff = now - WINDOW_7D_SEC - 3600
        self.samples = [s for s in self.samples if s[0] >= cutoff]

    def window_spend(self, window_sec: float, now: float | None = None) -> float:
        ts = now if now is not None else self.clock()
        return sum(d for at, _, d in self.samples if at >= ts - window_sec)

    def snapshot(self) -> dict[str, Any]:
        now = self.clock()
        spent_5h = self.window_spend(WINDOW_5H_SEC, now)
        spent_7d = self.window_spend(WINDOW_7D_SEC, now)
        if self.official_utilization and (now - self.official_utilization[0]) <= 1800:
            base_at, base_u, base_spent = self.official_utilization
            incremental = max(0.0, spent_5h - base_spent) / self.cap_5h_usd if self.cap_5h_usd > 0 else 0.0
            pct_5h = min(1.0, base_u + incremental)
            source = "official_rate_limit_event"
        else:
            pct_5h = min(1.0, spent_5h / self.cap_5h_usd) if self.cap_5h_usd > 0 else 0.0
            source = "empirical_estimate"
        pct_7d = min(1.0, spent_7d / self.cap_week_usd) if self.cap_week_usd > 0 else 0.0
        return {
            "spent_5h_usd": round(spent_5h, 2),
            "cap_5h_usd": self.cap_5h_usd,
            "pct_5h": round(pct_5h * 100, 1),
            "source_5h": source,
            "spent_7d_usd": round(spent_7d, 2),
            "pct_7d": round(pct_7d * 100, 1),
            "hit_until": self.hit_until,
        }

    def check_launch(
        self,
        *,
        provider: str,
        model: str,
        profile: str = "",
        force: bool = False,
    ) -> dict[str, Any]:
        """Decide whether a new shift may launch immediately, warn, or queue."""
        if provider != "claude" or profile == "architect":
            return {"action": "allow", "warning": None}
        now = self.clock()
        snap = self.snapshot()
        if self.hit_until and now < self.hit_until:
            return {"action": "queue", "reason": "window_limit_active", "resets_at": self.hit_until}
        if snap["pct_7d"] / 100.0 >= self.week_queue_pct:
            return {"action": "queue", "reason": "weekly_quota_above_95pct"}
        ratio_5h = snap["pct_5h"] / 100.0
        is_light = any(k in model.lower() for k in LIGHT_MODELS)
        if ratio_5h >= self.limit_pct and not is_light and not force:
            return {"action": "throttle_429", "reason": f"5h_quota_at_{snap['pct_5h']}pct_use_sonnet_or_codex"}
        warning = f"5h quota at {snap['pct_5h']}%" if ratio_5h >= self.warn_pct else None
        return {"action": "allow", "warning": warning}

    def due_auto_resumes(self) -> list[tuple[str, str]]:
        """Return `(shift_id, resume_prompt)` once the rate-limit reset + grace period passes."""
        now = self.clock()
        if not self.hit_until or now < self.hit_until + RESUME_GRACE_SEC:
            return []
        ready = [
            (sid, f"[Auto-Resume] Rate-limit window reset. Continue from: {last}")
            for sid, last in self.paused_on_hit.items()
        ]
        self.paused_on_hit.clear()
        self.hit_until = None
        return ready
