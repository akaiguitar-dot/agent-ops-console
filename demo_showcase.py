"""Interactive End-to-End Showcase Simulation (`python demo_showcase.py`).

Runs completely offline using only the Python 3.11+ standard library (no API keys,
no network calls, no cloud accounts required). Walks through all five architectural
pillars in ~1 second:

1. Unified Multi-Provider Shift Dispatch (Claude + Codex + Gemini + Worktree Isolation)
2. PreToolUse Hard Guards & Pre-Commit Secret Firewall
3. Evidence-Gated Decision Cards & Out-of-Band Trusted Event Store (`ops_core`)
4. SHA-256 Digest-Bound Biometric Deploy Ticket & Post-Approval Tamper Rejection
5. Rolling 5-Hour Quota Throttling & Graceful Between-Turn Budget Pause
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))


def run_coro_sync(coro):
    """Drive an in-memory coroutine to completion without opening OS event-loop sockets."""
    try:
        while True:
            coro.send(None)
    except StopIteration as stop:
        return stop.value
    finally:
        coro.close()

from desktop.app_shell import FrameApi, tray_rgb
from desktop.opsconfig import load_config
from engine import ShiftEngine, check_worktree_overlap, evaluate_size_floor
from governance import WorklineBoard
from governance.deploy_ticket import DeployTarget, DeployTargetRegistry, DeployTicketStore
from guards import evaluate_tool_call, plain_b64_fragments, scan_line
from ops_core.examples.strict_usage import open_strict_store, submit_verified_event
from quota import BudgetLedger, UsageTracker


async def run_simulation() -> dict[str, object]:
    lines_out: list[str] = []
    emit = lines_out.append

    with tempfile.TemporaryDirectory(prefix="agent-ops-showcase-") as tmp:
        repo = Path(tmp)
        (repo / "dist").mkdir()
        artifact = repo / "dist" / "bundle.js"
        artifact.write_text("export const version = '1.0.0';\n", encoding="utf-8")

        # 1. Multi-Agent Shift Engine + Worktree Overlap Guard + Objective Sizing
        engine = ShiftEngine(repo)
        sizing = evaluate_size_floor(declared_size="medium", dirs=["engine", "guards"], files=["guards/guard_pretooluse.py"])
        s_claude = engine.open_shift(name="01-claude-impl", provider="claude", dirs=["engine"])
        overlap = check_worktree_overlap(
            {"name": "02-codex-refactor", "dirs": ["engine/sub"]},
            provider="codex",
            live_shifts=list(engine.shifts.values()),
            repo=repo,
            mode="block",
        )
        s_codex = engine.open_shift(name="02-codex-refactor", provider="codex", dirs=overlap["dirs"], worktree=overlap["worktree"])
        s_gemini = engine.open_shift(name="03-gemini-audit", provider="gemini", dirs=["docs"])

        await engine.send(s_claude.id, "Implement state transition validation")
        await engine.send(s_codex.id, "Verify edge cases in isolated worktree")
        await engine.send(s_gemini.id, "Audit schema compatibility")

        emit(f"[1/5 Engine] Ran 3 shifts ({s_claude.provider}, {s_codex.provider}, {s_gemini.provider}); "
             f"overlap auto-worktree={s_codex.worktree}; sensitive-path audit={sizing['need_audit']}")

        # 2. Hard Guards & Secret Scan
        deploy_code, _ = evaluate_tool_call({"tool_name": "Bash", "tool_input": {"command": "npx wrangler deploy"}})
        rm_code, _ = evaluate_tool_call({"tool_name": "Bash", "tool_input": {"command": "rm -rf build/"}})
        safe_code, _ = evaluate_tool_call({"tool_name": "Bash", "tool_input": {"command": "pytest -q tests"}})

        sample_vault_secret = "vault_demo_secret_987654321"
        b64_frags = plain_b64_fragments({sample_vault_secret})
        import base64
        encoded_leak = base64.b64encode(("prefix:" + sample_vault_secret).encode("utf-8")).decode("ascii")
        leak_hits = scan_line(f"data:text/plain;base64,{encoded_leak}", {sample_vault_secret}, set(), b64_frags)

        assert deploy_code == 2 and rm_code == 2 and safe_code == 0 and "vault-key" in leak_hits
        emit(f"[2/5 Guards] Blocked 'npx wrangler deploy' (exit={deploy_code}) & 'rm -rf' (exit={rm_code}); "
             f"allowed 'pytest' (exit={safe_code}); caught base64-encoded vault key ({leak_hits[0]})")

        # 3. Evidence-Gated Decision Cards & Trusted-Source Event Store (ops_core)
        board = WorklineBoard()
        board.ensure_line("core-split", "Console Plugin Split", "Extract zero-PII core")
        ok_bad, why_bad, _ = board.submit_card(
            line_id="core-split",
            by=s_claude.name,
            question="Should we spend $40/mo on dedicated worker?",
            options=["Approve", "Skip"],
            recommendation="Skip",
            stakes_html="<p>No table here</p>",
            gate={"reason": "spend", "evidence": {"amount": 40, "payee": "Cloud Provider"}},
        )
        valid_html = "<table><tr><th>Cost</th><th>Upside</th><th>Downside</th><th>Urgency</th></tr><tr><td>$40</td><td>Fast</td><td>Monthly fee</td><td>Low</td></tr></table>"
        ok_good, card_id, _ = board.submit_card(
            line_id="core-split",
            by=s_claude.name,
            question="Should we spend $40/mo on dedicated worker?",
            options=["Approve", "Skip"],
            recommendation="Skip",
            stakes_html=valid_html,
            gate={"reason": "spend", "evidence": {"amount": 40, "payee": "Cloud Provider"}},
        )
        with open_strict_store(":memory:") as store:
            trusted = {"kind": "entry", "id": "verified-gateway"}
            ev_res = submit_verified_event(store, {
                "schema": "ops-core.event/1",
                "event_id": "evt-demo-1",
                "dedupe_key": "demo-req-1",
                "type": "request_received",
                "item_id": "item-demo-1",
                "source": trusted,
                "causation_id": None,
                "expected_version": None,
                "at": "2026-11-19T12:00:00",
                "payload": {"goal": "Verify strict out-of-band identity", "project": "showcase", "text_ref": "req-1"},
            }, verified_identity=trusted)
            forged = store.apply({
                "schema": "ops-core.event/1",
                "event_id": "evt-forged",
                "dedupe_key": "forged-1",
                "type": "deploy_requested",
                "item_id": "item-demo-1",
                "source": {"kind": "owner", "id": "self-claimed-owner"},
                "causation_id": None,
                "expected_version": 1,
                "at": "2026-11-19T12:01:00",
                "payload": {"target": "web-app"},
            })

        assert not ok_bad and ok_good and ev_res.outcome == "applied" and forged.outcome == "rejected"
        emit(f"[3/5 Governance] Un-evidenced card rejected ({why_bad}); valid stakes card queued ({card_id}); "
             f"self-claimed owner event rejected ({forged.reason})")

        # 4. SHA-256 Digest-Bound Biometric Deploy Ticket
        registry = DeployTargetRegistry([
            DeployTarget("web-app", True, ("dist",), (("deploy-tool", "publish", "dist"),)),
        ])
        tickets = DeployTicketStore(repo, registry)
        tkt = tickets.prepare(
            target="web-app",
            commit_sha="a1b2c3d4e5f6",
            title="Release v1.0.0 bundle",
            by=s_claude.name,
            why="Ship verified UI layout fix",
            html_brief=valid_html,
        )
        snap = tickets.snapshot_hash(tkt.id)
        tickets.approve_biometric(tkt.id, passkey_cred_id="cred_faceid_01", viewed_snapshot_hash=snap)

        # Tamper with 1 byte on disk after approval -> runner MUST abort!
        artifact.write_text("export const version = '1.0.0-tampered';\n", encoding="utf-8")
        tamper_caught = False
        try:
            tickets.claim_and_run(tkt.id, current_head_sha="a1b2c3d4e5f6")
        except RuntimeError:
            tamper_caught = True

        # Restore clean artifact, prepare & approve fresh ticket -> deploys cleanly once
        artifact.write_text("export const version = '1.0.0';\n", encoding="utf-8")
        tkt2 = tickets.prepare(
            target="web-app",
            commit_sha="a1b2c3d4e5f6",
            title="Release v1.0.0 clean",
            by=s_claude.name,
            why="Re-verified clean artifact",
            html_brief=valid_html,
        )
        tickets.approve_biometric(tkt2.id, passkey_cred_id="cred_faceid_01", viewed_snapshot_hash=tickets.snapshot_hash(tkt2.id))
        deployed = tickets.claim_and_run(tkt2.id, current_head_sha="a1b2c3d4e5f6")
        assert tamper_caught and deployed.status == "deployed"
        emit(f"[4/5 Biometric Ticket] Post-approval 1-byte tamper aborted={tamper_caught}; "
             f"clean ticket {deployed.id[:8]} status={deployed.status} by {deployed.approved_by}")

        # 5. Quota Predictor, Per-Shift Budget Auto-Pause & Desktop Shell
        quota = UsageTracker(cap_5h_usd=50.0)
        quota.record_turn_cost(s_claude.id, 44.0)  # 88% of 5h window
        heavy_gate = quota.check_launch(provider="claude", model="claude-opus-4-5")
        light_gate = quota.check_launch(provider="claude", model="claude-sonnet-4-5")

        ledger = BudgetLedger()
        b_res = ledger.record_turn(
            shift_id=s_codex.id,
            provider="codex",
            budget={"tokens": 5000},
            codex_usage_cumulative={"input_tokens": 14000, "cached_input_tokens": 10000, "output_tokens": 1500},
            duration_ms=2400,
        )
        cfg = load_config()
        frame = FrameApi(port=4310)
        tear = frame.wf_tearoff("shifts")
        tray = tray_rgb(bridge_alive=True, orchestrator_idle=True)

        assert heavy_gate["action"] == "throttle_429" and light_gate["action"] == "allow" and b_res["paused"] is True
        emit(f"[5/5 Quota & Shell] 5h quota={quota.snapshot()['pct_5h']}% -> Opus={heavy_gate['action']}, Sonnet={light_gate['action']}; "
             f"Codex fresh-token budget paused={b_res['paused']}; tear-off={tear['ok']}, tray={tray.status}, owner={cfg['ownerName']}")

    return {"lines": lines_out, "ok": True}


def main() -> int:
    res = run_coro_sync(run_simulation())
    for ln in res["lines"]:  # type: ignore[union-attr]
        print(ln)
    print("All 5 Multi-Agent Operations Console subsystems verified offline.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
