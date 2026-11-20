"""C3: isolated local repositories and real linked worktrees, without a UI/ledger.

The shared offline fixture still blocks network and other process exits. This
file permits only the local git executable inside its own temporary directory.
"""
from pathlib import Path
import os
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from ops_core.workbench import git
from ops_core.runtime.guard import ExternalCallBlocked

_REAL_POPEN = subprocess.Popen
_GIT = shutil.which("git")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    assert _GIT, "git is required for the local worktree integration tests"
    isolated = tmp_path.resolve()

    def local_git_only(command, *args, **kwargs):
        executable = Path(command[0]).resolve() if Path(command[0]).is_absolute() else Path(shutil.which(command[0]) or command[0]).resolve()
        directory = Path(kwargs.get("cwd", "")).resolve()
        if executable != Path(_GIT).resolve() or not directory.is_relative_to(isolated):
            raise ExternalCallBlocked("only local git in the test directory is permitted")
        return _REAL_POPEN(command, *args, **kwargs)

    def command(cwd, *args, check=True):
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
        return subprocess.run([_GIT, "-c", "commit.gpgsign=false", *args], cwd=cwd, env=env,
                              capture_output=True, check=check,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "Popen", local_git_only)
        root = isolated / "project"
        root.mkdir()
        command(root, "init", "-q", "-b", "master")
        command(root, "config", "user.name", "Local Test")
        command(root, "config", "user.email", "test" + "@" + "example.invalid")
        (root / "a.txt").write_text("one\ntwo\n", encoding="utf-8")
        (root / "b.txt").write_text("before\n", encoding="utf-8")
        command(root, "add", "a.txt", "b.txt")
        command(root, "commit", "-q", "-m", "initial")
        worktree = root / "worktrees" / "candidate"
        command(root, "worktree", "add", "-q", "-b", "candidate", str(worktree))
        head = command(worktree, "rev-parse", "HEAD").stdout.decode().strip()
        yield SimpleNamespace(root=root, wt=worktree, head=head, command=command, outside=isolated)


def test_human_edit_and_new_file_exclude_unchanged_prior_dirt(repo):
    (repo.wt / "b.txt").write_text("pre-existing change\n")
    before = git.dirty(repo.wt, root=repo.root)
    (repo.wt / "a.txt").write_text("one\nhuman edit\n")
    (repo.wt / "new file.txt").write_text("new\n")
    assert git.changed_since(repo.wt, repo.head, before, root=repo.root) == ["a.txt", "new file.txt"]


def test_human_commit_and_second_edit_of_prior_dirty_file(repo):
    (repo.wt / "b.txt").write_text("prior edit\n")
    before = git.dirty(repo.wt, root=repo.root)
    (repo.wt / "a.txt").write_text("committed by human\n")
    repo.command(repo.wt, "add", "a.txt")
    repo.command(repo.wt, "commit", "-q", "-m", "human change")
    (repo.wt / "b.txt").write_text("second edit\n")
    assert git.changed_since(repo.wt, repo.head, before, root=repo.root) == ["a.txt", "b.txt"]


def test_preexisting_dirt_with_same_hash_is_not_counted(repo):
    (repo.wt / "a.txt").write_text("already changed\n")
    before = git.dirty(repo.wt, root=repo.root)
    assert git.changed_since(repo.wt, repo.head, before, root=repo.root) == []


def test_deleted_file_and_unchanged_preexisting_deletion(repo):
    (repo.wt / "b.txt").unlink()
    before = git.dirty(repo.wt, root=repo.root)
    assert before == {"b.txt": "deleted"}
    (repo.wt / "a.txt").unlink()
    assert git.changed_since(repo.wt, repo.head, before, root=repo.root) == ["a.txt"]


def test_committed_deletion_is_counted(repo):
    (repo.wt / "a.txt").unlink()
    repo.command(repo.wt, "add", "a.txt")
    repo.command(repo.wt, "commit", "-q", "-m", "remove file")
    assert git.changed_since(repo.wt, repo.head, {}, root=repo.root) == ["a.txt"]


@pytest.mark.parametrize("commit", [False, True])
def test_rename_preserves_both_paths(repo, commit):
    (repo.wt / "a.txt").rename(repo.wt / "renamed file.txt")
    repo.command(repo.wt, "add", "a.txt", "renamed file.txt")
    if commit:
        repo.command(repo.wt, "commit", "-q", "-m", "rename file")
    else:
        snapshot = git.dirty(repo.wt, root=repo.root)
        assert snapshot["a.txt"] == "deleted"
        assert len(snapshot["renamed file.txt"]) == 40
    assert git.changed_since(repo.wt, repo.head, {}, root=repo.root) == ["a.txt", "renamed file.txt"]
    row = git.compare_row(repo.wt, root=repo.root)
    assert row["files"] == [{"path": "renamed file.txt", "old_path": "a.txt", "add": "0", "del": "0"}]
    assert row["dirty"] == (0 if commit else 1)


def test_preexisting_dirt_that_is_restored_or_committed_counts(repo):
    (repo.wt / "a.txt").write_text("prior edit\n")
    before = git.dirty(repo.wt, root=repo.root)
    (repo.wt / "a.txt").write_text("one\ntwo\n")
    assert git.changed_since(repo.wt, repo.head, before, root=repo.root) == ["a.txt"]
    (repo.wt / "a.txt").write_text("prior edit\n")
    repo.command(repo.wt, "add", "a.txt")
    repo.command(repo.wt, "commit", "-q", "-m", "commit prior dirt")
    assert git.changed_since(repo.wt, repo.head, before, root=repo.root) == ["a.txt"]


def test_hashing_does_not_write_git_objects_or_refresh_index(repo):
    path = repo.wt / "new.txt"
    path.write_text("unique content not in the object store\n")
    digest = repo.command(repo.wt, "hash-object", "--no-filters", "--", "new.txt").stdout.decode().strip()
    assert repo.command(repo.wt, "cat-file", "-e", digest, check=False).returncode != 0
    index = Path(repo.command(repo.wt, "rev-parse", "--git-path", "index").stdout.decode().strip())
    if not index.is_absolute():
        index = repo.wt / index
    original = index.read_bytes()
    assert git.dirty(repo.wt, root=repo.root)["new.txt"] == digest
    git.diff(repo.wt, root=repo.root)
    git.compare_row(repo.wt, root=repo.root)
    assert index.read_bytes() == original
    assert repo.command(repo.wt, "cat-file", "-e", digest, check=False).returncode != 0


def test_diff_and_compare_are_task_independent(repo):
    (repo.wt / "a.txt").write_text("one\nchanged\n")
    repo.command(repo.wt, "add", "a.txt")
    repo.command(repo.wt, "commit", "-q", "-m", "change one file")
    (repo.wt / "b.txt").write_text("uncommitted\n")
    (repo.wt / "untracked.txt").write_text("new\n")
    result = git.diff(repo.wt, root=repo.root)
    assert "+changed" in result["diff"] and "-two" in result["diff"]
    assert result["untracked"] == ["untracked.txt"] and result["truncated"] is False
    short = git.diff(repo.wt, repo.head, root=repo.root, max_diff=8)
    assert short["diff"] == result["diff"][:8] and short["truncated"] is True
    row = git.compare_row(repo.wt, root=repo.root)
    assert row["branch"] == "candidate" and row["ahead"] == 1 and row["dirty"] == 2
    assert row["last"].endswith(" change one file")
    assert {f["path"] for f in row["files"]} == {"a.txt", "b.txt"}
    assert set(row) == {"worktree", "branch", "ahead", "files", "dirty", "last"}


@pytest.mark.parametrize("operation", ["dirty", "changed", "diff", "compare", "raw"])
def test_outside_root_path_is_rejected_before_git(repo, monkeypatch, operation):
    def unexpected(*args, **kwargs):
        pytest.fail("Git must not start for an outside directory")
    monkeypatch.setattr(subprocess, "run", unexpected)
    calls = {
        "dirty": lambda: git.dirty(repo.outside, root=repo.root),
        "changed": lambda: git.changed_since(repo.outside, repo.head, {}, root=repo.root),
        "diff": lambda: git.diff(repo.outside, root=repo.root),
        "compare": lambda: git.compare_row(repo.outside, root=repo.root),
        "raw": lambda: git._git(repo.outside, "status", root=repo.root),
    }
    with pytest.raises(ValueError):
        calls[operation]()


def test_relative_directory_and_missing_file_paths(repo):
    assert git.inside_root(repo.root, "worktrees/candidate") == repo.wt
    for path in (repo.wt / "missing", repo.wt / "a.txt", "../"):
        with pytest.raises(ValueError):
            git.inside_root(repo.root, path)


def test_git_failures_do_not_look_clean(repo):
    empty = repo.root / "not-a-repo"
    empty.mkdir()
    # A directory within a repo is valid Git cwd; use a separate empty root.
    with pytest.raises(git.GitError):
        git.dirty(repo.outside, root=repo.outside)
    with pytest.raises(git.GitError):
        git.changed_since(repo.wt, "does-not-exist", {}, root=repo.root)
    with pytest.raises(git.GitError):
        git.diff(repo.wt, "does-not-exist", root=repo.root)


def test_git_does_not_discover_a_repository_above_caller_root(repo):
    inner = repo.wt / "empty-root"
    inner.mkdir()
    with pytest.raises(git.GitError):
        git.dirty(inner, root=inner)


def test_hashing_rejects_a_parent_directory_resolved_outside_worktree(repo, monkeypatch):
    folder = repo.wt / "folder"
    folder.mkdir()
    (folder / "file.txt").write_text("inside\n")
    original = Path.resolve
    def resolve(path, *args, **kwargs):
        return repo.outside if path == folder else original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "resolve", resolve)
    with pytest.raises(git.GitError, match="outside the worktree"):
        git._path_hash(repo.wt, "folder/file.txt", root=repo.root)


@pytest.mark.parametrize("args", [("commit",), ("hash-object", "-w", "a.txt"), ("diff", "--output=some-file"), ("diff", "--ext-diff")])
def test_raw_runner_rejects_write_requests(repo, args):
    with pytest.raises(git.GitError):
        git._git(repo.wt, *args, root=repo.root)


def test_configured_external_helpers_are_not_run(repo):
    repo.command(repo.wt, "config", "diff.external", "must-not-be-launched")
    repo.command(repo.wt, "config", "core.fsmonitor", "must-not-be-launched")
    (repo.wt / "a.txt").write_text("edited\n")
    assert "a.txt" in git.dirty(repo.wt, root=repo.root)
    assert "+edited" in git.diff(repo.wt, root=repo.root)["diff"]


def test_nul_status_paths_preserve_tabs_and_newlines(repo, monkeypatch):
    names = ["space name", "tab\tname", "line\nname", "非英文"]
    monkeypatch.setattr(git, "_read", lambda *a, **k: "".join("?? " + n + "\0" for n in names))
    monkeypatch.setattr(git, "_path_hash", lambda *a, **k: "a" * 40)
    assert set(git.dirty(repo.wt, root=repo.root)) == set(names)


def test_windows_no_window_flag_and_optional_locks(repo, monkeypatch):
    captured = {}
    def fake_run(command, **kwargs):
        captured.update(command=command, **kwargs)
        return SimpleNamespace(returncode=0, stdout=b"ok\n")
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert git._git(repo.wt, "status", root=repo.root) == (0, "ok\n")
    assert captured["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)
    assert captured["env"]["GIT_OPTIONAL_LOCKS"] == "0"
    assert captured["env"]["GIT_CEILING_DIRECTORIES"] == str(repo.root.parent)
    assert "--no-optional-locks" in captured["command"]
