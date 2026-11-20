"""發行前守門:包內(不含 tests)不得出現私有路徑、專案名、審查班來歷字樣。
狀態識別字已改為中性名稱(awaiting_owner、waiting_owner、kind "owner"),沒有例外。"""
import ast
import importlib
import pkgutil
import re
from pathlib import Path
import ops_core
from ops_core.release_check import scan_text

ROOT = Path(ops_core.__file__).resolve().parent


def test_package_has_no_private_names():
    hits = []
    for d in (ROOT,):
        for p in d.rglob("*"):
            if p.suffix not in (".py", ".json", ".md") or "__pycache__" in p.parts:
                continue
            for n, ln in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                if scan_text(ln):
                    hits.append(f"{p.relative_to(ROOT)}:{n}")
    assert not hits, hits


def test_all_package_modules_use_the_namespace():
    modules = [m.name for m in pkgutil.walk_packages(ops_core.__path__, "ops_core.")]
    assert modules
    for name in modules:
        module = importlib.import_module(name)
        assert Path(module.__file__).resolve().is_relative_to(ROOT), name


def test_no_legacy_absolute_imports_or_path_injection():
    legacy = {"core", "runtime", "adapters", "factory"}
    for path in ROOT.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert "sys.path" not in source, path
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.ImportFrom) and not node.level:
                assert (node.module or "").split(".")[0] not in legacy, path
            if isinstance(node, ast.Import):
                assert all(alias.name.split(".")[0] not in legacy for alias in node.names), path
