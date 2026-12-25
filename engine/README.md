# Multi-Agent Shift Orchestration Engine (`engine/`)

This package unifies heterogeneous AI coding runtimes (**Anthropic Claude Agent SDK**, **OpenAI Codex CLI**, and **Google Gemini / Antigravity CLI**) behind one lifecycle, event-stream, and workspace-safety interface.

## Core Modules

| File | Responsibility |
|---|---|
| `runner_contract.py` | `ProviderRunner` protocol (`turn`, `stop`), normalized `EventBus` (`tool`, `say`, `turn_end`, `error`, `guard_tampered`), `ShiftEngine` routing & handover alias resolution, and SHA-256 hook-tamper verification (`compute_hooks_sha256`). |
| `worktree_guard.py` | Detects overlapping code directories across live shifts and active file claims (`session-locks.json`), automatically isolating colliding shifts into dedicated Git worktrees. |
| `size_rules.py` | Computes an objective minimum task-sizing floor (`small` / `medium` / `large`) from directory count, file count, estimated hours, and sensitive path globs — escalating upward only and flagging mandatory independent peer review. |
| `ctx_guard.py` | Monitors non-subagent context utilization; triggers a 6-section structured relay handover at `>= 80%` and escalates to the orchestrator at `>= 92%`. |
| `hidden_console.py` | `hidden_console_options()`: subprocess arguments that never flash a console window on the owner screen (inherit an existing console, otherwise create a hidden real console; never `CREATE_NO_WINDOW`). |
| `remote_job_liveness.py` | Liveness bookkeeping for jobs on a remote preemptible worker: transient-error classification, a bounded retry schedule that never double-launches, and a lost-worker diagnosis built only from the last confirmed-alive time. |
| `memory_yield.py` | `plan()`: when free RAM drops under the owner's keep-free line, cap the heavy jobs shifts started (never kill them); lift the cap when memory returns. Pure decision table; applying the cap is the caller's job. |
