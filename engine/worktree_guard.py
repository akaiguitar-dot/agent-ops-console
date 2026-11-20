"""Directory-overlap detector & automatic Git worktree isolation (`worktree_guard`).

Rule: Only one live shift may edit a given code directory on the main working tree
at a time. When a second shift declares overlapping code directories (or collides
with fresh file claims in the session lock table):
- `mark` mode logs a warning and lets the shift launch;
- `block` mode automatically isolates Claude shifts into a dedicated Git worktree,
  or raises `PolicyReject` when worktree branching is unavailable (e.g., forked session).
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

MODES = ("off", "mark", "block")
TTL_MIN_DEFAULT = 180
NON_CODE_ROOTS = ("docs", "data", "logs", "tmp", "deliverables", "archive", ".git")


class PolicyReject(ValueError):
    """Raised in `block` mode when an overlapping shift cannot be auto-isolated."""


def _fold(path_text: str) -> str:
    return path_text.casefold() if os.name == "nt" else path_text


def norm_code_dir(raw: Any, repo: Path) -> str | None:
    text = str(raw or "").strip().strip("\"'").replace("\\", "/")
    if not text:
        return None
    root = Path(repo).resolve().as_posix().rstrip("/")
    if re.match(r"^[A-Za-z]:/", text) or text.startswith("/"):
        if _fold(text) == _fold(root) or not _fold(text).startswith(_fold(root) + "/"):
            return None
        text = text[len(root) + 1 :]
    text = re.sub(r"^(\./)+", "", re.sub(r"/+", "/", text)).rstrip("/")
    if not text or ".." in text.split("/"):
        return None
    if _fold(text.split("/")[0]) in {_fold(x) for x in NON_CODE_ROOTS}:
        return None
    return text


def parse_code_dirs(value: Any, repo: Path) -> list[str]:
    if isinstance(value, str):
        value = re.split(r"[,;\n]+", value)
    out: list[str] = []
    for item in (value if isinstance(value, (list, tuple)) else []):
        normed = norm_code_dir(item, repo)
        if normed and _fold(normed) not in {_fold(x) for x in out}:
            out.append(normed)
    return out[:12]


def dirs_overlap(a: str, b: str) -> bool:
    fa, fb = _fold(a), _fold(b)
    return fa == fb or fa.startswith(fb + "/") or fb.startswith(fa + "/")


def _first_overlap(dirs: list[str], candidate: str) -> str | None:
    return next((d for d in dirs if dirs_overlap(d, candidate)), None)


def lock_holders(lock_file: Path, repo: Path, dirs: list[str], self_names: set[str], now: float | None = None) -> list[dict[str, str]]:
    try:
        data = json.loads(Path(lock_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    try:
        ttl = int(data.get("ttlMinutes") or TTL_MIN_DEFAULT)
    except (TypeError, ValueError):
        ttl = TTL_MIN_DEFAULT
    labels = data.get("labels") or {}
    ts = now if now is not None else time.time()
    seen: dict[str, dict[str, str]] = {}
    for rel, entry in (data.get("files") or {}).items():
        try:
            if ts - float(entry.get("at", 0)) >= ttl * 60:
                continue
        except (TypeError, ValueError):
            continue
        normed = norm_code_dir(rel, repo)
        hit = _first_overlap(dirs, normed) if normed else None
        if not hit:
            continue
        sess = str(entry.get("session") or "?")
        who = labels.get(sess) or (sess[:8] if len(sess) > 12 else sess)
        if who in self_names or who in seen:
            continue
        seen[who] = {"who": who, "dir": hit, "via": "lock", "file": rel}
    return list(seen.values())


def shift_holders(live_shifts: list[Any], dirs: list[str], self_names: set[str],
                  exclude_ids: set[str], now: float | None = None, ttl_min: int = TTL_MIN_DEFAULT) -> list[dict[str, str]]:
    ts = now if now is not None else time.time()
    out: list[dict[str, str]] = []
    for s in live_shifts:
        if getattr(s, "id", "") in exclude_ids or getattr(s, "name", "") in self_names:
            continue
        if getattr(s, "state", "") in ("closed", "error") or getattr(s, "worktree", False):
            continue
        if ts - float(getattr(s, "last_at", 0) or 0) >= ttl_min * 60:
            continue
        for s_dir in (getattr(s, "dirs", None) or []):
            hit = _first_overlap(dirs, s_dir)
            if hit:
                out.append({"who": s.name, "dir": hit, "via": "shift", "file": s_dir})
                break
    return out


def check_worktree_overlap(
    body: dict[str, Any],
    *,
    provider: str,
    live_shifts: list[Any],
    repo: Path,
    mode: str = "block",
    lock_file: Path | None = None,
    allow_worktree_providers: frozenset[str] = frozenset({"claude", "codex", "gemini"}),
    now: float | None = None,
) -> dict[str, Any]:
    """Inspect directory collisions before launching a shift."""
    if mode not in MODES or mode == "off" or body.get("worktree") or body.get("profile") == "architect":
        return {"worktree": bool(body.get("worktree")), "dirs": parse_code_dirs(body.get("dirs"), repo), "warning": None}
    if provider in ("codex", "gemini") and body.get("sandbox") == "read-only":
        return {"worktree": False, "dirs": [], "warning": None}

    dirs = parse_code_dirs(body.get("dirs"), repo)
    if not dirs:
        return {"worktree": False, "dirs": [], "warning": None}

    self_names = {str(body.get("name") or "").strip()} - {""}
    holders = shift_holders(live_shifts, dirs, self_names, set(), now=now)
    if lock_file is not None:
        seen_who = {h["who"] for h in holders}
        for h in lock_holders(lock_file, repo, dirs, self_names, now=now):
            if h["who"] not in seen_who:
                holders.append(h)

    if not holders:
        return {"worktree": False, "dirs": dirs, "warning": None}

    summary = ", ".join(f"{h['who']} ({h['dir']})" for h in holders)
    if mode == "mark":
        return {"worktree": False, "dirs": dirs, "warning": f"Directory overlap detected with {summary}"}

    if body.get("forkFrom") or provider not in allow_worktree_providers:
        raise PolicyReject(f"Code directory locked by {summary}; wait for release or enable worktree isolation.")

    return {
        "worktree": True,
        "dirs": dirs,
        "warning": f"Auto-isolated into Git worktree due to active overlap with {summary}",
    }
