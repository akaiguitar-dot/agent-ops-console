"""`hidden_console_options` decision table (no process is spawned, no window is opened)."""
from __future__ import annotations

import subprocess

import pytest

from engine.hidden_console import hidden_console_options

needs_windows_api = pytest.mark.skipif(
    not hasattr(subprocess, "STARTUPINFO"), reason="STARTUPINFO exists on Windows only"
)


def test_non_windows_returns_empty():
    assert hidden_console_options(nt=False) == {}


@needs_windows_api
def test_existing_console_is_inherited_with_no_flags():
    assert hidden_console_options(nt=True, has_console=lambda: True) == {}


@needs_windows_api
def test_no_console_creates_hidden_real_console():
    opts = hidden_console_options(nt=True, has_console=False)
    assert opts["creationflags"] == subprocess.CREATE_NEW_CONSOLE
    assert opts["startupinfo"].dwFlags & subprocess.STARTF_USESHOWWINDOW
    assert opts["startupinfo"].wShowWindow == subprocess.SW_HIDE


@needs_windows_api
def test_inherit_false_always_hides_even_with_console():
    opts = hidden_console_options(inherit=False, nt=True, has_console=lambda: True)
    assert opts["creationflags"] == subprocess.CREATE_NEW_CONSOLE


@needs_windows_api
def test_never_uses_create_no_window():
    opts = hidden_console_options(nt=True, has_console=False)
    assert not opts["creationflags"] & subprocess.CREATE_NO_WINDOW
