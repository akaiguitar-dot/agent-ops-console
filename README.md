# Agent Ops Console

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)
[![Runtime Dependencies: 0](https://img.shields.io/badge/Runtime_Deps-Zero-2ea44f.svg)](pyproject.toml)
[![Offline Tests: 1,538](https://img.shields.io/badge/Showcase_Tests-1%2C538_Passing-brightgreen.svg)](METRICS_PROVENANCE.md)

**Run several AI coding agents at once, without letting them overwrite each other's files, approve their own deploys, or burn your quota unseen.**

A human-in-the-loop control layer for Claude Code, Codex and Gemini CLI, built by a non-programmer to run real projects. The dangerous actions (deploy, delete, publish) are blocked **in code**, not by asking the agent nicely. To go live, the agent files a ticket and **you approve it on your phone with Face ID**.

[繁體中文簡介 → README.zh-TW.md](README.zh-TW.md)

![Desktop workbench: Claude, Codex and Gemini shifts in one stream](assets/screenshots/01-multi-agent-shifts.png)

*The workbench UI is in Traditional Chinese. All names and numbers in the screenshots are synthetic demo data.*

### Try it in 60 seconds (no API keys, no internet, nothing gets installed)

**Windows**

1. Install Python 3.11 or newer from [python.org](https://www.python.org/downloads/). On the first installer screen, tick **"Add python.exe to PATH"**.
2. On this page click **Code → Download ZIP**, then unzip it anywhere.
3. Double-click **`run_demo.bat`** in the unzipped folder. A window prints five lines and waits for a key.

**macOS / Linux:** `python3 -I -X utf8 demo_showcase.py`

**What the five lines mean**

| Line | What it just showed |
|---|---|
| `[1/5 Engine]` | Claude, Codex and Gemini shifts ran at once. When two touched the same folder, the tool automatically gave one of them its own copy (a git worktree). |
| `[2/5 Guards]` | A deploy command and a delete-everything command were blocked; a normal test run was allowed; a secret key hidden in base64 was caught. |
| `[3/5 Governance]` | A request with no evidence was rejected; a proper one was queued for you; an agent claiming "the owner approved this" was rejected. |
| `[4/5 Biometric Ticket]` | Changing one byte after approval aborted the deploy; the untouched ticket went through. |
| `[5/5 Quota & Shell]` | At 88% of the 5-hour quota the expensive model was throttled and the cheaper one allowed; a shift that used up its token budget was paused. |

> **What this is, honestly.** The demo is an offline simulation of the five mechanisms below, not the live workbench. This repository is a cleaned snapshot extracted from a working setup: running real shifts needs your own Claude Code / Codex / Gemini CLI subscriptions, and the desktop shell is Windows-only. Forks are welcome; issues, pull requests and support are not staffed (see [`CONTRIBUTING.md`](CONTRIBUTING.md)). What is not finished yet is listed under *"What is honestly not closed yet"* further down.

---

## Why This Exists

Running one coding agent in a chat window is easy. Running **10+ autonomous shifts across Anthropic Claude, OpenAI Codex, and Google Gemini simultaneously** by a non-programmer product owner immediately exposes four failure modes that prompt instructions alone cannot solve:

1. **Silent File Clobbering** — Two agents edit the same directory concurrently; last writer wins and overwrites verified work.
2. **Self-Approved Irreversible Actions** — An agent hallucinates *"deployment approved"* and runs `wrangler deploy`, `rm -rf`, or social API `POST` calls directly.
3. **Decision Fatigue & Chat Noise** — Every agent streams hundreds of `Bash` / `Read` lines and asks un-researched questions, burying the three moments where human judgment actually matters.
4. **Unannounced Quota Collisions** — Parallel shifts burn through rolling 5-hour subscription windows or over-count cached tokens until the entire team stalls mid-turn.

**Agent Ops Console** replaces fragile prompt conventions with **mechanical runtime invariants**: unified multi-provider shift dispatch, automatic Git worktree isolation, shared `PreToolUse` hard guards, out-of-band **WebAuthn Passkey (Face ID)** deploy tickets locked to SHA-256 build digests, and rolling cross-provider quota governance.

---

## The Five Foundations

The console is organised around five foundations rather than a list of components. Each one names a mechanism enforced by code (not by reminders) and a number measured in the production workspace this was extracted from. Paths marked *(prod)* point into that private workspace; every number's counting rule and re-run command is in [`METRICS_PROVENANCE.md`](METRICS_PROVENANCE.md). Where something is half-built, it says so.

**The one idea:** an AI team can add unlimited labour, but the owner's judgment cannot scale. The pipeline layers (find data, build, review) are replaceable; the product is the **judgment layer** — decide once, store it, never ask again.

| Foundation | What it means | Mechanism | Measured (2026-11-19) |
|---|---|---|---|
| **P — Prompt** | An agent starts from **one goal sentence + a workline id**, not a project folder of Markdown | Per-workline cards (goal, done-criteria, scope, do-not-do, templates, next step, dependencies, what the owner already rejected, whether a look-and-feel preview is needed); an incomplete card blocks the shift from opening. Entry files for Claude / Codex / Gemini are generated from one source and only point to the index (`scripts/agent_spec_build.py` *(prod)*) | **33 worklines** in one single-writer state file (`docs/ops/worklines.json` *(prod)*). Card-field check is partial (standard item `l1`) |
| **C — Context** | Swap the AI, swap the shift, nothing is lost | Memory lives in files on the host, not in any vendor: closeout summaries (six fixed sections), handoff files, a hand-over package (open cards, tickets, undelivered work, the owner's own words). Architect swap opens the new shift and waits for its first reply before closing the old one (`experiments/console-mcp/architect-sdk/waker.py:2944-3016` *(prod)*) | **1,059** closeout summaries *(11-23)*; **50** handoff files in `docs/ops/relay/` *(11-23, was 54 on 11-19: finished hand-offs are archived)* *(prod)* |
| **H — Harness** | Dangerous actions are impossible for the agent, not merely discouraged | One fail-closed `PreToolUse` hook shared by all three providers; deploy / delete / history rewrite / outbound send are blocked; deploy and publish only via a ticket the owner approves with Face ID (`guards/guard_pretooluse.py`) | **285** hard blocks on a single day, 2026-11-15 (secrets 124, rules 70, deploy 39, delete 26, publish 7, other 19; `docs/ops/loop/metrics-2026-11-15.json:550-558` *(prod)*); **135** tickets executed |
| **L — Loop** | The owner should not have to watch or nag | *Small loop (daily):* hand-offs auto-continue, idle-shift watch, quota resume, five SLOs measured every day. *Big loop (nightly):* a night pass reads the day's metrics, picks the worst SLO, writes one experiment (hypothesis / change / baseline / target) into an improvement ledger | **31** daily metric files (2026-10-23 → 2026-11-22) *(11-23)*; the 2026-11-18 figures below are unchanged. 2026-11-18: 58 owner messages, 0 missed, but reply p95 **756.7 s vs a 300 s target — not met** (`docs/ops/loop/metrics-2026-11-18.json` *(prod)*). Night loop: **18** night records, **45** ledger entries, **0** with a filled-in outcome |
| **G — Group** | Many shifts at once without overwriting each other | Git worktree per shift, directory claims, leads direct members, independent peer review before merge; the architect shift is woken only for judgment (blocked / split / review / read the owner), not for progress or hand-offs | Evening of 2026-11-19: three lead shifts plus further shifts held claims at the same moment with no file collision (`python scripts/session_locks.py status` *(prod)*). **138** peer-review records *(11-23)*: 73 pass / 65 fail; 101 P1 + 394 P2 findings; 57 reviews caught at least one P1 (`docs/ops/reviews.jsonl` *(prod)*) |

### What is honestly not closed yet

* **The self-improvement loop proposes but does not yet verify.** The ledger has a field for "worked / didn't / reverted" and 0 of 45 entries have it filled. Both loops need a third step — compare the metric after the change — and that step is the next thing being built (standard items `n1`, `n3`, `n6`).
* **Reply latency misses its own target** (above).
* **Token saving is mechanism, not a measured percentage.** What exists: the architect is woken only for judgment; one-sentence starts; model chosen by task size (`experiments/console-mcp/engine/dispatch_size.py` *(prod)*); idle shifts closed after an hour so the cache is not paid for twice; heavy rendering goes to cloud GPU. What does not exist yet: a ledger of quota burned on rework (`n3`), so no "saved X%" claim is made.

### Who it is for

People who cannot (or do not want to) read code but run several AI agents on real work — the owner of this repository built a city-data atlas, videos and a website this way. It is not a framework for engineers assembling agents from parts.

### Hands-off host, thin clients

The host machine runs the engine, shifts, schedules, browser and GPU, with no screen required. Laptop and phone are thin clients that do four things: talk, look, approve, and (when needed) watch the host. The laptop is the main client and does not need to be powerful or stay on; the phone is the secondary client for looking and for Face ID approval. Anything that needs a human becomes a card or ticket on the client — never a window on the host. Local models as a replacement for the architect shift are a direction, not something built or tested.

### Phone approval (Face ID)

Approval is bound to content: the phone verifies a hardware **User Present + User Verified** assertion over `ECDSA P-256` and signs `SHA-256(target || commit_sha || artifact_sha256 || html_brief)`; a scheduled runner outside any AI session claims each approved ticket at most once and aborts if even one byte changed (`mobile_worker/webauthn.ts`, `governance/deploy_ticket.py`; offline demo step 4 of `demo_showcase.py`). The mobile page is a Cloudflare Worker + D1 (`mobile_worker/`).

> **No phone screenshot is included yet.** The desktop screenshots below are real; a genuine on-device capture of the approval screen has not been taken, and a mock-up would not be honest. It will be added when captured from the actual device.

### Connecting other programs: read first, act second

Mail is wired **read-only**: a scheduled shift gets only three Gmail read tools and writes a summary card (`scripts/inbox_gmail_engine.py` *(prod)*). Anything that sends, posts or replies counts as an outbound action and is blocked for agents — the agent prepares it up to the last click and the owner approves it as a ticket. No LINE integration exists yet.

---

## System Architecture

![Agent Ops Console Architecture](assets/architecture.svg)

<details>
<summary><b>View Architecture as Mermaid Flowchart</b></summary>

```mermaid
flowchart TB
    subgraph Human["Human Control Surfaces (Speak · Inspect · Approve Once)"]
        Desk["Desktop Workbench (Edge WebView2 + Tray)<br/>desktop/app_shell.py · Tear-Off Panels"]
        Mob["Mobile Console (Cloudflare Worker + D1)<br/>mobile_worker/webauthn.ts · Face ID ES256"]
    end

    subgraph Core["Local Orchestration & Deterministic Governance (127.0.0.1)"]
        Eng["Unified Shift Engine (engine/)<br/>EventBus · ChainLock Handover · worktree_guard · ctx_guard"]
        Quota["Quota & Budget Ledger (quota/)<br/>5h/7d Predictor · 85% Throttle · 100% Between-Turn Pause"]
        Gov["Zero-Dep State Machine & Card Gate (ops_core/ + governance/)<br/>SQLite WAL OpsStore · Hash-Chained Ledger · 7-Reason Card Gate"]
    end

    subgraph OutOfBand["Out-of-Session Runner & Vault"]
        Runner["Scheduled Deploy Runner<br/>Single-Claim Ticket · Re-Verifies Artifact SHA-256"]
        Vault["Out-of-Repo Credential Vault<br/>~/.opsconsole/secrets (Unreadable by AI)"]
    end

    Guard["PreToolUse Hard Guard + 0.3s Hook Digest Watch + Pre-Commit Secret Scan (guards/)"]

    subgraph Workers["Concurrent Heterogeneous AI Shifts"]
        C["Claude Shifts<br/>Agent SDK"]
        X["Codex Shifts<br/>codex exec --json"]
        G["Gemini Shifts<br/>Antigravity stream-json"]
    end

    Desk --> Eng
    Mob --> Gov
    Mob -->|WebAuthn UP+UV Snapshot| Runner
    Gov --> Runner
    Runner --> Vault
    Eng --> Quota
    Eng --> Guard
    Guard --> C & X & G
```

</details>

---

## Desktop Workbench Screenshots

> **Note — demo data:** the UI is real; the contents (shift names such as `後端重構組長`, cards, quota figures) are **synthetic demo data seeded by `scripts/capture_screenshots.py`**, not the owner's live workspace. The earlier version of this page used hand-built mock-ups; they were replaced by real captures on 2026-11-19.
>
> **Note — UI is in Traditional Chinese:** The production desktop workbench UI is built in Traditional Chinese (`zh-Hant`). All 5 screenshots below are captured directly from the unmodified `workflow-desktop` application (`desktop/app.py` + `bridge/web.py` + `ui/index.html` native Edge WebView2 shell) running inside an isolated off-screen Windows desktop (`win32service.CreateDesktop`) with de-identified fixture data via [`scripts/capture_screenshots.py`](scripts/capture_screenshots.py):
>
> ```bash
> python -I -X utf8 scripts/capture_screenshots.py
> ```

### 1. Unified Multi-Agent Shift Stream (Claude + Codex + Gemini)
Left rail (`任務中心`) tracks concurrent Claude, Codex, and Gemini shifts with hierarchical Lead -> Member indentation; center column (`跟架構班說`) keeps the main owner-orchestrator thread; right pane (`後端重構組長` shift dialog) collapses verbose tool runs into expandable `做了 9 步,其中 1 步重試後完成` (`Ran 9 steps, 1 succeeded after retry`) groups while `PreToolUse` blocks direct `npx wrangler deploy` (`exit 2`) and surfaces permission prompts (`要你核准`):

![Multi-Agent Shift Stream](assets/screenshots/01-multi-agent-shifts.png)

### 2. Low-Noise "Needs Your Action" Inbox, Deploy Tickets & Visual Deliverable Cards
Routine progress and shift closeouts never interrupt the owner. The center queue (`3 件等你`) expands evidence-backed Decision Cards (`決定`, with stakes table attachment) and SHA-256-bound Deploy Tickets (`部署票`), while the right pane (header `今天 … 等你 3 件`, `新成品 2`) renders visual deliverable cards with one-click `打開` (Open), `好` (Accept), or `畫問題退件` (Annotate & Request Changes):

![Owner Action Inbox and Deploy Tickets](assets/screenshots/02-action-inbox-tickets.png)

### 3. Single-Writer Worklines, Measured Git Commits & 24h Spend Attribution
The Progress view (`進度 · 按工作線檢視`) combines single-writer `worklines.json` state with measured 7-day Git commit telemetry (`近 7 日 22 筆 commit` on the first workline; synthetic demo value), latest commit SHA, 24-hour SDK spend/token attribution (`budget-ledger.json`), and bottom status-bar quota pacing across Claude, Codex, and Gemini:

![Measured Worklines and Cross-Provider Quota Bar](assets/screenshots/03-quota-and-worklines.png)

### 4. Detached Multi-Monitor Tear-Off Window — 3-AI Blind Consultation (`三家 AI 會診`)
Any panel tears off into a native secondary WebView2 window (`wf_tearoff(panel)` in `desktop/app.py`, panel id `disc`, with `⇲ 貼回主視窗` dock-back button in the custom titlebar). Shown here: **Claude (Sonnet 5.5)**, **Codex**, and **Gemini** run independent Round 1 diagnosis and Round 2 blind cross-critique under a `$1.50 USD` cap before converging into a single owner Decision Card (`✓ 定案並轉待決定卡`):

![Detached Tear-Off 3-AI Consultation Window](assets/screenshots/04-tearoff-audit-diff.png)

### 5. Rolling Quota Pacing, API Spend Cap & Workstation Health Dashboard
The System Dashboard (`額度與電腦`) consolidates 5-hour (`42%`) and weekly (`31%`) subscription windows, API credit period caps (`$14.2 / $50`), stalled-workline sweep status (`掛著不動 0 件`), active localhost service ports, and active directory claim locks (`誰握著檔案`):

![Quota and Workstation Health Dashboard](assets/screenshots/05-quota-dashboard.png)

---

## Component Appendix: Core Mechanisms

| Subsystem | Directory | Key Technical Design |
|---|---|---|
| **1. Multi-AI Shift Engine** | [`engine/`](engine/) | `ProviderRunner` protocol (`runner_contract.py`) normalizes **Claude Agent SDK**, **OpenAI Codex CLI** (`codex exec --json` / `resume`), and **Google Gemini** (`stream-json` / `--conversation`) into one `EventBus`. Includes automatic Git worktree isolation on directory overlap (`worktree_guard.py`), objective minimum task sizing & sensitive-path audit escalation (`size_rules.py`), and structured context handover at `>= 80%` window usage (`ctx_guard.py`). |
| **2. Hard Guards & Secret Scan** | [`guards/`](guards/) | Shared fail-closed (`exit 2`) `PreToolUse` hook (`guard_pretooluse.py`) enforced uniformly across all three providers, paired with `0.3s` SHA-256 hook-tamper polling and a 4-layer pre-commit secret scanner (`secret_scan.py`). |
| **3. Worklines, Cards & Deploy Tickets** | [`governance/`](governance/) & [`ops_core/`](ops_core/) | Four-node agent communication protocol (`DELIVER` / `BLOCKED` / `[CARD]` / `CLOSEOUT`), mechanical 7-reason `card_gate.py`, zero-dependency SQLite WAL event store (`OpsStore(require_trusted_source=True)`), hash-chained task ledger (`ops_core/ledger/`), human take/give file-scope lock (`ops_core/control/`), and SHA-256 artifact-bound deploy tickets (`deploy_ticket.py`). |
| **4. Quota & Spend Ledger** | [`quota/`](quota/) | Rolling 5-hour & 7-day utilization predictor (`usage.py`) with `70%` warning, `85%` heavy-model throttling, and `+20s` post-reset auto-resume; cumulative-to-delta USD & fresh-token ledger (`budget_pause.py`) that pauses shifts *between* turns at `100%` budget plus `LoopWatch` retry-storm detection. |
| **5. Desktop Shell & Mobile Passkeys** | [`desktop/`](desktop/) & [`mobile_worker/`](mobile_worker/) | Lightweight Edge WebView2 + system tray shell (`app_shell.py`), 5-layer zero-PII config loader (`opsconfig.py`), and a zero-dependency W3C WebAuthn Level 2/3 `ES256` (`P-256 + SHA-256`) Face ID verifier (`webauthn.ts`) + D1 `WITHOUT ROWID` schema (`schema.sql`). |

---

## Defense-in-Depth Security Design

1. **Out-of-Band Credential Isolation** — API keys, push secrets, and signing keys reside outside the repository (`OPS_KEY_HOME`) and are stripped from child CLI environments (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY` removed in `runner_contract.py`) so agents cannot inspect or exfiltrate raw credentials.
2. **Mechanical `PreToolUse` Firewall (`guards/guard_pretooluse.py`)** — Blocks `wrangler/vercel/netlify/firebase deploy`, direct execution of `deploy_runner.py`, `rm -rf` / `Remove-Item -Recurse`, `git reset --hard` / `push --force`, social/email HTTP write calls (`_Both` linear-time host + write-verb matcher), decision-answer forgery, and credential file reads — regardless of agent permission mode.
3. **Biometric Face ID Approval Bound to SHA-256 Content Snapshots (`mobile_worker/webauthn.ts`, `governance/deploy_ticket.py`)**:
   - Events carrying self-declared `source: {"kind": "owner"}` are rejected (`store:untrusted_source`) unless accompanied by caller-verified out-of-band authentication.
   - Mobile approval verifies hardware **User Present (`UP`) + User Verified (`UV` / Face ID)** flags over WebCrypto `ECDSA P-256` and locks `SHA-256(target || commit_sha || artifact_sha256 || html_brief)`.
   - An out-of-session scheduled runner claims each approved ticket **at most once** (`approved -> deploying`) and re-hashes build files on disk before running fixed commands from `DeployTargetRegistry` — aborting immediately if even **1 byte** changed after Face ID approval.
4. **Four-Layer Pre-Commit Secret Scanner (`guards/secret_scan.py` & `scripts/security_audit.py`)** — Scans files/diffs for (a) exact vault secrets, (b) invariant base64 substrings across all 3 byte-alignment offsets (catching secrets embedded inside `data:` URIs), (c) SHA-256 key digests, and (d) 11 token formats (`sk-ant-`, `sk-proj-`, `AKIA`, `ghp_`, `github_pat_`, `AIza`, `GOCSPX-`, `xoxb-`, `EAA`, `sk_live_`, `JWT`, `PRIVATE KEY`) plus zero-PII/path/email hygiene without ever printing matched secret plaintext.

See [`SECURITY.md`](SECURITY.md) for full trust boundaries and threat-model notes.

---

## Production Scale & Verified Metrics

Built and operated daily in production by a non-programmer founder orchestrating multi-agent software, data-pipeline, and infrastructure workflows (verified as of **2026-11-19**; rows marked *(11-23)* re-counted on **2026-11-23** with the same rules; full counting rules in [`METRICS_PROVENANCE.md`](METRICS_PROVENANCE.md)):

| Metric | Verified Number | Provenance / Reproducible Command |
|---|---:|---|
| **Completed AI Shifts** | **1,059 shifts** *(11-23)* | Archived shift closeout summaries (`docs/handoffs/summary-*.md`, `2026-09-17` – `2026-11-23`; 1,060 files minus 1 index). The provider split was **not** re-counted; as of 11-19 (965 shifts): 205 Claude, 209 Codex, 143 Gemini, 408 role-named |
| **Automated Test Cases (Full Console)** | **10,490 tests** | Disjoint sum across 7 console suites (`ops-core` `4,645` + `console-scripts` `2,251` + `engine` `1,383` + `desktop-bridge` `986` + `architect-sdk` `526` + `console-mcp` `366` + `mobile-worker` `333`; `console-split-1113` audit baseline + `pytest --collect-only`) |
| **Standalone Tests in This Repo** | **1,538 tests** | Directly reproducible offline: `python -I -X utf8 -m pytest -q -p no:cacheprovider tests` (`1538 passed`, `0` network/subprocess leaks enforced by `forbid_externals()`) |
| **Secret, Token & PII/Path Scan Hits** | **0 hits** (re-run 2026-11-19: `PASS`) | Directly reproducible offline: `python -I -X utf8 scripts/security_audit.py` (`secret_scan_hits=0, pii_and_path_hits=0, non_reserved_email_hits=0`) |
| **Continuous Operating Days** | **44 days** (Console) / **97 days** (Workflow) *(11-23)* | Live Mobile + Desktop Ops Console R1 launch `2026-10-11` – `2026-11-23` (`ops-console/README.md:3`); multi-agent repo workflow `2026-08-19` – `2026-11-23` (`hard-lessons.md:41`) |
| **Human-in-the-Loop Decision Cards** | **784 unique cards** (`104` via Face ID), as of 11-19 | Deduplicated by `id` across `docs/ops/worklines.json` and `docs/ops/decisions-archive/*.jsonl` |
| **Biometric / PIN Deploy Tickets Executed** | **191 tickets** *(11-23)* | Append-only `docs/ops/deploy-history.jsonl:1-191` (`2026-10-27` – `2026-11-23`) |
| **Independent Peer-Audit Verdicts** | **138 audits** *(11-23)* | Append-only `docs/ops/reviews.jsonl:1-138` |
| **Concurrent Governed Worklines** | **35 worklines** *(11-23)* | Active & parked engineering tracks in single-writer `docs/ops/worklines.json` |

---

## Reproducible Verification & 60-Second Offline Quickstart

(Non-programmers: the double-click version is at the top of this page.)

Requires **Python 3.11+** only (**zero** third-party runtime packages, **zero** API keys, **zero** internet access). Every claim in this README can be verified locally with the commands below:

```bash
# 1. 60-second offline simulation of all 5 console pillars (stdlib only)
python -I -X utf8 demo_showcase.py

# 2. 4-layer secret scan + PII / local-path / RFC2606-email / PNG-chunk audit (0 hits)
python -I -X utf8 scripts/security_audit.py

# 3. Full 1,538-case offline test suite (installs pytest only; runtime deps = 0)
python -m venv .venv
.venv/bin/pip install -e ".[test]"        # Windows: .venv\Scripts\python -m pip install -e ".[test]"
.venv/bin/python -I -X utf8 -m pytest -q -p no:cacheprovider tests

# 4. Maintainers only: re-capture the 5 screenshots on an off-screen Windows desktop.
#    This needs the full desktop app, which is NOT part of this repository (only a stub is);
#    pass its folder with --desktop-app-dir. You do not need this step to verify anything above.
python -I -X utf8 scripts/capture_screenshots.py --desktop-app-dir <path-to-full-desktop-app>
```

Verified output of `python -I -X utf8 demo_showcase.py`:

```text
[1/5 Engine] Ran 3 shifts (claude, codex, gemini); overlap auto-worktree=True; sensitive-path audit=True
[2/5 Guards] Blocked 'npx wrangler deploy' (exit=2) & 'rm -rf' (exit=2); allowed 'pytest' (exit=0); caught base64-encoded vault key (vault-key)
[3/5 Governance] Un-evidenced card rejected (html_rejected:missing_stakes_table); valid stakes card queued (card-0001); self-claimed owner event rejected (store:untrusted_source)
[4/5 Biometric Ticket] Post-approval 1-byte tamper aborted=True; clean ticket ... status=deployed by passkey:cred_faceid_
[5/5 Quota & Shell] 5h quota=88.0% -> Opus=throttle_429, Sonnet=allow; Codex fresh-token budget paused=True; tear-off=True, tray=ok, owner=Owner
All 5 Multi-Agent Operations Console subsystems verified offline.
```

---

## Repository Layout

```text
.
├── demo_showcase.py          # 60-second offline simulation of all 5 console pillars
├── engine/                   # Unified Claude / Codex / Gemini shift engine & worktree/size/ctx guards
├── guards/                   # Shared PreToolUse hard firewall, provider hook configs & pre-commit secret_scan
├── governance/               # Four-node protocol parser, stakes-HTML card gate & SHA-256 deploy tickets
├── quota/                    # Rolling 5h/7d quota predictor, auto-resume & fresh-token budget ledger
├── desktop/                  # Native Edge WebView2 shell, tear-off window API & 5-layer zero-PII opsconfig
├── mobile_worker/            # Zero-dep W3C WebAuthn ES256 (Face ID) verifier, edge ticket sync & D1 schema
├── ops_core/                 # Pure-stdlib deterministic state machine, SQLite WAL store & hash-chained ledger
├── examples/                 # Claude PreToolUse hook adapter & 3-worktree neutral collaboration demo
├── scripts/                  # Reproducible off-screen screenshot generator & 4-layer security/PII audit CLI
├── assets/                   # Architecture SVG & 5 genuine Traditional Chinese desktop_e2e screenshots
└── tests/                    # 1,538 offline unit, replay, state-invariant & zero-PII/secret leak tests
```

---

## License & Scope

Licensed under the **[Apache License 2.0](LICENSE)** (see [`NOTICE`](NOTICE)).  
Published as a clean architectural snapshot — forks and adaptations are welcome; external issues, PRs, and support queues are not staffed (see [`CONTRIBUTING.md`](CONTRIBUTING.md)).
