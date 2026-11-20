"""Four-Node Agent Communication Protocol & Evidence-Gated Workline Store.

To prevent multi-agent chat noise, every shift across Claude, Codex, and Gemini
speaks externally only at four deterministic lifecycle nodes:

1. `deliver`  — Completed a milestone with verifiable file paths / URLs (routed to owner feed + workline).
2. `blocked`  — Cannot proceed without architectural help (routed *only* to the orchestrator, never bothering the owner).
3. `card`     — Needs an owner decision: `[CARD] Question | Opt A | Opt B | Recommendation | brief.html | reason:<code>:<evidence>`
                Mechanically checked for a stakes-table HTML brief and `ops_core.core.card_gate` evidence before card creation.
4. `closeout` — Shift retiring with a 6-section handoff summary (logged silently to shift status bar, never spammed to main chat).
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any

from ops_core.core.card_gate import CARD_REASONS, World, check_shape, check_world

NODE_KINDS = ("deliver", "blocked", "card", "closeout")
CARD_LINE_RE = re.compile(r"^\[CARD\]\s*(.+)$")
STAKES_COLUMNS = ("cost", "upside", "downside", "urgency")


@dataclass
class ParsedNode:
    kind: str  # deliver | blocked | card | closeout | progress_ignored
    headline: str
    routes_to: tuple[str, ...]  # ("owner", "orchestrator_quiet") | ("orchestrator_wake",) | ...
    fields: dict[str, Any] = field(default_factory=dict)


def validate_stakes_html(html_text: str) -> tuple[bool, str]:
    """Verify a decision-card attachment is self-contained HTML (<1 MB) with a stakes table."""
    raw = html_text or ""
    if len(raw.encode("utf-8")) > 1_000_000:
        return False, "html_exceeds_1mb"
    low = raw.lower()
    if "<table" not in low:
        return False, "missing_stakes_table"
    missing = [col for col in STAKES_COLUMNS if col not in low]
    if missing:
        return False, f"missing_stakes_columns:{','.join(missing)}"
    if re.search(r"<img\b[^>]+src=['\"](?!data:)[^'\"]+['\"]", raw, re.I):
        return False, "external_or_relative_image_not_embedded"
    return True, "ok"


def parse_agent_node(reply_text: str) -> ParsedNode:
    """Classify an agent shift's reply into one of the four protocol nodes (or ignored chatter)."""
    lines = [ln.strip() for ln in (reply_text or "").strip().splitlines() if ln.strip()]
    if not lines:
        return ParsedNode("progress_ignored", "", ())

    last = lines[-1]
    m_card = CARD_LINE_RE.match(last)
    if m_card:
        parts = [p.strip() for p in m_card.group(1).split("|")]
        if len(parts) >= 6 and parts[-1].lower().startswith("reason:"):
            question = parts[0]
            options = parts[1:-3]
            recommendation = parts[-3]
            html_path = parts[-2]
            _, _, reason_spec = parts[-1].partition(":")
            reason_code, _, raw_ev = reason_spec.partition(":")
            return ParsedNode(
                kind="card",
                headline=question,
                routes_to=("card_gate", "orchestrator_copy"),
                fields={
                    "question": question,
                    "options": options,
                    "recommendation": recommendation,
                    "html_path": html_path,
                    "reason": reason_code.strip(),
                    "raw_evidence": raw_ev.strip(),
                },
            )

    first = lines[0]
    if first.upper().startswith("DELIVER:") or first.upper() == "DELIVER":
        summary = first.split(":", 1)[1].strip() if ":" in first else (lines[1] if len(lines) > 1 else "")
        return ParsedNode(
            kind="deliver",
            headline=summary,
            routes_to=("owner_feed", "orchestrator_quiet"),
            fields={"body": "\n".join(lines[1:4])},
        )

    if first.upper().startswith("BLOCKED:"):
        reason = first.split(":", 1)[1].strip()
        return ParsedNode(
            kind="blocked",
            headline=reason,
            routes_to=("orchestrator_wake",),
            fields={"details": "\n".join(lines[1:5])},
        )

    if first.upper().startswith("CLOSEOUT:") or first.upper() == "CLOSEOUT":
        return ParsedNode(
            kind="closeout",
            headline="Shift closed out",
            routes_to=("status_bar_only", "orchestrator_quiet"),
            fields={"summary": "\n".join(lines[1:])},
        )

    return ParsedNode("progress_ignored", first[:80], ())


class WorklineBoard:
    """Single-writer in-memory workline & decision-card registry with duplicate and evidence gating."""

    def __init__(self, world: World | None = None) -> None:
        self.world = world or World(
            publish_targets=frozenset({"github-release", "blog"}),
            deploy_targets=frozenset({"web-app", "ops-worker"}),
        )
        self.lines: dict[str, dict[str, Any]] = {}
        self.cards: dict[str, dict[str, Any]] = {}
        self._seq = 0

    def ensure_line(self, line_id: str, title: str, goal: str) -> dict[str, Any]:
        line = self.lines.setdefault(
            line_id,
            {"id": line_id, "title": title, "goal": goal, "status": "running", "waiting": "", "reports": []},
        )
        return line

    def report(self, *, line_id: str, by: str, done: str, evidence: str, next_step: str, waiting: str = "") -> dict[str, Any]:
        if line_id not in self.lines:
            raise KeyError(f"Unknown workline {line_id!r}")
        entry = {
            "at": time.time(),
            "by": by,
            "done": done,
            "evidence": evidence,
            "next": next_step,
            "waiting": waiting,
        }
        self.lines[line_id]["reports"].append(entry)
        self.lines[line_id]["waiting"] = waiting
        return entry

    def submit_card(
        self,
        *,
        line_id: str,
        by: str,
        question: str,
        options: list[str],
        recommendation: str,
        stakes_html: str,
        gate: dict[str, Any],
    ) -> tuple[bool, str, dict[str, Any] | None]:
        """Validate stakes HTML, card_gate evidence, and open-card deduplication before creating a card."""
        if line_id not in self.lines:
            return False, "unknown_line", None

        ok_html, why_html = validate_stakes_html(stakes_html)
        if not ok_html:
            return False, f"html_rejected:{why_html}", None

        shape_err = check_shape(gate, CARD_REASONS)
        if shape_err:
            return False, f"card_gate:{shape_err}", None

        world_err = check_world(gate, self.world)
        if world_err:
            return False, f"card_gate:{world_err}", None

        norm_q = re.sub(r"\s+", " ", question.strip().lower())
        for existing in self.cards.values():
            if existing["line_id"] == line_id and existing["status"] == "open":
                if re.sub(r"\s+", " ", existing["question"].strip().lower()) == norm_q:
                    return False, f"duplicate_open_card:{existing['id']}", None

        self._seq += 1
        cid = f"card-{self._seq:04d}"
        card = {
            "id": cid,
            "line_id": line_id,
            "by": by,
            "question": question,
            "options": list(options),
            "recommendation": recommendation,
            "gate": gate,
            "status": "open",
            "answer": None,
            "answer_source": None,
        }
        self.cards[cid] = card
        self.lines[line_id]["waiting"] = f"owner ({cid})"
        return True, cid, card
