"""Context-Window Exhaustion Monitor & Structured Handover (`ctx_guard`).

Long-running AI shifts degrade or hit hard token ceilings when context approaches 100%.
`ContextGuard` watches each shift's non-subagent token footprint:
- At `>= 80%` (`ask_pct`) while idle after at least 2 turns, sends a structured
  handover prompt asking the shift to commit a 6-section relay file (`relay/<name>.md`)
  and reply with an exact single-line confirmation (`HANDOVER_READY` or
  `HANDOVER_READY | bg: <log_path>`, or `BG_WAIT` if a long test is still running).
- Strictly rejects negated or ambiguous replies (e.g. `"not HANDOVER_READY yet"`).
- At `>= 92%` (`escalate_pct`) without a completed handover, escalates once to the
  on-duty orchestrator.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

DEFAULT_WINDOW_TOKENS = 1_000_000
_QUOTES = "\"'`* \t"
_READY_RE = re.compile(r"HANDOVER_READY(?:\s*\|\s*bg\s*:\s*(.+))?", re.I)
_HOLD_RE = re.compile(r"BG_WAIT", re.I)
_NEG_RE = re.compile(r"\b(not|yet|wait|pending|incomplete|unfinished|hold)\b", re.I)


def parse_handover_reply(text: str) -> tuple[str, str]:
    """Parse a shift's handover reply into `('ok' | 'hold' | 'none', bg_log_path)`.

    Only an exact single-line reply matches; negations or prose paragraphs return `'none'`.
    """
    cleaned = (text or "").strip().strip(_QUOTES).rstrip(".!").strip().strip(_QUOTES).strip()
    if "\n" in cleaned:
        return "none", ""
    m = _READY_RE.fullmatch(cleaned)
    if m:
        bg = (m.group(1) or "").strip().strip(_QUOTES).strip()
        if _NEG_RE.search(bg):
            return "none", ""
        return "ok", "" if bg.lower() in ("none", "n/a", "") else bg
    if _HOLD_RE.fullmatch(cleaned):
        return "hold", ""
    return "none", ""


@dataclass
class ContextGuardState:
    phase: str = "watching"  # watching | asked | hold | ready | escalated
    reasks: int = 0
    bg_output: str = ""
    relay_path: str = ""


class ContextGuard:
    """Evaluates shift context utilization and emits handover prompts or orchestrator alerts."""

    def __init__(self, *, ask_pct: float = 80.0, escalate_pct: float = 92.0,
                 window_tokens: int = DEFAULT_WINDOW_TOKENS, min_turns: int = 2, max_reasks: int = 2) -> None:
        self.ask_pct = ask_pct
        self.escalate_pct = escalate_pct
        self.window_tokens = window_tokens
        self.min_turns = min_turns
        self.max_reasks = max_reasks
        self.states: dict[str, ContextGuardState] = {}

    def pct(self, tokens: int) -> float:
        return (tokens * 100.0 / self.window_tokens) if self.window_tokens > 0 else 0.0

    def evaluate_shift(self, shift: Any, last_reply: str = "") -> dict[str, Any] | None:
        if getattr(shift, "provider", "") != "claude" or getattr(shift, "state", "") == "closed":
            return None
        pct = self.pct(int(getattr(shift, "ctx_tokens", 0) or 0))
        st = self.states.setdefault(shift.id, ContextGuardState(relay_path=f"docs/ops/relay/{shift.name}.md"))

        if pct < self.ask_pct and st.phase in ("watching", "asked"):
            st.phase = "watching"
            st.reasks = 0
            return None

        if st.phase in ("asked", "hold") and last_reply:
            verdict, bg = parse_handover_reply(last_reply)
            if verdict == "ok":
                st.phase = "ready"
                st.bg_output = bg
                return {
                    "action": "ctx_handover_ready",
                    "shift_id": shift.id,
                    "name": shift.name,
                    "pct": round(pct, 1),
                    "relay": st.relay_path,
                    "bg": bg,
                }
            if verdict == "hold":
                st.phase = "hold"
                return {"action": "ctx_handover_hold", "shift_id": shift.id, "pct": round(pct, 1)}

        if pct >= self.escalate_pct and st.phase != "ready" and st.phase != "escalated":
            st.phase = "escalated"
            return {
                "action": "escalate_orchestrator",
                "shift_id": shift.id,
                "name": shift.name,
                "pct": round(pct, 1),
                "reason": "context_near_limit_without_handover",
            }

        if pct >= self.ask_pct and getattr(shift, "state", "") in ("idle", "waiting") and int(getattr(shift, "turns", 0)) >= self.min_turns:
            if st.phase == "watching":
                st.phase = "asked"
                return {
                    "action": "prompt_handover",
                    "shift_id": shift.id,
                    "pct": round(pct, 1),
                    "relay": st.relay_path,
                }
            if st.phase == "asked" and st.reasks < self.max_reasks:
                st.reasks += 1
                return {
                    "action": "reprompt_handover",
                    "shift_id": shift.id,
                    "pct": round(pct, 1),
                    "attempt": st.reasks,
                    "relay": st.relay_path,
                }
        return None
