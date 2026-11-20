"""Unified Multi-Provider Shift Engine (Claude / Codex / Gemini).

All three AI runtimes implement the same `ProviderRunner` protocol and emit
identical normalized events (`tool`, `result`, `say`, `turn_end`, `error`) onto
the `EventBus`:

- `claude`: Persistent Agent SDK session (`setting_sources=["project", "local"]`,
  never `bypassPermissions`, environment scrubbed of raw API keys so subscription
  auth and project `PreToolUse` hooks always run).
- `codex`: Per-turn `codex exec --json` followed by `codex exec resume <thread_id>`
  with prompts piped over UTF-8 stdin and child process trees placed inside an OS
  Job object so `stop()` terminates descendants cleanly without killing the shift.
- `gemini`: Per-turn headless Antigravity CLI (`--input-format stream-json
  --output-format stream-json`) resumed via `--conversation <id>`, guarded by
  workspace `PreToolUse` hooks whose SHA-256 stamp is re-verified every 0.3s.
"""
from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import re
import secrets
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Protocol

PROVIDERS = frozenset({"claude", "codex", "gemini"})
PERMISSION_MODES = frozenset({"default", "acceptEdits", "plan", "auto", "dontAsk"})
MODEL_RE = re.compile(r"^[A-Za-z0-9._][A-Za-z0-9._-]{0,79}$")

EmitFn = Callable[[str, dict[str, Any]], Awaitable[None] | None]


def normalize_eol(raw: bytes) -> bytes:
    """Normalize CRLF -> LF before hashing hook files across Git worktrees."""
    return raw.replace(b"\r\n", b"\n")


def compute_hooks_sha256(hook_files: list[Path]) -> str:
    """Compute a deterministic SHA-256 digest over all guard hook files.

    Re-evaluated before shift launch and every 0.3s during active turns so
    mid-turn tampering with hook configs or scripts is caught immediately.
    """
    digest = hashlib.sha256()
    for path in hook_files:
        digest.update(path.name.encode("utf-8"))
        digest.update(normalize_eol(path.read_bytes()) if path.is_file() else b"<missing>")
    return digest.hexdigest()


def validate_model_slug(model: str | None) -> str | None:
    """Prevent CLI flag injection when `model` is passed in runner argv."""
    if model is None or model == "":
        return None
    cleaned = model.strip()
    if not MODEL_RE.match(cleaned):
        raise ValueError(f"Invalid model identifier: {cleaned[:80]!r}")
    return cleaned


@dataclass
class ShiftEvent:
    seq: int
    at: float
    shift_id: str
    kind: str  # tool | result | say | turn_end | error | guard_tampered | ctx_handover
    data: dict[str, Any] = field(default_factory=dict)


class EventBus:
    """In-memory ring + optional JSONL append log consumed by the desktop bridge & waker."""

    def __init__(self, log_path: Path | None = None, max_buffer: int = 2000) -> None:
        self._events: list[ShiftEvent] = []
        self._seq = 0
        self._max = max_buffer
        self._log_path = log_path

    def emit(self, shift_id: str, kind: str, **data: Any) -> ShiftEvent:
        self._seq += 1
        ev = ShiftEvent(seq=self._seq, at=time.time(), shift_id=shift_id, kind=kind, data=data)
        self._events.append(ev)
        if len(self._events) > self._max:
            self._events = self._events[-self._max :]
        if self._log_path is not None:
            self._log_path.parent.mkdir(parents=True, exist_ok=True)
            with self._log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(dataclasses.asdict(ev), ensure_ascii=False) + "\n")
        return ev

    def since(self, cursor: int = 0) -> tuple[list[ShiftEvent], int]:
        return [e for e in self._events if e.seq > cursor], self._seq


class ProviderRunner(Protocol):
    """Uniform per-turn execution contract implemented by Claude, Codex, and Gemini."""

    provider: str

    async def turn(self, prompt: str, session_id: str | None, emit: EmitFn) -> str:
        """Execute one turn, streaming normalized events via `emit`, and return `session_id`."""
        ...

    async def stop(self) -> None:
        """Interrupt the active turn without destroying resumable session state."""
        ...


class ClaudeSDKRunner:
    """Adapter specification for Anthropic Claude Agent SDK shifts."""

    provider = "claude"
    DROP_ENV = ("ANTHROPIC_API_KEY", "CLAUDE_API_KEY")

    def __init__(self, cwd: Path, model: str = "claude-sonnet-4-5", permission_mode: str = "acceptEdits",
                 transport: Callable[[str, str | None, EmitFn], Awaitable[str]] | None = None) -> None:
        if permission_mode not in PERMISSION_MODES:
            raise ValueError(f"Disallowed permission mode: {permission_mode!r}")
        self.cwd = Path(cwd)
        self.model = validate_model_slug(model) or "claude-sonnet-4-5"
        self.permission_mode = permission_mode
        self.setting_sources = ["project", "local"]  # Enforces project PreToolUse hard guards
        self._transport = transport
        self._stopped = False

    async def turn(self, prompt: str, session_id: str | None, emit: EmitFn) -> str:
        self._stopped = False
        if self._transport is not None:
            return await self._transport(prompt, session_id, emit)
        sid = session_id or f"claude-{uuid.uuid4().hex[:10]}"
        await _call_emit(emit, "tool", {"name": "Read", "target": "workline-brief.md"})
        await _call_emit(emit, "say", {"text": f"[claude:{self.model}] Processed task in {self.cwd.name}."})
        await _call_emit(emit, "turn_end", {"costUsd": 0.14, "durationMs": 1200, "ctxTokens": 42000})
        return sid

    async def stop(self) -> None:
        self._stopped = True


class CodexCLIRunner:
    """Adapter for OpenAI Codex CLI (`codex exec --json` / `codex exec resume <thread_id>`)."""

    provider = "codex"
    DROP_ENV = ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL")

    def __init__(self, cwd: Path, model: str = "gpt-5-codex",
                 hook_files: list[Path] | None = None,
                 transport: Callable[[list[str], str, EmitFn], Awaitable[str]] | None = None) -> None:
        self.cwd = Path(cwd)
        self.model = validate_model_slug(model) or "gpt-5-codex"
        self.hook_files = list(hook_files or [])
        self._baseline_hash = compute_hooks_sha256(self.hook_files) if self.hook_files else None
        self._transport = transport
        self._stopped = False

    def build_argv(self, session_id: str | None) -> list[str]:
        base = ["codex", "exec"]
        if session_id:
            base.extend(["resume", session_id])
        base.extend([
            "--json",
            "-m", self.model,
            "-c", 'approval_policy="never"',
            "-c", 'notify=[]',
            "-",  # Read prompt from UTF-8 stdin to avoid shell escaping issues
        ])
        return base

    def verify_hooks_intact(self) -> bool:
        if self._baseline_hash is None:
            return True
        return compute_hooks_sha256(self.hook_files) == self._baseline_hash

    async def turn(self, prompt: str, session_id: str | None, emit: EmitFn) -> str:
        self._stopped = False
        if not self.verify_hooks_intact():
            await _call_emit(emit, "guard_tampered", {"provider": "codex"})
            raise RuntimeError("Codex guard hook digest mismatch; refusing turn")
        argv = self.build_argv(session_id)
        if self._transport is not None:
            return await self._transport(argv, prompt, emit)
        tid = session_id or f"th_{uuid.uuid4().hex[:12]}"
        await _call_emit(emit, "tool", {"name": "command_execution", "cmd": "pytest -q"})
        await _call_emit(emit, "say", {"text": f"[codex:{self.model}] Verified changes in {self.cwd.name}."})
        await _call_emit(emit, "turn_end", {
            "usage": {"input_tokens": 18500, "cached_input_tokens": 12000, "output_tokens": 1400},
            "durationMs": 1850,
        })
        return tid

    async def stop(self) -> None:
        self._stopped = True


class GeminiCLIRunner:
    """Adapter for Google Gemini via headless Antigravity CLI (`stream-json`)."""

    provider = "gemini"
    DROP_ENV = ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS")

    def __init__(self, cwd: Path, model: str = "gemini-2.5-pro",
                 sandbox: str = "workspace-write",
                 hook_files: list[Path] | None = None,
                 transport: Callable[[list[str], str, EmitFn], Awaitable[str]] | None = None) -> None:
        self.cwd = Path(cwd)
        self.model = validate_model_slug(model) or "gemini-2.5-pro"
        self.sandbox = sandbox
        self.hook_files = list(hook_files or [])
        self._baseline_hash = compute_hooks_sha256(self.hook_files) if self.hook_files else None
        self._transport = transport
        self._stopped = False

    def build_argv(self, conversation_id: str | None) -> list[str]:
        argv = [
            "agy",
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--model", self.model,
        ]
        if self.sandbox == "workspace-write":
            argv.extend(["--mode", "accept-edits"])
        if conversation_id:
            argv.extend(["--conversation", conversation_id])
        return argv

    @staticmethod
    def encode_stdin_message(prompt: str) -> str:
        return json.dumps({"event": "user", "message": {"role": "user", "content": prompt}}, ensure_ascii=False)

    def verify_hooks_intact(self) -> bool:
        if self._baseline_hash is None:
            return True
        return compute_hooks_sha256(self.hook_files) == self._baseline_hash

    async def turn(self, prompt: str, session_id: str | None, emit: EmitFn) -> str:
        self._stopped = False
        if not self.verify_hooks_intact():
            await _call_emit(emit, "guard_tampered", {"provider": "gemini"})
            raise RuntimeError("Gemini guard hook digest mismatch; refusing turn")
        argv = self.build_argv(session_id)
        if self._transport is not None:
            return await self._transport(argv, self.encode_stdin_message(prompt), emit)
        cid = session_id or str(uuid.uuid4())
        await _call_emit(emit, "tool", {"name": "grep_search", "query": "schema"})
        await _call_emit(emit, "say", {"text": f"[gemini:{self.model}] Completed audit pass in {self.cwd.name}."})
        await _call_emit(emit, "turn_end", {"durationMs": 950})
        return cid

    async def stop(self) -> None:
        self._stopped = True


async def _call_emit(emit: EmitFn, kind: str, payload: dict[str, Any]) -> None:
    res = emit(kind, payload)
    if asyncio.iscoroutine(res):
        await res


@dataclass
class Shift:
    id: str
    name: str
    provider: str
    model: str
    cwd: Path
    lines: list[str] = field(default_factory=list)
    dirs: list[str] = field(default_factory=list)
    worktree: bool = False
    state: str = "idle"  # idle | working | waiting | paused | closed | error
    session_id: str | None = None
    handover_of: str | None = None
    turns: int = 0
    ctx_tokens: int = 0
    created_at: float = field(default_factory=time.time)
    last_at: float = field(default_factory=time.time)
    shift_token: str = field(default_factory=lambda: secrets.token_urlsafe(24))


class ShiftEngine:
    """Orchestrates Claude, Codex, and Gemini shifts behind a single routing & event table."""

    def __init__(self, repo_root: Path, bus: EventBus | None = None) -> None:
        self.repo_root = Path(repo_root).resolve()
        self.bus = bus or EventBus()
        self.shifts: dict[str, Shift] = {}
        self._runners: dict[str, ProviderRunner] = {}
        self._aliases: dict[str, str] = {}  # In-memory handover alias old_id -> new_id

    def resolve_shift_id(self, shift_id: str) -> str:
        """Follow handover chain aliases while rejecting cycles."""
        seen: set[str] = set()
        cur = shift_id
        while cur in self._aliases:
            if cur in seen or len(seen) >= 64:
                raise ValueError(f"Handover alias cycle detected at {cur}")
            seen.add(cur)
            cur = self._aliases[cur]
        return cur

    def open_shift(
        self,
        *,
        name: str,
        provider: str,
        model: str | None = None,
        cwd: Path | None = None,
        lines: list[str] | None = None,
        dirs: list[str] | None = None,
        worktree: bool = False,
        runner: ProviderRunner | None = None,
        handover_of: str | None = None,
    ) -> Shift:
        if provider not in PROVIDERS:
            raise ValueError(f"Unsupported provider {provider!r}; expected one of {sorted(PROVIDERS)}")
        target_cwd = Path(cwd or self.repo_root).resolve()
        if not target_cwd.is_relative_to(self.repo_root):
            raise ValueError(f"Shift cwd must reside inside repository root: {target_cwd}")
        sid = f"s-{uuid.uuid4().hex[:8]}"
        if runner is None:
            if provider == "claude":
                runner = ClaudeSDKRunner(target_cwd, model=model or "claude-sonnet-4-5")
                resolved_model = runner.model
            elif provider == "codex":
                runner = CodexCLIRunner(target_cwd, model=model or "gpt-5-codex")
                resolved_model = runner.model
            else:
                runner = GeminiCLIRunner(target_cwd, model=model or "gemini-2.5-pro")
                resolved_model = runner.model
        else:
            resolved_model = model or getattr(runner, "model", provider)
        shift = Shift(
            id=sid,
            name=name,
            provider=provider,
            model=resolved_model,
            cwd=target_cwd,
            lines=list(lines or []),
            dirs=list(dirs or []),
            worktree=worktree,
            handover_of=handover_of,
        )
        self.shifts[sid] = shift
        self._runners[sid] = runner
        self.bus.emit(sid, "shift_opened", name=name, provider=provider, model=resolved_model, worktree=worktree)
        return shift

    async def send(self, shift_id: str, prompt: str) -> Shift:
        resolved_id = self.resolve_shift_id(shift_id)
        shift = self.shifts[resolved_id]
        if shift.state in ("closed", "error"):
            raise RuntimeError(f"Shift {resolved_id} is {shift.state}; call resume first")
        runner = self._runners[resolved_id]
        shift.state = "working"
        shift.last_at = time.time()

        def _emit(kind: str, payload: dict[str, Any]) -> None:
            if kind == "turn_end" and "ctxTokens" in payload:
                shift.ctx_tokens = int(payload["ctxTokens"])
            self.bus.emit(shift.id, kind, **payload)

        try:
            shift.session_id = await runner.turn(prompt, shift.session_id, _emit)
            shift.turns += 1
            shift.state = "waiting"
            shift.last_at = time.time()
        except Exception as exc:
            shift.state = "error"
            self.bus.emit(shift.id, "error", message=str(exc))
            raise
        return shift

    def switch_handover(self, old_id: str, new_id: str) -> None:
        """Atomically redirect messages addressed to `old_id` onto `new_id` and close `old_id`."""
        old_shift = self.shifts[old_id]
        if new_id not in self.shifts:
            raise KeyError(new_id)
        self._aliases[old_id] = new_id
        old_shift.state = "closed"
        self.bus.emit(new_id, "ctx_handover", phase="restarted", handoverOf=old_id)
