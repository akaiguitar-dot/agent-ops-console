# Production Metrics & Provenance (`METRICS_PROVENANCE.md`)

Every quantitative claim in [`README.md`](README.md) is measured directly from production state artifacts, Git history, or automated test collectors as of **2026-11-19**, rather than estimated from memory.

## 1. Standalone Showcase Repository Metrics (Directly Reproducible Here)

Anyone cloning this folder can reproduce the standalone counts offline:

| Metric | Value | Reproducible Command |
|---|---:|---|
| **Runtime third-party dependencies** | **0** | Inspect `pyproject.toml` (`dependencies = []`) and `mobile_worker/webauthn.ts` (WebCrypto only). |
| **60-second 5-pillar offline simulation** | **5 / 5 pass** | `python -I -X utf8 demo_showcase.py` |
| **Standalone offline `pytest` cases** | **1,552** | `python -I -X utf8 -m pytest -q -p no:cacheprovider tests` (`1,473` core state/ledger/control/team/worktree tests + `27` showcase subsystem & zero-leak tests + `38` added 2026-11-23: hidden console `5`, remote-worker liveness `18`, deliverable check `7`, small-model harness `8`; `14` added 2026-12-25: burn watch `8`, memory yield `6`). |
| **Secret, token & PII/path audit hits** | **0** (PASS 2026-11-19) | `python -I -X utf8 scripts/security_audit.py` (4-layer `guards/secret_scan.py` + PII/path/RFC2606-email/PNG-chunk audit). |
| **Off-screen WebView2 UI screenshots** | **5 PNGs** | `python -I -X utf8 scripts/capture_screenshots.py` (captures the unmodified Traditional Chinese `workflow-desktop` shell on a hidden Windows desktop). |
| **Allowed owner decision-card gate reasons** | **7** (+2 internal block reasons) | Inspect `ops_core/core/card_gate.py:24-25` (`CARD_REASONS`, `BLOCK_REASONS`). |

---

## 2. Production Console Operating Metrics (2026-08-19 – 2026-11-19)

Measured from the live single-owner multi-agent production workspace where this console orchestrates daily engineering across heterogeneous AI shifts:

| Metric | Verified Count | Exact Source Artifact & Counting Rule |
|---|---:|---|
| **Completed AI shift handoff summaries** | **965 shifts** | Count of `docs/handoffs/summary-*.md` files excluding index manifests (`966` total minus `1` index file), spanning `2026-09-17` through `2026-11-19`. |
| **Provider-named shift breakdown** | **205 Claude · 209 Codex · 143 Gemini · 408 role-named** | Partition of the `965` `summary-*.md` filenames by explicit runtime tag (`Opus/Sonnet/Haiku/Claude`, `Codex/Fable`, `Gemini/Antigravity/Carbon/Argon/Flash`, and pre-prefix role shifts). |
| **Total automated test cases across full console** | **10,490 tests** | Disjoint sum across all 7 console test suites: `ops-core` (`4,645` collected via `pytest --collect-only`), `engine` (`1,383`), `architect-sdk` waker (`526`), `console-mcp` (`366`), `workflow-desktop` Python bridge (`986`), `ops-console` Worker TypeScript (`333`), and `console-scripts` (`2,251`) per baseline audit `console-split-1113` (`2026-11-13`) + `ops-core` (`2026-11-19`). |
| **Operating days (Live Mobile/Desktop Ops Console)** | **40 calendar days** | Continuous daily operation from R1 launch (`2026-10-11`, recorded in `ops-console/README.md:3`) through `2026-11-19` inclusive. |
| **Operating days (Multi-Agent Shift Workflow)** | **93 calendar days** (`52` active handoff days) | From initial multi-agent engineering log (`2026-08-19`, recorded in `hard-lessons.md:41`) through `2026-11-19` inclusive; `52` distinct dates carry archived shift closeout summaries. |
| **Concurrent governed worklines** | **33 worklines** | Count of `lines[]` entries in the single-writer `docs/ops/worklines.json` state file (`9,236` lines). |
| **Human-in-the-loop decision cards processed** | **784 unique cards** (`104` via mobile Face ID) | Deduplicated by `decision.id` across `docs/ops/worklines.json` and `docs/ops/decisions-archive/2026-10.jsonl` + `2026-11.jsonl`; `104` carry verified `Face ID` WebAuthn passkey signatures. |
| **Owner-approved deploy & run tickets executed** | **135 tickets** | Line count of append-only `docs/ops/deploy-history.jsonl:1-135` (`2026-10-27` to `2026-11-19`). |
| **Independent peer-audit review records** | **118 audits** | Line count of append-only `docs/ops/reviews.jsonl:1-118`. |

---

## 3. Five-Foundations Figures (added 2026-11-19; all read from the production workspace)

| Figure (README "The Five Foundations") | Value | Source & re-run |
|---|---:|---|
| Hard blocks on 2026-11-15 | 285 (secret 124, rule 70, deploy 39, delete 26, publish 7, guard 10, answer 5, terminal 4) | `docs/ops/loop/metrics-2026-11-15.json:550-558` (`guard_blocks.value`). "other 19" in README = guard 10 + answer 5 + terminal 4. |
| Daily SLO metric files | 27 | `ls docs/ops/loop/metrics-2026-*.json` (2026-10-23 → 2026-11-18) |
| 2026-11-18 owner messages / missed / reply p95 | 58 / 0 / 756.73 s (target 300 s) | `docs/ops/loop/metrics-2026-11-18.json` → `slos.replies.sli` |
| Night-loop records | 18 | `ls docs/ops/loop/night/*.json` (2026-10-25 → 2026-11-11) |
| Improvement-ledger entries / with outcome filled | 45 / 0 | `docs/ops/loop/ledger.json` → `items[]`, field `result` (all `null`) |
| Peer-review records / pass / fail | 118 / 66 / 52 | `docs/ops/reviews.jsonl`, field `verdict` |
| P1 / P2 findings; reviews with ≥1 P1 | 83 / 334; 44 | same file, fields `p1`, `p2` |
| Handoff files | 54 | `ls docs/ops/relay/` |
| Decision cards: median / p90 time from asked to answered | 5.0 min / 38 min (668 of 670 archived cards have both timestamps) | `docs/ops/decisions-archive/2026-10.jsonl` + `2026-11.jsonl`, `askedAt` → `answeredAt`, minute resolution, deduplicated by `id`. Includes cards closed by a single tap; auto-closed cards are not separated out. |
| Concurrent leads evening of 2026-11-19 | 2 named lead shifts + 2 other shifts holding claims | `python scripts/session_locks.py status` (live claim table; expires after 180 min idle, so not reproducible later) |

## 4. UI strings checked against real code

Each string quoted from a screenshot caption was grepped in `experiments/workflow-desktop/` (production source) on 2026-11-19:
`任務中心` (ui/index.html ×17), `跟架構班說` (bridge/chatsync.py), `件等你` (ui/src/page.html ×3), `近 7 日` (ui/src/page.html), `budget-ledger.json` (ui/workline_view.py), `三家 AI 會診` (ui/src/page.html ×3), `貼回主視窗` (ui/src/page.html ×12), `額度與電腦` (ui/src/page.html ×2), `掛著不動` (ui/src/page.html ×2), `wf_tearoff` (desktop/app.py), `按工作線檢視` (ui/src/page.html:1937). Strings **not** in the real code are demo data from `scripts/capture_screenshots.py`: `後端重構組長` (line 243 etc.), and the counts `3 件` / `22 筆` / `42%` / `$14.2` are rendered from seeded data.

## 5. Resolved before publishing (2026-11-19)

The first audit run found 3 name hits in `scripts/capture_screenshots.py` (demo data used the real shell's internal state key `waiting_<owner-name>`). Per the architect's instruction, only the open-source copy was changed: the demo fixtures now use the neutral value `waiting_owner`, the real shell is untouched, and all 5 screenshots were re-captured from the copy. The audit was not worked around by obfuscating strings.

Re-run on 2026-11-19: `python -I -X utf8 scripts/security_audit.py` → `[PASS] Scanned 136 files (131 text, 5 images): secret_scan_hits=0, pii_and_path_hits=0, non_reserved_email_hits=0`; `pytest tests` → `1500 passed in 110 s`.

Caption check against the re-captured PNGs: screenshot 03 reads `近 7 日 22 筆 commit` on the first workline (a synthetic value from the fixture repo; an earlier caption said 14 after one capture and 22 on the mock-ups — the caption always follows the PNG). Screenshot 02's right-pane header reads `今天 11/19(四)· 21:12 等你 3 件`. The two deliverable thumbnails in screenshot 02 (`guard-matrix.png`, `cache-benchmark.png`) are Pillow-rendered demo images whose bar values (92% → 29%, "下降 68%", 2%) are **invented for the demo**, not measurements. Screenshots 01, 02, 04, 05 were re-viewed after the re-capture; the quoted strings and numbers match.

---

## 6. Re-count of 2026-11-23 (same rules as sections 1-3)

Only the rows that can be re-counted mechanically from a file were refreshed. Everything else keeps its 2026-11-19 value and is marked as such in the README.

| Metric | 2026-11-19 | 2026-11-23 | Counting rule |
|---|---:|---:|---|
| Closeout summaries | 965 | **1,059** | `docs/handoffs/summary-*.md` = 1,060 files, minus the 1 index file (`summary-index-*.md`). Distinct dated days: 52 -> **56** (first `2026-09-17`, last `2026-11-23`). |
| Operating days, console / workflow | 40 / 93 | **44 / 97** | Inclusive day count from `2026-10-11` and `2026-08-19` through `2026-11-23`. |
| Governed worklines | 33 | **35** | `len(lines)` of `docs/ops/worklines.json` (now 12,896 lines). |
| Deploy / run tickets | 135 | **191** | Non-empty lines of `docs/ops/deploy-history.jsonl`. |
| Peer-review records | 118 | **138** | Non-empty lines of `docs/ops/reviews.jsonl`; verdict 73 pass / 65 fail; sum of `p1` = 101, of `p2` = 394; 57 records with `p1 >= 1`. |
| Hand-off files | 54 | **50** | `ls docs/ops/relay/` (finished hand-offs are moved to `done/`, so this number goes down as well as up). |
| Daily SLO metric files | 27 | **31** | `docs/ops/loop/metrics-2026-*.json`, last file `2026-11-22`. |
| Night-loop records | 18 | **18** | `docs/ops/loop/night/*.json` (no new night records). |
| Standalone tests in this repo | 1,500 | **1,552** | `pytest -q -p no:cacheprovider tests` -> `1552 passed in 134.41s` (2026-12-25). |

**Not re-counted** (needs a heavy or non-mechanical pass, so the 2026-11-19 value stays and is labelled): provider split of shifts, the 10,490-test full-console total, decision cards 784 / Face ID 104, the five-foundation figures not listed above (hard blocks, reply p95, ledger entries, median card time).
