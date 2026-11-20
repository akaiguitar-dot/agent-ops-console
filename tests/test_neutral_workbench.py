"""Run the local scripted walkthrough with real Git and no external service."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
import ops_core
from ops_core.runtime.guard import ExternalCallBlocked
from ops_core import ledger
from ops_core.workbench import git

ROOT = Path(os.environ.get("OPS_CORE_RELEASE_ROOT", Path(__file__).resolve().parent.parent))
EXAMPLE = ROOT / "examples/neutral-workbench"
_REAL_POPEN = subprocess.Popen


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def demo(tmp_path, monkeypatch):
    tmp_path = tmp_path.resolve()
    executable = shutil.which("git")
    assert executable, "Local Git is required for this example"
    script = EXAMPLE / "demo.py"
    if os.environ.get("OPS_CORE_TEST_INSTALLED") != "1":
        script = tmp_path / "run_demo.py"
        script.write_text("import sys, runpy\nsys.path[:0] = " +
                          repr([str(Path(ops_core.__file__).resolve().parent.parent), str(EXAMPLE)]) +
                          "\nrunpy.run_path(" + repr(str(EXAMPLE / "demo.py")) + ", run_name='__main__')\n", encoding="utf-8")
    cli = [sys.executable, "-X", "utf8", str(script), "--root", str(tmp_path / "cli-workspace")]
    def local_only(command, *args, **kw):
        if command == cli and Path(kw.get("cwd", "")).resolve() == tmp_path:
            return _REAL_POPEN(command, *args, **kw)
        target = Path(shutil.which(command[0]) or command[0]).resolve()
        if target != Path(executable).resolve() or not Path(kw.get("cwd", "")).resolve().is_relative_to(tmp_path):
            raise ExternalCallBlocked("Only local Git in the isolated demo may run")
        return _REAL_POPEN(command, *args, **kw)
    monkeypatch.setattr(subprocess, "Popen", local_only)
    engine = load("fake_engine", EXAMPLE / "fake_engine.py")
    monkeypatch.setitem(sys.modules, "fake_engine", engine)
    module = load("neutral_workbench_demo", EXAMPLE / "demo.py")
    module.test_cli_command = cli
    return module, engine, tmp_path


def test_complete_demo_keeps_human_edits_and_explains_every_step(demo):
    module, _, tmp = demo
    lines = []
    result = module.run_demo(tmp / "walkthrough", emit=lines.append)
    root = Path(result["root"])
    assert (root / "project/message.txt").read_text(encoding="utf-8") == result["final_text"]
    assert len(result["final_text"].splitlines()) == 2
    assert result["changed"] == ["message.txt"]
    assert len(result["rows"]) == 3
    assert all(row["ahead"] == 1 and row["dirty"] == 0 for row in result["rows"])
    steps = [line for line in lines if line[:1].isdigit()]
    assert len(steps) == 7 and all("因為" in line and "下一步" in line for line in steps)
    assert "被擋的危險動作：" in lines
    assert all("local-owner" not in line and "(send)" not in line for line in lines)
    assert len(result["blocked"]) == 5
    assert any("覆寫" in entry["action"] for entry in result["blocked"])
    assert any("部署" in entry["action"] for entry in result["blocked"])
    assert ledger.SQLiteLedgerStore(root / "ledger.db").verify_chain() == (True, "ok")
    task = ledger.task_show(result["item"], db=root / "ledger.db")
    assert task["control"]["holder"] == "ai"
    assert task["control"]["doc"]["last_handback"]["changed"] == ["message.txt"]
    code, history = git._git(root / "project", "log", "--oneline", root=root)
    assert code == 0 and len(history.splitlines()) == 3
    assert git.dirty(root / "project", root=root) == {}


def test_existing_folder_is_refused_without_changes(demo):
    _, engine, tmp = demo
    existing = tmp / "existing"
    existing.mkdir()
    sentinel = existing / "keep.txt"
    sentinel.write_text("keep")
    with pytest.raises(FileExistsError):
        engine.FakeEngine(existing)
    assert sentinel.read_text() == "keep" and list(existing.iterdir()) == [sentinel]


def test_outside_paths_and_dangerous_commands_do_not_mutate_fixture(demo):
    _, engine_module, tmp = demo
    engine = engine_module.FakeEngine(tmp / "bounds")
    outside = tmp / "outside.txt"
    outside.write_text("keep")
    before = engine._file("s-a").read_bytes()
    for name in ("../outside.txt", str(outside), ".git/config"):
        assert not engine.attempt("outside", "s-a", filename=name, text="bad")
    for action in ("deploy", "publish", "delete", "stop"):
        assert not engine.attempt(action, "s-a", action=action)
    assert outside.read_text() == "keep" and engine._file("s-a").read_bytes() == before
    assert git.compare_row(engine.worktrees["s-a"], root=engine.root)["ahead"] == 0
    with pytest.raises(engine_module.DemoBlocked):
        engine.human_edit("s-a", "bad")


def test_human_handoff_blocks_writes_and_merge_then_allows_commit(demo):
    _, engine_module, tmp = demo
    engine = engine_module.FakeEngine(tmp / "handoff")
    engine.dispatch("s-a", text="one\ntwo\n")
    engine.take("s-a")
    assert not engine.attempt("overwrite", "s-a", text="bad")
    with pytest.raises(engine_module.DemoBlocked):
        engine.merge("s-a")
    engine.human_edit("s-a", "human one\nhuman two\n")
    assert engine.give("s-a") == ["message.txt"]
    with pytest.raises(engine_module.DemoBlocked):
        engine.merge("s-a")
    engine.dispatch("s-a", action="commit")
    engine.merge("s-a")
    assert (engine.repo / "message.txt").read_text() == "human one\nhuman two\n"


def test_cli_runs_outside_repository_with_plain_language_output(demo):
    module, _, tmp = demo
    env = {k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "PYTHONHOME"}}
    result = subprocess.run(module.test_cli_command, cwd=tmp, env=env, capture_output=True,
                            timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    output = result.stdout.decode("utf-8")
    assert "7. 示範組長" in output and "人的兩行已保留" in output
    assert "被擋的危險動作" in output and "直接對外發布" in output
