# Git workbench data

`ops_core.workbench.git` reads a local Git worktree. It does not create worktrees, stage files, commit, merge, fetch or store blobs. The application supplies an existing `root` directory and an existing worktree beneath it. Relative worktree paths are relative to `root`. Paths resolving outside that boundary are rejected before Git starts.

```python
from pathlib import Path
from ops_core.workbench.git import _git, dirty, changed_since, diff, compare_row

root = Path.cwd()
worktree = root / "worktrees" / "candidate"  # must already exist
code, head = _git(worktree, "rev-parse", "HEAD", root=root)
if code:
    raise RuntimeError("Cannot read worktree HEAD")
before = dirty(worktree, root=root)

# Save head.strip() and before, then let the user edit/commit in the worktree.
paths = changed_since(worktree, head.strip(), before, root=root)
patch = diff(worktree, head.strip(), root=root)
column = compare_row(worktree, root=root, base="master")
```

- `dirty`: path-to-blob-hash snapshot, including untracked files. Missing paths have the value `deleted`; a rename includes both old and new paths. Symlinks are hashed as link text, without reading their targets. Hashing does not use `-w` or clean filters.
- `changed_since`: net committed differences plus new/modified dirty paths and previously dirty paths that became clean. Pre-existing dirt with the same hash is excluded. It is a snapshot comparison, not a journal of every intermediate edit.
- `diff`: tracked patch, resolved base, truncation flag and untracked path list. Untracked file content is not added to the patch. The default patch limit is 120,000 characters.
- `compare_row`: `worktree`, `branch`, `ahead`, `files`, `dirty`, `last`. Numstat rows contain string values `add` and `del` (including `-` for binary files), `path`, and optionally `old_path`. A rename counts as one uncommitted entry. No task, provider, model, selection or translated UI fields are attached.

The default comparison uses the merge-base with `master`, or HEAD if that branch is absent. Supply `base="main"` for a different main branch. A supplied base must resolve to a commit. Filenames are parsed with NUL delimiters so spaces, tabs, newlines and non-ASCII names remain intact.

Invalid/outside/missing directories raise `ValueError`. Failed Git reads and unsupported dirty directories/submodules raise `GitError`, rather than masquerading as a clean snapshot. The helper uses a timeout and the Windows no-window flag. Optional index writes, filesystem monitor helpers, external diffs and text conversion are disabled for these queries.

This is a directory and command boundary, not an OS sandbox. Linked worktree metadata may live in the common repository. Applications must provide trusted root configuration and their own process/filesystem isolation for untrusted repositories or executables.
