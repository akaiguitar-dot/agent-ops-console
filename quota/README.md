# Cross-Provider Quota Predictor & Per-Shift Budget Ledger (`quota/`)

Running Claude, Codex, and Gemini concurrently requires active capacity governance so one stuck shift never exhausts the team's subscription window.

- **`usage.py` (`UsageTracker`)** — Tracks rolling 5-hour and 7-day utilization, self-calibrates against official `rate_limit_event` ratios, throttles non-essential heavy models at `>= 85%`, parses rate-limit reset strings, and automatically resumes interrupted shifts `+20s` after window reset.
- **`budget_pause.py` (`BudgetLedger` & `LoopWatch`)** — Converts thread-cumulative Claude USD and Codex fresh tokens `(input - cached_input) + output` into accurate per-turn deltas, pauses runaway shifts *between* turns at `100%` budget without corrupting in-flight edits, bounds orchestrator extensions to `+100%`, and flags repetitive wake/dispatch loops (`repeat_suspect`).
- **`burn_watch.py` (`judge` & `Dedup`)** — Answers "who drained the window, doing what?": from priced tool-call records it alerts when the recent burn rate would empty the 5-hour window at least 30 min early, or when one shift spends 7% of the window in one 15-minute slot. The alert names the shift and its dominant action and suggests a fix (stop subagents / hand over a bloated context / pause). Pure function; one incident alerts once per window.
