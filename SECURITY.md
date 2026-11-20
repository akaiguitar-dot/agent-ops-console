# Security Model & Trust Boundaries

This console was engineered around a single premise: **natural-language prompts are instructions, not security boundaries.** When multiple autonomous AI shifts (Claude, Codex, Gemini) run concurrently with shell and file-editing capabilities, safety must be enforced by deterministic code outside the model's control.

## Four-Layer Defense in Depth

1. **Out-of-Band Credential Isolation**
   - Production API keys, push tokens, and signing secrets live outside the Git repository (`OPS_KEY_HOME`, e.g., `~/.opsconsole/secrets/`).
   - Runner adapters strip provider API keys (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`) from child environments so CLI shifts use bounded subscription sessions rather than metered raw keys.

2. **Uniform `PreToolUse` Hard Guards + 0.3s Tamper Watch (`guards/guard_pretooluse.py`)**
   - Every shell command, file read/write, and MCP call across Claude, Codex, and Gemini passes through a fail-closed (`exit 2`) rule table *before* execution.
   - Direct deployments (`wrangler deploy`, `vercel --prod`, `deploy_runner.py`), destructive deletes (`rm -rf`, `git reset --hard`, `git push --force`), external publishing (`POST` to social APIs, SMTP/Gmail send, `gh release create`, `npm publish`), decision-answer forgery, and credential file reads are mechanically denied.
   - `engine.runner_contract.compute_hooks_sha256` hashes hook configs and guard scripts before launch and every `0.3s` during active turns.

3. **Biometric Passkey (Face ID) & Content-Snapshot Binding (`mobile_worker/webauthn.ts`, `governance/deploy_ticket.py`)**
   - Self-declared fields inside agent events (`source: {"kind": "owner"}`) are untrusted (`OpsStore(require_trusted_source=True)` rejects missing or mismatched caller identities).
   - Irreversible actions require an out-of-band **W3C WebAuthn ES256 (P-256) Passkey** assertion with hardware **User Present (`UP`) + User Verified (`UV` / Face ID)** flags, locked to the SHA-256 digest of `(target, commit_sha, artifact_sha256, html_brief)`.
   - Approved tickets can be claimed **at most once** (`approved -> deploying`), and the runner re-hashes build artifacts on disk immediately prior to execution — aborting if even 1 byte changed after approval.

4. **Pre-Commit Secret & Base64-Fragment Scanner (`guards/secret_scan.py`)**
   - Scans staged Git diffs for exact vault secrets, invariant base64 substrings across all 3 byte-alignment offsets (catching keys hidden inside data URIs), SHA-256 key digests, and 11 token formats without ever echoing secret plaintext to logs.

## Explicit Non-Goals & OS Sandbox Notice

- `ops_core.runtime.guard.forbid_externals()` and `ops_core.control.check_write()` are **deterministic misuse & collaboration guards**, not OS-level kernel sandboxes. Untrusted third-party code should always be isolated inside dedicated containers or VMs.
- Reporting vulnerabilities: once published to GitHub, please use **GitHub Private Vulnerability Reporting** on the repository's Security tab rather than opening public issues with exploit details.
