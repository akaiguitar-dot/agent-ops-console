"""Native Desktop Workbench Shell (`app_shell`).

Wraps the local HTTP bridge inside a lightweight native Edge WebView2 window (`pywebview`)
and system-tray controller (`pystray`) — avoiding a heavy Electron/Node bundle while
reusing the exact HTML/JS interface served to mobile and desktop browsers:

- Single-instance mutex (`bring_to_front` restores minimized/tray-hidden window).
- Tear-off panel API (`wf_tearoff`): drags any panel (`shifts`, `diff`, `terminal`) out
  into a dedicated secondary monitor window (`/?app=1&panel=<name>`).
- Tray indicator colors reflect orchestrator readiness (`ok` green, `warn` amber, `off` grey).
- Session-scoped approval PIN lives only in WebView memory and clears on tray lock or exit.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

TRAY_COLORS: dict[str, tuple[int, int, int]] = {
    "ok": (47, 125, 79),      # Active orchestrator idle & ready to wake
    "warn": (214, 132, 30),   # Orchestrator busy processing a turn
    "off": (130, 134, 140),   # Local bridge offline
}

ALLOWED_TEAROFF_PANELS = frozenset({"shifts", "work", "docs", "diff", "disc", "terminal"})
CAPTURE_SCREENSHOTS_CLI = "scripts/capture_screenshots.py"


@dataclass(frozen=True)
class TrayState:
    status: str  # ok | warn | off
    tooltip: str
    rgb: tuple[int, int, int]


def tray_rgb(bridge_alive: bool, orchestrator_idle: bool) -> TrayState:
    if not bridge_alive:
        return TrayState("off", "Local bridge is offline", TRAY_COLORS["off"])
    if orchestrator_idle:
        return TrayState("ok", "Orchestrator ready (auto-wake armed)", TRAY_COLORS["ok"])
    return TrayState("warn", "Orchestrator busy (events queued)", TRAY_COLORS["warn"])


@dataclass
class FrameApi:
    """JS-to-Python bridge exposed as `window.pywebview.api` inside the desktop shell."""

    port: int
    is_sub: bool = False
    sub_windows: list[dict[str, Any]] = field(default_factory=list)
    window_factory: Callable[[str, str, int, int], Any] | None = None

    def panel_url(self, panel: str) -> str:
        if panel not in ALLOWED_TEAROFF_PANELS:
            raise ValueError(f"Unsupported tear-off panel: {panel!r}")
        return f"http://127.0.0.1:{self.port}/?app=1&panel={panel}"

    def wf_tearoff(self, panel: str, width: int = 960, height: int = 780) -> dict[str, Any]:
        """Open `panel` in a detached secondary window so multi-monitor users can pin shifts."""
        if panel not in ALLOWED_TEAROFF_PANELS:
            return {"ok": False, "error": f"disallowed_panel:{panel}"}
        url = self.panel_url(panel)
        w = max(640, min(int(width), 3840))
        h = max(480, min(int(height), 2160))
        record = {"panel": panel, "url": url, "width": w, "height": h}
        if self.window_factory is not None:
            self.window_factory(f"Ops Console · {panel.title()}", url, w, h)
        self.sub_windows.append(record)
        return {"ok": True, "url": url, "count": len(self.sub_windows)}

    def wf_selfcheck(self) -> dict[str, Any]:
        """Run the offline 5-pillar `demo_showcase` simulation from the desktop diagnostics menu."""
        from demo_showcase import run_coro_sync, run_simulation
        return run_coro_sync(run_simulation())
