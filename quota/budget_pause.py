"""Per-Shift & Workline Budget Ledger + Retry-Storm Detector (`budget_pause`).

Tracks multi-provider spend and stops runaway loops gracefully *between* turns:
- Claude shifts report cumulative `costUsd` -> converted to per-turn deltas.
- Codex shifts report thread-cumulative token counters -> converted to fresh-token
  deltas `(input_tokens - cached_input_tokens) + output_tokens` so cached context
  reads are never over-billed.
- All providers report `durationMs` wall-clock runtime.
- Emits `budget_warn` at `>= 80%` and `budget_pause` at `>= 100%` (finishing the
  in-flight turn cleanly before holding the queue). Orchestrators can grant bounded
  extensions (`extend_pct <= 100%` per release, `<= 100%` cumulative) with a mandatory
  written reason.
- `LoopWatch` detects identical wakeups or duplicate shift dispatches within a
  rolling time window (`repeat_suspect`).
"""
from __future__ import annotations

import difflib
import re
import time
from typing import Any

MAX_EXTEND_PCT = 100


class BudgetLedger:
    """Cumulative-to-delta spend ledger across USD, fresh tokens, and wall-clock hours."""

    def __init__(self, *, warn_pct: float = 80.0, pause_pct: float = 100.0, clock=time.time) -> None:
        self.warn_pct = warn_pct
        self.pause_pct = pause_pct
        self.clock = clock
        self.shifts: dict[str, dict[str, Any]] = {}

    def record_turn(
        self,
        *,
        shift_id: str,
        provider: str,
        budget: dict[str, float],
        cost_usd_cumulative: float | None = None,
        codex_usage_cumulative: dict[str, int] | None = None,
        duration_ms: int = 0,
        mode: str = "block",
    ) -> dict[str, Any]:
        st = self.shifts.setdefault(
            shift_id,
            {
                "provider": provider,
                "usd": 0.0,
                "tokens": 0,
                "hours": 0.0,
                "last_cum_usd": 0.0,
                "last_cum_tok": 0,
                "extend_pct": 0,
                "paused": False,
                "events": [],
            },
        )

        if cost_usd_cumulative is not None:
            prev = st["last_cum_usd"]
            delta_usd = cost_usd_cumulative - prev if cost_usd_cumulative >= prev else cost_usd_cumulative
            st["last_cum_usd"] = cost_usd_cumulative
            st["usd"] += max(0.0, delta_usd)

        if codex_usage_cumulative is not None:
            inp = int(codex_usage_cumulative.get("input_tokens", 0))
            cached = int(codex_usage_cumulative.get("cached_input_tokens", 0))
            out = int(codex_usage_cumulative.get("output_tokens", 0))
            fresh_cum = max(0, inp - cached) + max(0, out)
            prev_tok = st["last_cum_tok"]
            delta_tok = fresh_cum - prev_tok if fresh_cum >= prev_tok else fresh_cum
            st["last_cum_tok"] = fresh_cum
            st["tokens"] += max(0, delta_tok)

        if duration_ms > 0:
            st["hours"] += duration_ms / 3_600_000.0

        scale = 1.0 + (st["extend_pct"] / 100.0)
        ratios: dict[str, float] = {}
        for metric in ("usd", "tokens", "hours"):
            cap = budget.get(metric, 0.0)
            if cap and cap > 0:
                ratios[metric] = (st[metric] / (cap * scale)) * 100.0

        peak_metric = max(ratios, key=ratios.get) if ratios else None
        peak_pct = ratios[peak_metric] if peak_metric else 0.0

        event = "ok"
        if peak_pct >= self.pause_pct:
            event = "budget_pause"
            if mode == "block":
                st["paused"] = True
        elif peak_pct >= self.warn_pct:
            event = "budget_warn"

        return {
            "shift_id": shift_id,
            "event": event,
            "paused": st["paused"],
            "peak_metric": peak_metric,
            "peak_pct": round(peak_pct, 1),
            "totals": {"usd": round(st["usd"], 4), "tokens": st["tokens"], "hours": round(st["hours"], 4)},
        }

    def release(self, shift_id: str, *, extend_pct: int, reason: str) -> dict[str, Any]:
        if not reason or not reason.strip():
            raise ValueError("Budget release requires a non-empty reason")
        if extend_pct <= 0 or extend_pct > MAX_EXTEND_PCT:
            raise ValueError(f"extend_pct must be between 1 and {MAX_EXTEND_PCT}")
        st = self.shifts[shift_id]
        if st["extend_pct"] + extend_pct > MAX_EXTEND_PCT:
            raise ValueError(f"Cumulative budget extension cannot exceed +{MAX_EXTEND_PCT}% without owner approval")
        st["extend_pct"] += extend_pct
        st["paused"] = False
        return {"shift_id": shift_id, "extend_pct": st["extend_pct"], "paused": False, "reason": reason.strip()}


class LoopWatch:
    """Detects repetitive wakeups on the same shift or near-duplicate shift launches."""

    def __init__(self, *, wake_window_sec: int = 1800, max_wakes: int = 3,
                 dup_window_sec: int = 3600, similarity_threshold: float = 0.88, clock=time.time) -> None:
        self.wake_window_sec = wake_window_sec
        self.max_wakes = max_wakes
        self.dup_window_sec = dup_window_sec
        self.similarity_threshold = similarity_threshold
        self.clock = clock
        self._wakes: list[tuple[float, str, str]] = []
        self._launches: list[tuple[float, str, str]] = []

    @staticmethod
    def _normalize(text: str) -> str:
        return re.sub(r"[\s\d]+", "", (text or "").lower())[:200]

    def note_wakeup(self, shift_id: str, prompt: str) -> bool:
        now = self.clock()
        sig = self._normalize(prompt)
        self._wakes = [w for w in self._wakes if now - w[0] <= self.wake_window_sec]
        self._wakes.append((now, shift_id, sig))
        hits = sum(1 for _, sid, s in self._wakes if sid == shift_id and s == sig)
        return hits > self.max_wakes

    def note_launch(self, shift_name: str, prompt: str) -> str | None:
        now = self.clock()
        self._launches = [x for x in self._launches if now - x[0] <= self.dup_window_sec]
        suspect = None
        for _, prev_name, prev_prompt in self._launches:
            ratio = difflib.SequenceMatcher(None, prompt[:400], prev_prompt[:400]).ratio()
            if ratio >= self.similarity_threshold:
                suspect = prev_name
                break
        self._launches.append((now, shift_name, prompt))
        return suspect
