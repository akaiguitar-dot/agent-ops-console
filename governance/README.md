# Worklines, Four-Node Protocol & Biometric Deploy Tickets (`governance/`)

Multi-agent orchestration breaks down for non-programmers when ten agents chatter simultaneously or claim *"the user already approved this deploy."* `governance/` enforces structured, low-noise human-in-the-loop control:

1. **Four-Node Communication Protocol (`workline_nodes.py`)** — Shifts only speak externally on `DELIVER` (milestone + artifact path), `BLOCKED` (routed exclusively to the orchestrator), `[CARD]` (evidence-gated owner decision), or `CLOSEOUT` (silent status bar update).
2. **Mechanical Decision-Card Gate (`WorklineBoard.submit_card` + `ops_core.core.card_gate`)** — Every owner card must attach a self-contained `< 1 MB` HTML brief starting with a 4-column stakes table (`Cost / Upside / Downside / Urgency`), pass structured evidence checks across 7 allowed card reasons, and pass open-card deduplication.
3. **SHA-256 Digest-Bound Deploy Tickets (`deploy_ticket.py`)** — Shifts prepare tickets containing zero arbitrary shell strings. Approval via WebAuthn Passkey (Face ID) locks `(target, commit_sha, artifact_sha256, html_brief)`. The out-of-session runner claims each approved ticket at most once and aborts if a single byte changed on disk after approval.

4. **Deliverable check (`deliverable_check.py`)**: validates the files a shift hands over and reports every problem in one pass (missing/empty file, HTML over 1 MB, script/iframe/form tags, remote references, several versions of the same document side by side).
