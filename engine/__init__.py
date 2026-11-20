"""Multi-Agent Shift Orchestration Engine.

Unifies Claude (Agent SDK), OpenAI Codex CLI, and Google Gemini (Antigravity CLI)
shifts behind one lifecycle, event-stream, and workspace-isolation contract.
"""
from .runner_contract import (
    PROVIDERS,
    ClaudeSDKRunner,
    CodexCLIRunner,
    EventBus,
    GeminiCLIRunner,
    ProviderRunner,
    Shift,
    ShiftEngine,
    ShiftEvent,
    compute_hooks_sha256,
)
from .worktree_guard import PolicyReject, check_worktree_overlap
from .size_rules import evaluate_size_floor, check_mid_shift_upgrade
from .ctx_guard import ContextGuard, parse_handover_reply

__all__ = [
    "PROVIDERS",
    "Shift",
    "ShiftEvent",
    "EventBus",
    "ProviderRunner",
    "ClaudeSDKRunner",
    "CodexCLIRunner",
    "GeminiCLIRunner",
    "ShiftEngine",
    "compute_hooks_sha256",
    "PolicyReject",
    "check_worktree_overlap",
    "evaluate_size_floor",
    "check_mid_shift_upgrade",
    "ContextGuard",
    "parse_handover_reply",
]
