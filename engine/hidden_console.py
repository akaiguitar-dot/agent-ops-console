"""Spawn child processes without flashing a console window on the owner's screen.

Why not `CREATE_NO_WINDOW`: it leaves the child with *no* console to inherit, so the next
layer down (e.g. a shim that launches the real `git`) opens a brand-new console, which the
Windows terminal host then surfaces as a visible window.

What this does instead:
  * the current process already owns a console -> pass no flags; descendants inherit it;
  * no console (launched through `pythonw`) -> create a *hidden real* console
    (`CREATE_NEW_CONSOLE` + `STARTUPINFO` with `SW_HIDE`) that descendants inherit.
    The terminal host does not take over a console started with `STARTF_USESHOWWINDOW + SW_HIDE`.

Usage: `subprocess.run(cmd, **hidden_console_options())`. On non-Windows it returns `{}`.
`has_console` / `nt` exist only so unit tests can inject answers without opening anything.
"""
from __future__ import annotations

import os
import subprocess
from typing import Callable


def _has_console() -> bool:
    import ctypes  # noqa: PLC0415

    get_console_window = ctypes.windll.kernel32.GetConsoleWindow
    get_console_window.restype = ctypes.c_void_p
    return bool(get_console_window())


def hidden_console_options(
    *,
    inherit: bool = True,
    has_console: Callable[[], bool] | bool | None = None,
    nt: bool | None = None,
) -> dict:
    """Keyword arguments to splat into `subprocess.run` / `Popen`."""
    is_windows = (os.name == "nt") if nt is None else nt
    if not is_windows:
        return {}
    if inherit:
        probe = has_console if has_console is not None else _has_console
        have = probe() if callable(probe) else bool(probe)
        if have:
            return {}
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = subprocess.SW_HIDE
    return {"creationflags": subprocess.CREATE_NEW_CONSOLE, "startupinfo": startup}
