"""Reproducible Audit & Screenshot Utilities (`scripts/`).

- `security_audit.py`: Runs the 4-layer secret scanner (`guards.secret_scan`) plus
  zero-PII, zero-private-path, RFC2606-email, and PNG-binary-chunk verification.
- `capture_screenshots.py`: Launches the unmodified `workflow-desktop` Edge WebView2
  shell inside an isolated off-screen Windows desktop (`CreateDesktop`) with
  de-identified fixture data and captures genuine Traditional Chinese UI screenshots.
"""
