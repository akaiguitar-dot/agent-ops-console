"""Read-only local Git data for a caller-owned root.

Example: snapshot = dirty(worktree, root=root); record the current HEAD, then
call changed_since(worktree, head, snapshot, root=root) after a handoff.
Renames report both old and new paths. Unchanged pre-existing dirt is excluded.
No task records, UI strings, global project configuration or network are used.
Errors raise GitError instead of reporting a failed query as a clean tree.
"""
from __future__ import annotations

import os
from pathlib import Path, PurePosixPath
import re
import subprocess
from typing import Mapping

GIT_TIMEOUT = 15
MAX_DIFF = 120_000
_READ_COMMANDS = {"rev-parse", "status", "diff", "merge-base", "rev-list", "log", "ls-files", "hash-object"}
_OID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


class GitError(RuntimeError):
    """A local read failed, or the requested operation is not read-only."""


def inside_root(root, directory) -> Path:
    """Accept an existing directory within root; resolve symlinks before checking.

    Relative directory paths are relative to root, not the process directory.
    """
    try:
        base = Path(root).resolve(strict=True)
        path = Path(directory)
        path = (path if path.is_absolute() else base / path).resolve(strict=True)
        if not base.is_dir() or not path.is_dir() or not path.is_relative_to(base):
            raise ValueError("directory must exist within root")
        return path
    except (OSError, RuntimeError, TypeError, ValueError) as error:
        raise ValueError("directory must exist within root") from error


def _git(worktree, *args: str, root, input_data: bytes | None = None) -> tuple[int, str]:
    """Run a permitted read with no Windows console and no optional index writes.

    The root check is a directory boundary, not an OS security sandbox. Git
    metadata for a linked worktree may reside in its common repository.
    """
    directory = inside_root(root, worktree)
    if not args or args[0] not in _READ_COMMANDS:
        raise GitError("only read-only Git queries are permitted")
    if any(a in {"-w", "--ext-diff", "--textconv", "--output"} or a.startswith("--output=") for a in args[1:]):
        raise GitError("Git writes and external diff helpers are not permitted")
    if args[0] == "hash-object" and any(a.startswith("-w") for a in args[1:]):
        raise GitError("writing Git objects is not permitted")
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT="0", GIT_CEILING_DIRECTORIES=str(Path(root).resolve().parent))
    command = ["git", "--no-optional-locks", "-c", "core.quotepath=off", "-c", "core.fsmonitor=false"]
    if args[0] == "diff":
        command += ["diff", "--no-ext-diff", "--no-textconv", *args[1:]]
    else:
        command += list(args)
    try:
        result = subprocess.run(command, cwd=str(directory), input=input_data, capture_output=True,  # popup-scan: allow standalone oss package
                                timeout=GIT_TIMEOUT, env=env,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as error:
        return 1, type(error).__name__
    return result.returncode, result.stdout.decode("utf-8", "surrogateescape")


def _read(worktree, *args, root) -> str:
    code, output = _git(worktree, *args, root=root)
    if code:
        raise GitError(f"git {args[0]} failed (exit {code})")
    return output


def _revision(worktree, revision, *, root) -> str:
    if not isinstance(revision, str) or not revision or revision.startswith("-") or "\0" in revision:
        raise ValueError("base must identify a commit")
    result = _read(worktree, "rev-parse", "--verify", "--end-of-options", revision + "^{commit}", root=root).strip()
    if not _OID.fullmatch(result):
        raise GitError("base did not resolve to one commit")
    return result


def _path_hash(worktree: Path, name: str, *, root) -> str:
    relative = PurePosixPath(name)
    if not name or relative.is_absolute() or Path(name).is_absolute() or ".." in relative.parts:
        raise GitError("unexpected Git path")
    path = worktree / name
    if not path.parent.resolve().is_relative_to(worktree):
        raise GitError("Git path traverses a directory outside the worktree")
    if path.is_symlink():
        # Hash the link text, never follow it to read a file outside root.
        code, value = _git(worktree, "hash-object", "--stdin", root=root,
                           input_data=os.fsencode(os.readlink(path)))
    elif not path.exists():
        return "deleted"
    elif path.is_file():
        code, value = _git(worktree, "hash-object", "--no-filters", "--", name, root=root)
    else:
        raise GitError("dirty directories/submodules require a dedicated adapter")
    value = value.strip()
    if code or not _OID.fullmatch(value):
        raise GitError("Git content hashing failed")
    return value


def _dirty_snapshot(worktree, *, root) -> tuple[dict[str, str], int]:
    directory = inside_root(root, worktree)
    parts = _read(directory, "status", "--porcelain=v1", "-z", "--untracked-files=all", root=root).split("\0")
    files, index, records = {}, 0, 0
    while index < len(parts):
        entry = parts[index]
        index += 1
        if not entry:
            continue
        if len(entry) < 4 or entry[2] != " ":
            raise GitError("malformed Git status record")
        records += 1
        status, name = entry[:2], entry[3:]
        if "R" in status or "C" in status:
            if index >= len(parts) or not parts[index]:
                raise GitError("missing rename/copy source")
            old_name = parts[index]
            index += 1
            if "R" in status:
                files[old_name] = _path_hash(directory, old_name, root=root)
        files[name] = _path_hash(directory, name, root=root)
    return dict(sorted(files.items())), records


def dirty(worktree, *, root) -> dict[str, str]:
    """Map dirty/untracked paths to blob hashes; deleted/renamed-away paths to deleted.

    Porcelain NUL records preserve spaces, tabs, newlines and non-ASCII names.
    hash-object never uses -w and never stores file content in the object store.
    """
    return _dirty_snapshot(worktree, root=root)[0]


def changed_since(worktree, base_head: str | None, base_dirty: Mapping[str, str], *, root) -> list[str]:
    """Committed, modified, deleted, restored and new paths since a saved snapshot."""
    directory = inside_root(root, worktree)
    changed = set()
    if base_head:
        base = _revision(directory, base_head, root=root)
        output = _read(directory, "diff", "--no-renames", "--name-only", "-z", base, "HEAD", "--", root=root)
        changed.update(path for path in output.split("\0") if path)
    now = dirty(directory, root=root)
    changed.update(path for path, digest in now.items() if base_dirty.get(path) != digest)
    changed.update(path for path in base_dirty if path not in now)
    return sorted(changed)


def _base(worktree, base, *, root) -> str:
    if base is not None:
        return _revision(worktree, base, root=root)
    code, output = _git(worktree, "merge-base", "HEAD", "master", root=root)
    return output.strip() if code == 0 else _revision(worktree, "HEAD", root=root)


def diff(worktree, base: str | None = None, *, root, max_diff: int = MAX_DIFF) -> dict:
    """A bounded tracked diff plus NUL-safe untracked paths; no external helpers."""
    if max_diff < 0:
        raise ValueError("max_diff must be nonnegative")
    directory = inside_root(root, worktree)
    resolved = _base(directory, base, root=root)
    text = _read(directory, "diff", "--no-color", resolved, "--", root=root)
    untracked = _read(directory, "ls-files", "--others", "--exclude-standard", "-z", root=root)
    return {"worktree": str(directory), "base": resolved, "diff": text[:max_diff],
            "truncated": len(text) > max_diff, "untracked": sorted(p for p in untracked.split("\0") if p)[:500]}


def compare_row(worktree, *, root, base: str | None = None) -> dict:
    """Branch, commits ahead of merge-base, numstat, dirty count and last commit.

    The default compares with master when present, otherwise HEAD. Pass base
    explicitly for a different main branch. No task/provider/picked data is read.
    """
    directory = inside_root(root, worktree)
    resolved = _base(directory, base, root=root)
    if base is not None:
        resolved = _read(directory, "merge-base", "HEAD", resolved, root=root).strip()
    branch = _read(directory, "rev-parse", "--abbrev-ref", "HEAD", root=root).strip()
    ahead = _read(directory, "rev-list", "--count", resolved + "..HEAD", root=root).strip()
    parts = _read(directory, "diff", "--numstat", "-z", resolved, "--", root=root).split("\0")
    files, index = [], 0
    while index < len(parts):
        entry = parts[index]
        index += 1
        if not entry:
            continue
        added, removed, name = entry.split("\t", 2)
        row = {"path": name, "add": added, "del": removed}
        if not name:
            if index + 1 >= len(parts) or not parts[index] or not parts[index + 1]:
                raise GitError("malformed rename numstat")
            row["old_path"], row["path"] = parts[index:index + 2]
            index += 2
        files.append(row)
    last = _read(directory, "log", "-1", "--format=%h %s", "HEAD", root=root).strip()
    # A rename is one uncommitted entry, even though its snapshot has two paths.
    _, count = _dirty_snapshot(directory, root=root)
    return {"worktree": str(directory), "branch": branch, "ahead": int(ahead),
            "files": files[:300], "dirty": count, "last": last}
