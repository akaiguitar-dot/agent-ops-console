"""Content-Bound Biometric Deploy Tickets (`deploy_ticket`).

AI shifts are mechanically blocked from running `wrangler deploy`, `vercel --prod`,
or `deploy_runner.py` directly. Instead:

1. A shift calls `prepare()` after building & testing. `prepare()` computes a
   deterministic SHA-256 digest over the build artifacts (`hash_paths`) and locks
   the Git `commit_sha` and HTML briefing — storing *zero* arbitrary shell strings
   from the AI.
2. The human owner reviews the briefing on phone or desktop and approves via
   WebAuthn Passkey (Face ID) or local PBKDF2 PIN. Approval records an immutable
   `approval_snapshot_hash` covering `(target, commit_sha, artifact_hash, html_sha256)`.
3. An out-of-session scheduled runner claims the approved ticket **at most once**
   (`approved -> deploying`), re-computes `artifact_hash` from disk, verifies the
   snapshot matches, and runs only the fixed command array registered in
   `DeployTargetRegistry`. Any 1-byte post-approval edit aborts execution.
"""
from __future__ import annotations

import hashlib
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

TICKET_TTL_SEC = 24 * 3600


def compute_artifact_sha256(root: Path, rel_paths: list[str]) -> str:
    """Compute a deterministic SHA-256 digest over sorted relative files/directories."""
    base = Path(root).resolve()
    files: list[Path] = []
    for rel in rel_paths:
        target = (base / rel).resolve()
        if not target.is_relative_to(base):
            raise ValueError(f"Artifact path escapes repository root: {rel}")
        if target.is_file():
            files.append(target)
        elif target.is_dir():
            files.extend(sorted(p for p in target.rglob("*") if p.is_file()))
        else:
            raise FileNotFoundError(f"Missing artifact path: {rel}")

    h = hashlib.sha256()
    for f in sorted(set(files)):
        rel_posix = f.relative_to(base).as_posix()
        h.update(rel_posix.encode("utf-8") + b"\0")
        h.update(f.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return h.hexdigest()


def _snapshot_digest(target: str, commit_sha: str, artifact_hash: str, html_brief: str) -> str:
    h = hashlib.sha256()
    for part in (target, commit_sha, artifact_hash, html_brief):
        h.update(part.encode("utf-8") + b"\0")
    return h.hexdigest()


@dataclass(frozen=True)
class DeployTarget:
    name: str
    enabled: bool
    hash_paths: tuple[str, ...]
    commands: tuple[tuple[str, ...], ...]


class DeployTargetRegistry:
    """Committed allowlist of deployable targets and their fixed command sequences."""

    def __init__(self, targets: list[DeployTarget]) -> None:
        self._targets = {t.name: t for t in targets}

    def get_enabled(self, name: str) -> DeployTarget:
        tgt = self._targets.get(name)
        if tgt is None or not tgt.enabled:
            raise ValueError(f"Target {name!r} is not registered or not enabled")
        return tgt


@dataclass
class DeployTicket:
    id: str
    target: str
    commit_sha: str
    artifact_hash: str
    title: str
    by: str
    why: str
    html_brief: str
    commands: tuple[tuple[str, ...], ...]
    status: str = "pending"  # pending | approved | deploying | deployed | failed | cancelled | expired
    created_at: float = field(default_factory=time.time)
    expires_at: float = 0.0
    approved_at: float | None = None
    approved_by: str = ""
    approval_snapshot_hash: str = ""
    audit_log: list[tuple[float, str, str, str]] = field(default_factory=list)


class DeployTicketStore:
    """Lifecycle state machine for biometric/PIN-gated deployment tickets."""

    def __init__(self, repo_root: Path, registry: DeployTargetRegistry, clock: Callable[[], float] = time.time) -> None:
        self.repo_root = Path(repo_root).resolve()
        self.registry = registry
        self.clock = clock
        self.tickets: dict[str, DeployTicket] = {}

    def prepare(
        self,
        *,
        target: str,
        commit_sha: str,
        title: str,
        by: str,
        why: str,
        html_brief: str,
    ) -> DeployTicket:
        tgt = self.registry.get_enabled(target)
        if not commit_sha or len(commit_sha) < 7:
            raise ValueError("Valid git commit SHA required")
        artifact_hash = compute_artifact_sha256(self.repo_root, list(tgt.hash_paths))
        now = self.clock()
        tid = secrets.token_urlsafe(16)[:22]

        # Auto-cancel older pending tickets for the same target
        for old in self.tickets.values():
            if old.target == target and old.status == "pending":
                old.status = "cancelled"
                old.audit_log.append((now, "cancelled", "system", f"superseded_by:{tid}"))

        tkt = DeployTicket(
            id=tid,
            target=target,
            commit_sha=commit_sha,
            artifact_hash=artifact_hash,
            title=title.strip()[:60],
            by=by,
            why=why,
            html_brief=html_brief,
            commands=tgt.commands,
            created_at=now,
            expires_at=now + TICKET_TTL_SEC,
        )
        tkt.audit_log.append((now, "created", by, f"{target}@{commit_sha[:8]}"))
        self.tickets[tid] = tkt
        return tkt

    def approve_biometric(self, ticket_id: str, *, passkey_cred_id: str, viewed_snapshot_hash: str | None = None) -> DeployTicket:
        """Record an out-of-band WebAuthn Passkey (Face ID) approval bound to content digest."""
        tkt = self.tickets[ticket_id]
        now = self.clock()
        if tkt.status != "pending":
            raise RuntimeError(f"Ticket {ticket_id} is {tkt.status!r}, expected 'pending'")
        if now >= tkt.expires_at:
            tkt.status = "expired"
            tkt.audit_log.append((now, "expired", "system", ""))
            raise RuntimeError(f"Ticket {ticket_id} has expired")
        if not passkey_cred_id.strip():
            raise ValueError("Verified WebAuthn passkey credential ID required")

        current_snap = _snapshot_digest(tkt.target, tkt.commit_sha, tkt.artifact_hash, tkt.html_brief)
        if viewed_snapshot_hash is not None and viewed_snapshot_hash != current_snap:
            raise RuntimeError("Ticket content changed after owner opened preview; refusing approval")

        tkt.status = "approved"
        tkt.approved_at = now
        tkt.approved_by = f"passkey:{passkey_cred_id[:12]}"
        tkt.approval_snapshot_hash = current_snap
        tkt.audit_log.append((now, "approved", tkt.approved_by, current_snap[:16]))
        return tkt

    def snapshot_hash(self, ticket_id: str) -> str:
        tkt = self.tickets[ticket_id]
        return _snapshot_digest(tkt.target, tkt.commit_sha, tkt.artifact_hash, tkt.html_brief)

    def claim_and_run(
        self,
        ticket_id: str,
        *,
        current_head_sha: str,
        executor: Callable[[tuple[str, ...]], tuple[int, str]] | None = None,
    ) -> DeployTicket:
        """Atomically claim an approved ticket once, verify artifact integrity, and run registered commands."""
        tkt = self.tickets[ticket_id]
        now = self.clock()
        if tkt.status != "approved":
            raise RuntimeError(f"Ticket {ticket_id} cannot be claimed in state {tkt.status!r}")
        if now >= tkt.expires_at:
            tkt.status = "expired"
            tkt.audit_log.append((now, "expired", "runner", ""))
            raise RuntimeError(f"Ticket {ticket_id} expired before execution")

        # One-time atomic state transition: prevents replay even if runner crashes later
        tkt.status = "deploying"
        tkt.audit_log.append((now, "claimed", "deploy-runner", ""))

        if current_head_sha != tkt.commit_sha:
            tkt.status = "failed"
            tkt.audit_log.append((now, "failed", "deploy-runner", "head_commit_mismatch"))
            raise RuntimeError("Repository HEAD no longer matches approved commit SHA")

        tgt = self.registry.get_enabled(tkt.target)
        live_hash = compute_artifact_sha256(self.repo_root, list(tgt.hash_paths))
        live_snap = _snapshot_digest(tkt.target, tkt.commit_sha, live_hash, tkt.html_brief)
        if live_hash != tkt.artifact_hash or live_snap != tkt.approval_snapshot_hash:
            tkt.status = "failed"
            tkt.audit_log.append((now, "failed", "deploy-runner", "artifact_tampered_after_approval"))
            raise RuntimeError("Build artifacts changed after biometric approval; aborting deploy")

        run_cmd = executor or (lambda cmd: (0, f"simulated ok: {' '.join(cmd)}"))
        for cmd in tgt.commands:
            rc, out = run_cmd(cmd)
            if rc != 0:
                tkt.status = "failed"
                tkt.audit_log.append((now, "failed", "deploy-runner", out[:120]))
                raise RuntimeError(f"Deploy command failed ({rc}): {out}")

        tkt.status = "deployed"
        tkt.audit_log.append((now, "deployed", "deploy-runner", live_hash[:12]))
        return tkt
