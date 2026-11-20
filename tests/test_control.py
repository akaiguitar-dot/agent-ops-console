"""Pure policy tests and real stdin/stdout hook subprocess integration."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
import ops_core
from ops_core.control import check_write
from ops_core import ledger
from ops_core.runtime.guard import ExternalCallBlocked

_REAL_POPEN = subprocess.Popen
ROOT = Path(os.environ.get("OPS_CORE_RELEASE_ROOT", Path(__file__).resolve().parent.parent))
HOOK = ROOT / "examples" / "hooks" / "claude_code_pretooluse.py"
DRIVE = chr(67) + ":" + "/"  # Synthetic Windows paths, not machine locations.


def held(scope, **values):
    return dict(holder="human", scope=scope, item_id="item-1", holder_who="Local Owner",
                since="2026-01-01", **values)


@pytest.mark.parametrize("path,scope,deny", [
    ("/work/a.py", "/work", True), ("/work", "/work", True),
    ("/work-other/a.py", "/work", False), ("/WORK/a.py", "/work", False),
    ("/elsewhere/a.py", "/", True), ("/work/../elsewhere/a.py", "/work", False),
    ("/work/new/deep/file.py", "/work", True),
    (DRIVE + "WORK/a.py", DRIVE.lower() + "work", True),
    (DRIVE + "work-other/a.py", DRIVE + "work", False),
    (DRIVE + "work/../elsewhere/a.py", DRIVE + "work", False),
    (DRIVE + "a.py", DRIVE, True),
    ("//server/share/work/a.py", "//SERVER/share/work", True),
    ("//server/share/work/a.py", "//SERVER/share", True),
])
def test_scope_boundaries(path, scope, deny):
    assert check_write(path, [held([scope])])["allow"] is not deny


def test_pure_snapshot_and_switch_do_not_read_external_state(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Pure policy must not consult external state")
    monkeypatch.setattr(os, "getcwd", forbidden)
    monkeypatch.setattr(Path, "resolve", forbidden)
    monkeypatch.setattr(Path, "open", forbidden)
    monkeypatch.setattr(os, "getenv", forbidden)
    controls = [held(["/protected"])]
    before = json.dumps(controls)
    verdict = check_write("/protected/new.py", controls)
    assert verdict["allow"] is False
    assert verdict["item_id"] == "item-1" and verdict["holder_who"] == "Local Owner"
    assert "2026-01-01" in verdict["reason"]
    assert check_write(None, None, enabled=False)["allow"]
    assert json.dumps(controls) == before


def test_ai_holder_and_multiple_controls():
    ai = {**held(["/work"]), "holder": "ai"}
    assert check_write("/work/a.py", [ai])["allow"]
    assert not check_write("/work/a.py", [held(["/other"]), held(["/work"])])["allow"]


@pytest.mark.parametrize("path,controls", [
    ("relative.py", []), (None, []), ("/work/a.py", None),
    ("/work/a.py", [{} , None]), ("/work/a.py", [held("/work")]),
    ("/work/a.py", [held([None])]), ("C:relative.py", []),
])
def test_unreadable_or_invalid_snapshot_allows(path, controls):
    assert check_write(path, controls)["allow"]


@pytest.fixture
def hook(tmp_path, monkeypatch):
    tmp_path = tmp_path.resolve()
    # Isolated runner supplies the source import root only for source tests.
    # Installed tests execute the example itself and import solely from venv.
    runner = HOOK
    if os.environ.get("OPS_CORE_TEST_INSTALLED") != "1":
        runner = tmp_path / "run_hook.py"
        runner.write_text("import sys, runpy\nsys.path.insert(0, " +
                          repr(str(Path(ops_core.__file__).resolve().parent.parent)) +
                          ")\nrunpy.run_path(" + repr(str(HOOK)) + ", run_name='__main__')\n", encoding="utf-8")
    command = [sys.executable, "-I", "-X", "utf8", str(runner)]

    def hook_only(argv, *args, **kwargs):
        if argv != command or Path(kwargs.get("cwd", "")).resolve() != tmp_path.resolve():
            raise ExternalCallBlocked("Only the isolated example hook may run")
        return _REAL_POPEN(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", hook_only)

    def invoke(path=None, *, db=None, payload=None, raw=None, extra_env=None):
        env = dict(os.environ)
        for name in ("OPS_CORE_LEDGER_DB", "OPS_CORE_CONTROL_OFF", "PYTHONPATH", "PYTHONHOME"):
            env.pop(name, None)
        if db is not None:
            env["OPS_CORE_LEDGER_DB"] = str(db)
        env.update(extra_env or {})
        if raw is None:
            raw = json.dumps(payload if payload is not None else {
                "tool_name": "Edit", "tool_input": {"file_path": str(path)},
                "session_id": "local-test-session",
            }, ensure_ascii=False)
        result = subprocess.run(command, input=raw.encode("utf-8"), cwd=tmp_path,
                                env=env, capture_output=True, timeout=20,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
        assert result.stderr == b""
        return json.loads(result.stdout) if result.stdout.strip() else None
    return invoke


@pytest.fixture
def controlled(tmp_path):
    tmp_path = tmp_path.resolve()
    db = tmp_path / "ledger.db"
    folder = tmp_path / "local-work"
    folder.mkdir()
    item = ledger.task_add("code", "Local hook test", by="test", db=db)["item_id"]
    ledger.control_take(item, by="Local Owner", scope=[folder], db=db)
    return db, folder, item


def denied(output):
    return output is not None and output["hookSpecificOutput"]["permissionDecision"] == "deny"


@pytest.mark.parametrize("tool", ["Edit", "Write", "MultiEdit"])
def test_hook_denies_human_scope_and_allows_handback(hook, controlled, tool):
    db, folder, item = controlled
    payload = {"tool_name": tool, "tool_input": {"file_path": str(folder / "new" / "a.py")}}
    verdict = hook(db=db, payload=payload)
    assert denied(verdict)
    inner = verdict["hookSpecificOutput"]
    assert inner["hookEventName"] == "PreToolUse"
    assert item in inner["permissionDecisionReason"] and "Local Owner" in inner["permissionDecisionReason"]
    assert hook(folder.parent / "local-work-other" / "a.py", db=db) is None
    ledger.control_give(item, by="Local Owner", db=db)
    assert hook(db=db, payload=payload) is None


def test_hook_environment_and_meta_switch_have_positive_controls(hook, controlled):
    db, folder, _ = controlled
    path = folder / "a.py"
    assert denied(hook(path, db=db))
    assert hook(path, db=db, extra_env={"OPS_CORE_CONTROL_OFF": "1"}) is None
    assert denied(hook(path, db=db))
    ledger.switch(False, by="test", why="local rehearsal", db=db)
    assert hook(path, db=db) is None
    ledger.switch(True, by="test", why="resume", db=db)
    assert denied(hook(path, db=db))


def test_hook_missing_bad_database_never_creates_or_changes_files(hook, controlled, tmp_path):
    db, folder, _ = controlled
    missing = tmp_path / "missing" / "none.db"
    assert hook(folder / "a.py", db=missing) is None
    assert not missing.parent.exists()
    broken = tmp_path / "broken.db"
    broken.write_bytes(b"not a database")
    before = broken.read_bytes()
    assert hook(folder / "a.py", db=broken) is None
    assert broken.read_bytes() == before
    assert hook(folder / "a.py") is None
    assert denied(hook(folder / "a.py", db=db))


@pytest.mark.parametrize("raw", ["", "{", "[]", "null", "123", '{"tool_input": 7}',
                                     '{"tool_name":"Edit","tool_input":[]}'])
def test_hook_malformed_input_fails_open(hook, controlled, raw):
    assert hook(db=controlled[0], raw=raw) is None


def test_hook_relative_paths_use_explicit_event_cwd(hook, controlled):
    db, folder, _ = controlled
    payload = {"tool_name": "Write", "cwd": str(folder), "tool_input": {"file_path": "sub/a.py"}}
    assert denied(hook(db=db, payload=payload))
    payload.pop("cwd")
    assert hook(db=db, payload=payload) is None


def test_hook_read_and_shell_requests_are_outside_example_scope(hook, controlled):
    db, folder, _ = controlled
    for tool in ("Read", "Bash", "Unknown"):
        assert hook(db=db, payload={"tool_name": tool, "tool_input": {"file_path": str(folder / "a.py")}}) is None


def test_ledger_and_pure_policy_return_same_denial(controlled):
    db, folder, item = controlled
    row = ledger.control_show(item, db=db)
    assert ledger.check_write(folder / "a.py", db=db) == check_write(str(folder / "a.py"), [row])
