"""Objective Task-Sizing Floor & Sensitive-Area Audit Escalation (`size_rules`).

Prevents under-sizing complex or security-critical dispatches:
- Computes a minimum `floor` (`small` | `medium` | `large`) from objective signals:
  number of code directories, file count, estimated hours, cross-project scope,
  new-project flag, or sensitive path globs (`guards/**`, `deploy*`, `enforce-mode.json`).
- Can only escalate upward (`size < floor` triggers warning in `mark` mode or
  `ValueError` rejection in `block` mode).
- Touching sensitive paths automatically sets `need_audit=True` (mandatory
  independent peer review before landing), including mid-shift scope expansion.
"""
from __future__ import annotations

import fnmatch
import os
from pathlib import Path
from typing import Any

LEVELS = {"small": 1, "medium": 2, "large": 3}
DEFAULT_SENSITIVE_GLOBS = (
    "guards/*",
    "guards/**",
    "**/guard_pretooluse.py",
    "**/secret_scan.py",
    "**/deploy_ticket*.py",
    "**/deploy-targets.json",
    "**/enforce-mode.json",
    "**/approval-policy.json",
    "mobile_worker/webauthn.ts",
    "mobile_worker/tickets.ts",
)


def _fold(text: str) -> str:
    return text.casefold() if os.name == "nt" else text


def _matches_sensitive(rel_path: str, patterns: tuple[str, ...] = DEFAULT_SENSITIVE_GLOBS) -> str | None:
    norm = rel_path.strip().replace("\\", "/").strip("/")
    for pat in patterns:
        if fnmatch.fnmatch(_fold(norm), _fold(pat)):
            return pat
    return None


def evaluate_size_floor(
    *,
    declared_size: str | None = None,
    dirs: list[str] | None = None,
    files: list[str] | None = None,
    est_hours: float | None = None,
    cross_project: bool = False,
    new_project: bool = False,
    mode: str = "mark",
    sensitive_globs: tuple[str, ...] = DEFAULT_SENSITIVE_GLOBS,
) -> dict[str, Any]:
    """Compute objective minimum task size and whether independent peer audit is required."""
    floor = "small"
    need_audit = False
    signals: list[str] = []

    def bump(target: str, reason: str) -> None:
        nonlocal floor
        signals.append(reason)
        if LEVELS[target] > LEVELS[floor]:
            floor = target

    clean_dirs = [d.strip().replace("\\", "/").strip("/") for d in (dirs or []) if d and d.strip()]
    clean_files = [f.strip().replace("\\", "/").strip("/") for f in (files or []) if f and f.strip()]

    if len(clean_dirs) >= 4:
        bump("large", f"dirs={len(clean_dirs)}>=4")
    elif len(clean_dirs) >= 2:
        bump("medium", f"dirs={len(clean_dirs)}>=2")

    if len(clean_files) >= 11:
        bump("large", f"files={len(clean_files)}>=11")
    elif len(clean_files) >= 4:
        bump("medium", f"files={len(clean_files)}>=4")

    if est_hours is not None and est_hours > 4.0:
        bump("large", f"est_hours={est_hours}>4")

    if cross_project:
        bump("large", "cross_project=True")
    if new_project:
        bump("large", "new_project=True")

    hit_paths = [p for p in [*clean_dirs, *clean_files] if _matches_sensitive(p, sensitive_globs)]
    if hit_paths:
        need_audit = True
        bump("medium", f"sensitive={hit_paths[0]}")

    verdict = "ok"
    if declared_size is None:
        verdict = "no_size"
    else:
        norm_size = declared_size.strip().lower()
        if norm_size not in LEVELS:
            raise ValueError(f"Unknown task size {declared_size!r}; expected small | medium | large")
        if LEVELS[norm_size] < LEVELS[floor]:
            if mode == "block":
                raise ValueError(
                    f"Declared size {norm_size!r} is below objective floor {floor!r} ({', '.join(signals)})"
                )
            verdict = "below_floor"

    return {
        "declared": declared_size,
        "floor": floor,
        "need_audit": need_audit,
        "signals": signals,
        "verdict": verdict,
    }


def check_mid_shift_upgrade(
    *,
    declared_dirs: list[str],
    touched_files: list[str],
    sensitive_globs: tuple[str, ...] = DEFAULT_SENSITIVE_GLOBS,
) -> dict[str, Any] | None:
    """Detect mid-shift scope escape or sensitive file edits on delivery."""
    outside: list[str] = []
    sensitive: list[str] = []
    norm_dirs = [_fold(d.strip().replace("\\", "/").strip("/")) for d in declared_dirs if d.strip()]

    for raw in touched_files:
        rel = raw.strip().replace("\\", "/").strip("/")
        if not rel:
            continue
        if _matches_sensitive(rel, sensitive_globs):
            sensitive.append(rel)
        top = _fold(rel.split("/")[0])
        if top in ("docs", "data"):
            continue
        if norm_dirs and not any(_fold(rel) == d or _fold(rel).startswith(d + "/") for d in norm_dirs):
            outside.append(rel)

    if not outside and not sensitive:
        return None
    return {
        "kind": "size_upgrade",
        "floor": "medium",
        "need_review": True,
        "outside": outside,
        "sensitive": sensitive,
    }
