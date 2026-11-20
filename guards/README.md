# Deterministic Hard Guards & Pre-Commit Secret Firewall (`guards/`)

Prompts are instructions, not security boundaries. Every AI provider connected to the console (**Claude**, **Codex**, and **Gemini**) executes behind the same mechanical `PreToolUse` rule table and Git pre-commit secret scanner.

## Defense Layers

1. **`guard_pretooluse.py` (Runtime Tool Firewall)** — Evaluates shell commands, file reads/writes, and MCP calls *before* execution. Fails closed (`exit 2`) on deployments (`wrangler deploy`, `vercel --prod`, `deploy_runner.py`), destructive deletes (`rm -rf`, `git reset --hard`, `git push --force`), external publishing (`POST` to social APIs, `gh release create`, `npm publish`, SMTP/Gmail send), decision-answer forgery, and credential file reads.
2. **Continuous Hook Digest Verification (`engine.runner_contract.compute_hooks_sha256`)** — Re-hashes hook configuration and guard scripts before shift launch and every `0.3s` during active turns.
3. **`secret_scan.py` (Pre-Commit Vault & Pattern Scanner)** — Scans staged diffs for out-of-repo vault secrets (`OPS_KEY_HOME`), invariant base64 fragments across all 3 byte-alignment offsets, SHA-256 key digests, and 11 structural credential formats without ever printing matched secret values.
