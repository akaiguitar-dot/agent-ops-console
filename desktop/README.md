# Native WebView2 Desktop Shell & Config Resolver (`desktop/`)

Instead of shipping a 200 MB Electron runtime or maintaining two separate frontends, the desktop app (`app_shell.py`) hosts the exact HTML/CSS/JS workbench inside the OS-native Edge WebView2 control (`pywebview`) + system tray (`pystray`):

- **One UI, Two Surfaces**: The same parameterized UI catalog (`i18n_en.sample.json`) renders on desktop (`127.0.0.1:4310/?app=1`) and mobile (`Cloudflare Worker`).
- **Tear-Off Multi-Monitor Panels (`FrameApi.wf_tearoff`)**: Drag the live AI shift stream or Git worktree diff viewer onto a second monitor while keeping the main inbox and orchestrator chat focused.
- **Zero-PII Configuration (`opsconfig.py`)**: Resolves paths, domains, and owner display names across 5 override layers (`NEUTRAL_DEFAULTS -> plugin -> workspace -> user -> env`) so core source files contain zero personal paths or organization names.
