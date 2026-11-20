"""Native Edge WebView2 Desktop Shell & Zero-PII Config Loader (`desktop/`)."""
from .app_shell import FrameApi, TrayState, tray_rgb
from .opsconfig import NEUTRAL_DEFAULTS, explain_config, load_config

__all__ = [
    "NEUTRAL_DEFAULTS",
    "load_config",
    "explain_config",
    "FrameApi",
    "TrayState",
    "tray_rgb",
]
