"""Deterministic Hard Guards & Pre-Commit Secret Firewall (`guards/`).

Shared PreToolUse rule engine enforced uniformly across Claude, Codex, and Gemini,
paired with a pre-commit raw-secret, SHA-256 hash, base64-fragment, and token-format scanner.
"""
from .guard_pretooluse import evaluate_tool_call, verdict
from .secret_scan import load_keys, plain_b64_fragments, scan_file_paths, scan_line

# Companion ledger-scope PreToolUse hook adapter: examples/hooks/claude_code_pretooluse.py
LEDGER_PRETOOLUSE_EXAMPLE = "examples/hooks/claude_code_pretooluse.py"
# Standalone 4-layer secret + zero-PII audit CLI: scripts/security_audit.py
SECURITY_AUDIT_CLI = "scripts/security_audit.py"

__all__ = [
    "verdict",
    "evaluate_tool_call",
    "load_keys",
    "plain_b64_fragments",
    "scan_line",
    "scan_file_paths",
    "LEDGER_PRETOOLUSE_EXAMPLE",
    "SECURITY_AUDIT_CLI",
]
