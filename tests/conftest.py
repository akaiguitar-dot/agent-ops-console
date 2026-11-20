"""Shared offline test configuration for the Agent Ops Console showcase suite.

- Ensures `ops_core` and showcase packages resolve cleanly from repository root;
- Wraps every test in `forbid_externals()` so accidental network, subprocess, or
  browser calls fail immediately;
- Isolates `OPS_CORE_HOME` and uses inherited-ACL temporary directories on
  Windows + Python 3.13+ (avoiding `0o700` owner-only ACL `PermissionError`).
"""
from __future__ import annotations

import os
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
paths = [ROOT / "tests"]
if os.environ.get("OPS_CORE_TEST_INSTALLED") != "1":
    paths.append(ROOT)
for p in paths:
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import pytest  # noqa: E402

from ops_core.runtime.guard import forbid_externals  # noqa: E402


class _InheritedTempFactory:
    def __init__(self) -> None:
        self.root = Path(tempfile.gettempdir()) / f"agent-ops-pytest-{uuid.uuid4().hex[:10]}"
        self.root.mkdir(parents=True, exist_ok=True)

    def getbasetemp(self) -> Path:
        return self.root

    def mktemp(self, basename: str, numbered: bool = True) -> Path:
        safe = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in basename) or "tmp"
        path = self.root / (f"{safe}-{uuid.uuid4().hex[:8]}" if numbered else safe)
        path.mkdir(parents=True, exist_ok=True)
        return path


@pytest.fixture(scope="session")
def tmp_path_factory() -> _InheritedTempFactory:
    return _InheritedTempFactory()


@pytest.fixture
def tmp_path(tmp_path_factory: _InheritedTempFactory, request) -> Path:
    return tmp_path_factory.mktemp(request.node.name)


def pytest_sessionfinish(session, exitstatus):
    if os.environ.get("OPS_CORE_TEST_INSTALLED") == "1":
        prefix = Path(sys.prefix).resolve()
        for name, module in tuple(sys.modules.items()):
            if name == "ops_core" or name.startswith("ops_core."):
                assert Path(module.__file__).resolve().is_relative_to(prefix), name


@pytest.fixture(autouse=True)
def _offline(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("OPS_CORE_HOME", str(tmp_path / "fake-home"))
    with forbid_externals():
        yield


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "ops-core-test.db"
