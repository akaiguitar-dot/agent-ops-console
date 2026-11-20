# Contributing & Usage Policy

Thank you for your interest in **Agent Ops Console**.

This repository is released under the **[Apache License 2.0](LICENSE)** as an open-source reference architecture and runnable core for human-in-the-loop multi-agent orchestration.

## Maintenance Scope

To keep engineering focus on the production system:

- **Forks Welcome**: You are free to fork, adapt, embed, and build upon any part of this codebase under Apache-2.0.
- **Bring Your Own Agent Subscriptions**: Running live shifts requires your own local installations/subscriptions for Claude Code (Agent SDK), OpenAI Codex CLI, or Google Gemini CLI.
- **No External Support Queue**: Public issue triage, custom deployment support, and external pull requests are not actively staffed on this showcase repository.

## Running Verification Locally

Before modifying any guard, state-machine, or quota logic in your own fork, run the offline verification suite (requires Python 3.11+ and `pytest`):

```bash
python -I -X utf8 demo_showcase.py
python -I -X utf8 -m pytest -q tests
```
