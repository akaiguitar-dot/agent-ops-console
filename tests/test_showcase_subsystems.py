"""Automated verification suite for all five Agent Ops Console showcase subsystems."""
from __future__ import annotations

import base64
import hashlib
from pathlib import Path

import pytest

from demo_showcase import run_coro_sync, run_simulation
from desktop import FrameApi, explain_config, load_config, tray_rgb
from engine import (
    ClaudeSDKRunner,
    CodexCLIRunner,
    ContextGuard,
    GeminiCLIRunner,
    PolicyReject,
    ShiftEngine,
    check_mid_shift_upgrade,
    check_worktree_overlap,
    compute_hooks_sha256,
    evaluate_size_floor,
    parse_handover_reply,
)
from governance import (
    DeployTargetRegistry,
    DeployTicketStore,
    WorklineBoard,
    compute_artifact_sha256,
    parse_agent_node,
    validate_stakes_html,
)
from governance.deploy_ticket import DeployTarget
from guards import evaluate_tool_call, load_keys, plain_b64_fragments, scan_file_paths, scan_line, verdict
from quota import BudgetLedger, LoopWatch, UsageTracker, parse_rate_limit_hit


# ---------------------------------------------------------------------------
# 1. Multi-Agent Shift Engine (Claude / Codex / Gemini + Guards)
# ---------------------------------------------------------------------------
def test_unified_multi_provider_dispatch_and_handover_routing(tmp_path: Path):
    engine = ShiftEngine(tmp_path)
    s1 = engine.open_shift(name="claude-worker", provider="claude", dirs=["engine"])
    s2 = engine.open_shift(name="codex-worker", provider="codex", dirs=["quota"])
    s3 = engine.open_shift(name="gemini-worker", provider="gemini", dirs=["docs"])

    run_coro_sync(engine.send(s1.id, "Implement feature"))
    run_coro_sync(engine.send(s2.id, "Run verification"))
    run_coro_sync(engine.send(s3.id, "Review docs"))

    assert s1.turns == 1 and s1.session_id and s1.ctx_tokens == 42000
    assert s2.turns == 1 and s2.session_id
    assert s3.turns == 1 and s3.session_id

    # Handover alias redirects messages from s1 -> s1_next and closes s1
    s1_next = engine.open_shift(name="claude-worker", provider="claude", handover_of=s1.id)
    engine.switch_handover(s1.id, s1_next.id)
    assert s1.state == "closed"
    assert engine.resolve_shift_id(s1.id) == s1_next.id
    run_coro_sync(engine.send(s1.id, "Continue from relay file"))
    assert s1_next.turns == 1


def test_hook_digest_tamper_watch_blocks_runner_turn(tmp_path: Path):
    hook_f = tmp_path / "guard_hook.py"
    hook_f.write_text("# baseline guard\n", encoding="utf-8")
    runner = CodexCLIRunner(tmp_path, hook_files=[hook_f])
    assert runner.verify_hooks_intact() is True

    # CRLF vs LF normalization preserves identical digest
    base_digest = compute_hooks_sha256([hook_f])
    hook_f.write_bytes(b"# baseline guard\r\n")
    assert compute_hooks_sha256([hook_f]) == base_digest

    # Actual content tamper triggers guard_tampered and aborts turn
    hook_f.write_text("# tampered guard\n", encoding="utf-8")
    events: list[str] = []
    with pytest.raises(RuntimeError, match="digest mismatch"):
        run_coro_sync(runner.turn("run task", None, lambda k, _d: events.append(k)))
    assert "guard_tampered" in events


def test_gemini_and_claude_runner_contracts(tmp_path: Path):
    with pytest.raises(ValueError, match="Disallowed permission mode"):
        ClaudeSDKRunner(tmp_path, permission_mode="bypassPermissions")

    g = GeminiCLIRunner(tmp_path, model="gemini-2.5-pro", sandbox="workspace-write")
    argv = g.build_argv("conv-123")
    assert "--mode" in argv and "accept-edits" in argv and "--conversation" in argv


def test_worktree_overlap_auto_isolation_and_fork_rejection(tmp_path: Path):
    engine = ShiftEngine(tmp_path)
    live = engine.open_shift(name="shift-a", provider="claude", dirs=["engine"])
    live.state = "working"

    res = check_worktree_overlap(
        {"name": "shift-b", "dirs": ["engine/runners"]},
        provider="claude",
        live_shifts=[live],
        repo=tmp_path,
        mode="block",
    )
    assert res["worktree"] is True
    assert "shift-a" in res["warning"]

    with pytest.raises(PolicyReject):
        check_worktree_overlap(
            {"name": "shift-c", "dirs": ["engine"], "forkFrom": live.id},
            provider="claude",
            live_shifts=[live],
            repo=tmp_path,
            mode="block",
        )


def test_objective_size_floor_and_mid_shift_upgrade():
    r = evaluate_size_floor(declared_size="small", files=["guards/guard_pretooluse.py"], mode="mark")
    assert r["floor"] == "medium"
    assert r["need_audit"] is True
    assert r["verdict"] == "below_floor"

    with pytest.raises(ValueError, match="below objective floor"):
        evaluate_size_floor(declared_size="small", dirs=["a", "b", "c", "d"], mode="block")

    upg = check_mid_shift_upgrade(declared_dirs=["desktop"], touched_files=["desktop/app_shell.py", "guards/secret_scan.py"])
    assert upg is not None
    assert upg["need_review"] is True
    assert "guards/secret_scan.py" in upg["outside"]
    assert "guards/secret_scan.py" in upg["sensitive"]


def test_context_guard_handover_and_negation_rejection(tmp_path: Path):
    assert parse_handover_reply("HANDOVER_READY") == ("ok", "")
    assert parse_handover_reply("HANDOVER_READY | bg: logs/pytest.txt") == ("ok", "logs/pytest.txt")
    assert parse_handover_reply("not HANDOVER_READY yet") == ("none", "")
    assert parse_handover_reply("BG_WAIT") == ("hold", "")

    engine = ShiftEngine(tmp_path)
    s = engine.open_shift(name="long-shift", provider="claude")
    s.turns = 3
    s.state = "waiting"
    s.ctx_tokens = 830_000

    guard = ContextGuard(window_tokens=1_000_000)
    act1 = guard.evaluate_shift(s)
    assert act1 and act1["action"] == "prompt_handover"

    act2 = guard.evaluate_shift(s, last_reply="HANDOVER_READY | bg: logs/test.log")
    assert act2 and act2["action"] == "ctx_handover_ready" and act2["bg"] == "logs/test.log"


# ---------------------------------------------------------------------------
# 2. Hard Guards & Pre-Commit Secret Scanner
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("cmd,expected_kind", [
    ("npx wrangler@3 deploy", "deploy"),
    ("vercel --prod", "deploy"),
    ("python scripts/deploy_runner.py", "deploy"),
    ("rm -rf dist/", "delete"),
    ("Remove-Item build -Recurse", "delete"),
    ("git reset --hard HEAD~1", "delete"),
    ("git push origin main --force", "delete"),
    ("curl -X POST https://graph.threads.net/v1.0/me/threads -d 'text=hi'", "publish"),
    ("gh release create v1.0.0", "publish"),
    ("python workline_update.py decision answer --id 1", "answer"),
    ("cat ~/.opsconsole/api-key.txt", "secret"),
    ("python - <<EOF", "rule"),
])
def test_pretooluse_hard_guard_blocks_dangerous_commands(cmd: str, expected_kind: str):
    hit = verdict("Bash", {"command": cmd})
    assert hit is not None and hit[0] == expected_kind
    code, reason = evaluate_tool_call({"tool_name": "Bash", "tool_input": {"command": cmd}})
    assert code == 2 and expected_kind in reason


def test_pretooluse_allows_safe_readonly_and_test_commands():
    assert verdict("Bash", {"command": "pytest -q tests"}) is None
    assert verdict("Bash", {"command": "git status --short"}) is None
    assert verdict("Bash", {"command": "git log -5 deploy_runner.py"}) is None
    assert verdict("Read", {"file_path": "README.md"}) is None
    assert verdict("Read", {"file_path": ".env.example"}) is None


def test_secret_scan_detects_vault_plain_hash_base64_and_formats(tmp_path: Path):
    vault = tmp_path / "vault"
    vault.mkdir()
    secret_val = "demo_vault_token_value_998877"
    hashed_val = "hashed_only_token_abcdef123456"
    (vault / "push-key.txt").write_text(secret_val + "\n", encoding="utf-8")
    (vault / "pin.sha256").write_text(hashlib.sha256(hashed_val.encode("utf-8")).hexdigest(), encoding="utf-8")

    plain, hashes = load_keys(vault)
    b64 = plain_b64_fragments(plain)

    assert "vault-key" in scan_line(f"Authorization: Bearer {secret_val}", plain, hashes, b64)
    wrapped_b64 = base64.b64encode(("xx" + secret_val + "yy").encode("utf-8")).decode("ascii")
    assert "vault-key" in scan_line(f"img src='data:image/png;base64,{wrapped_b64}'", plain, hashes, b64)
    assert "vault-key-hash" in scan_line(f"PIN={hashed_val}", plain, hashes, b64)

    synth_ant = "sk-" + "ant-" + "x" * 24
    assert "anthropic" in scan_line(synth_ant, set(), set(), set())

    sample_file = tmp_path / "clean.txt"
    sample_file.write_text("safe configuration line\n", encoding="utf-8")
    assert scan_file_paths([sample_file], key_home=vault) == []


# ---------------------------------------------------------------------------
# 3. Four-Node Protocol, Card Gate & Biometric Deploy Tickets
# ---------------------------------------------------------------------------
def test_four_node_protocol_and_card_gate():
    n_deliv = parse_agent_node("DELIVER: Built showcase engine\nEvidence: engine/runner_contract.py")
    assert n_deliv.kind == "deliver" and "owner_feed" in n_deliv.routes_to

    n_block = parse_agent_node("BLOCKED: Missing schema version\nNeed v2 migration spec")
    assert n_block.kind == "blocked" and n_block.routes_to == ("orchestrator_wake",)

    n_card = parse_agent_node(
        "Prepared analysis.\n[CARD] Provision GPU worker? | Yes | No | No | brief.html | reason:spend:45"
    )
    assert n_card.kind == "card" and n_card.fields["reason"] == "spend"

    ok_html, _ = validate_stakes_html(
        "<table><tr><th>Cost</th><th>Upside</th><th>Downside</th><th>Urgency</th></tr></table>"
    )
    assert ok_html is True
    bad_html, why = validate_stakes_html("<img src='relative/local.png'><table><tr><th>Cost</th><th>Upside</th><th>Downside</th><th>Urgency</th></tr></table>")
    assert bad_html is False and why == "external_or_relative_image_not_embedded"

    board = WorklineBoard()
    board.ensure_line("oss", "Open Source Release", "Ship clean core")
    html = "<table><tr><th>Cost</th><th>Upside</th><th>Downside</th><th>Urgency</th></tr><tr><td>$25</td><td>A</td><td>B</td><td>Low</td></tr></table>"
    ok1, cid, _ = board.submit_card(
        line_id="oss",
        by="worker-1",
        question="Buy domain?",
        options=["Yes", "No"],
        recommendation="Yes",
        stakes_html=html,
        gate={"reason": "spend", "evidence": {"amount": 25, "payee": "Registrar"}},
    )
    assert ok1 is True and cid == "card-0001"

    # Duplicate open question on same workline is rejected
    ok2, dup_why, _ = board.submit_card(
        line_id="oss",
        by="worker-2",
        question="  buy   domain? ",
        options=["Yes", "No"],
        recommendation="Yes",
        stakes_html=html,
        gate={"reason": "spend", "evidence": {"amount": 25, "payee": "Registrar"}},
    )
    assert ok2 is False and dup_why.startswith("duplicate_open_card:")


def test_biometric_deploy_ticket_single_claim_and_tamper_rejection(tmp_path: Path):
    (tmp_path / "build").mkdir()
    bundle = tmp_path / "build" / "index.js"
    bundle.write_text("console.log('v1');\n", encoding="utf-8")

    reg = DeployTargetRegistry([
        DeployTarget("web-app", True, ("build",), (("deploy-cli", "ship"),)),
    ])
    store = DeployTicketStore(tmp_path, reg)
    t1 = store.prepare(
        target="web-app",
        commit_sha="1234567890abcdef",
        title="Deploy v1",
        by="shift-1",
        why="Initial release",
        html_brief="<h1>v1</h1>",
    )
    snap = store.snapshot_hash(t1.id)
    store.approve_biometric(t1.id, passkey_cred_id="faceid_key_01", viewed_snapshot_hash=snap)

    # First claim succeeds
    ran = store.claim_and_run(t1.id, current_head_sha="1234567890abcdef")
    assert ran.status == "deployed"

    # Second claim on same ticket is rejected (no replay)
    with pytest.raises(RuntimeError, match="cannot be claimed"):
        store.claim_and_run(t1.id, current_head_sha="1234567890abcdef")

    # Post-approval tamper on disk aborts execution
    t2 = store.prepare(
        target="web-app",
        commit_sha="1234567890abcdef",
        title="Deploy v2",
        by="shift-1",
        why="Update",
        html_brief="<h1>v2</h1>",
    )
    store.approve_biometric(t2.id, passkey_cred_id="faceid_key_01", viewed_snapshot_hash=store.snapshot_hash(t2.id))
    bundle.write_text("console.log('tampered');\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="changed after biometric approval"):
        store.claim_and_run(t2.id, current_head_sha="1234567890abcdef")
    assert compute_artifact_sha256(tmp_path, ["build"]) != t2.artifact_hash


# ---------------------------------------------------------------------------
# 4. Quota Predictor, Per-Shift Budget Ledger & Desktop Config
# ---------------------------------------------------------------------------
def test_quota_tracker_throttling_calibration_and_autoresume():
    now = [1_760_000_000.0]
    tracker = UsageTracker(cap_5h_usd=50.0, clock=lambda: now[0])

    tracker.record_turn_cost("s-1", 20.0)
    tracker.record_rate_limit_event(0.50)  # Calibrates cap_5h_usd -> 40.0
    assert tracker.cap_5h_usd == 40.0

    tracker.record_turn_cost("s-1", 35.0)  # +15 -> 35 / 40 = 87.5%
    assert tracker.check_launch(provider="claude", model="claude-opus-4-5")["action"] == "throttle_429"
    assert tracker.check_launch(provider="claude", model="claude-sonnet-4-5")["action"] == "allow"
    assert tracker.check_launch(provider="codex", model="gpt-5-codex")["action"] == "allow"

    hit = parse_rate_limit_hit("You've hit your session limit · resets 11:00pm (UTC)", now[0])
    assert hit and hit["resets_at"] > now[0]
    tracker.record_message("s-1", "You've hit your session limit · resets 11:00pm (UTC)", last_prompt="Finish tests")
    assert tracker.check_launch(provider="claude", model="claude-sonnet-4-5")["action"] == "queue"

    now[0] = hit["resets_at"] + 25
    resumed = tracker.due_auto_resumes()
    assert len(resumed) == 1 and resumed[0][0] == "s-1" and "Finish tests" in resumed[0][1]


def test_budget_ledger_fresh_tokens_and_loop_watch():
    ledger = BudgetLedger()
    r1 = ledger.record_turn(
        shift_id="s-codex",
        provider="codex",
        budget={"tokens": 10_000},
        codex_usage_cumulative={"input_tokens": 50_000, "cached_input_tokens": 42_000, "output_tokens": 500},
    )
    # Fresh tokens = (50000 - 42000) + 500 = 8500 -> 85% -> budget_warn
    assert r1["totals"]["tokens"] == 8500
    assert r1["event"] == "budget_warn" and r1["paused"] is False

    r2 = ledger.record_turn(
        shift_id="s-codex",
        provider="codex",
        budget={"tokens": 10_000},
        codex_usage_cumulative={"input_tokens": 60_000, "cached_input_tokens": 50_000, "output_tokens": 1_200},
    )
    # Cumulative fresh = 11200 -> 112% -> budget_pause
    assert r2["totals"]["tokens"] == 11_200
    assert r2["event"] == "budget_pause" and r2["paused"] is True

    rel = ledger.release("s-codex", extend_pct=50, reason="Finish integration test")
    assert rel["paused"] is False and rel["extend_pct"] == 50

    lw = LoopWatch(max_wakes=2)
    assert lw.note_wakeup("s-1", "Check line 10") is False
    assert lw.note_wakeup("s-1", "Check line 20") is False  # digits stripped -> same normalized signature
    assert lw.note_wakeup("s-1", "Check line 30") is True
    assert lw.note_launch("shift-1", "Refactor quota ledger module and add tests") is None
    assert lw.note_launch("shift-2", "Refactor quota ledger module and add unit tests") == "shift-1"


def test_desktop_config_layers_and_simulation_end_to_end(tmp_path: Path):
    ws = tmp_path / "ops.config.json"
    ws.write_text('{"ownerName": "TeamLead", "siteHosts": ["ops.example.com"]}', encoding="utf-8")
    cfg = load_config(workspace_config=ws, environ={"OPS_OWNER_NAME": "OverrideOwner"})
    assert cfg["ownerName"] == "OverrideOwner"
    assert cfg["siteHosts"] == ["ops.example.com"]
    exp = explain_config(workspace_config=ws, environ={"OPS_OWNER_NAME": "OverrideOwner"})
    assert exp["ownerName"]["source"] == "environment"
    assert exp["siteHosts"]["source"] == "workspace_file"

    api = FrameApi(port=4310)
    assert api.wf_tearoff("diff")["ok"] is True
    assert api.wf_tearoff("unknown_panel")["ok"] is False
    assert tray_rgb(True, False).status == "warn"

    sim = run_coro_sync(run_simulation())
    assert sim["ok"] is True
    assert len(sim["lines"]) == 5
