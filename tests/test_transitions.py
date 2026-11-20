"""包 1-②:純狀態轉移核心 —— 每種合法 / 非法轉移都有案例。

分兩層:
  A. 「狀態 × 事件」全表(19 狀態 × 30 種事件):合法表是照設計文件手寫的字面值,跟程式分開寫,
     兩邊對不上就是有一邊錯。合法 → applied 且新工作檔過跨欄位檢查;遲到可容忍的事件 → history_only;其餘 → rejected。
  B. 每條規則的具體案例(交件≠完成、部署≠結案、缺驗收、取消不抹掉在途 …)。
"""
import copy

import pytest

from ops_core.core.engine import decide
from ops_core.core.schema import check_item
from ops_core.core.states import ACTIVE, EVENT_TYPES, STATES
from helpers import World, build, make_event, stamp

ALL = set(STATES)
ACTIVE_S = set(ACTIVE)

# ---- 照設計文件第四節手寫的合法表(獨立於 core/engine.py)----
LEGAL = {
    "intake_validated": {"received"},
    "interpreted": {"to_interpret"},
    "clarification_needed": {"to_interpret"},
    "clarification_provided": {"needs_clarification"},
    "dispatched": {"to_dispatch"},
    "work_delivered": {"running", "needs_revision", "awaiting_ack"},
    "card_raised": {"running", "needs_architect", "to_verify", "awaiting_owner"},
    "answer_received": {"awaiting_owner"},
    "wait_timeout": {"awaiting_owner", "awaiting_external", "awaiting_deploy_approval", "blocked"},
    "revision_requested": {"received", "to_interpret", "needs_clarification", "to_dispatch", "awaiting_ack", "running",
                           "to_verify", "awaiting_owner", "awaiting_external", "needs_revision",
                           "awaiting_deploy_approval", "awaiting_deploy_result", "blocked", "needs_architect",
                           "needs_handoff"},
    "verification_recorded": {"to_verify"},
    "verification_concluded": {"to_verify"},
    "external_step_registered": {"running"},
    "external_verified": {"awaiting_external"},
    "deploy_ticket_linked": {"to_verify"},
    "deploy_approved": {"awaiting_deploy_approval"},
    "deploy_rejected": {"awaiting_deploy_approval"},
    "deploy_result": {"awaiting_deploy_result"},
    "blocker_reported": {"running", "awaiting_ack", "needs_revision"},
    "blocker_cleared": {"blocked"},
    "escalated": {"running", "needs_revision", "to_verify"},
    "architect_disposed": {"needs_architect"},
    "handoff_requested": {"running", "needs_revision", "awaiting_owner", "awaiting_external", "blocked",
                          "needs_architect", "awaiting_ack", "to_verify"},
    "handoff_packaged": {"needs_handoff"},
    "handoff_acked": {"needs_handoff"},
    "owner_closed": ALL,
    "pause_requested": ACTIVE_S - {"paused", "delivery_unknown"},
    "resume_requested": {"paused", "cancelled"},
    "cancel_requested": ACTIVE_S,
    "routing_updated": ALL,
}
# 字面值:狀態不對、又沒有對應的開著的等待時,只留歷史(不是 rejected)的事件。照設計文件手寫,不從實作取。
LATE = {"work_delivered", "answer_received", "deploy_approved", "deploy_rejected", "deploy_result", "external_verified",
        "verification_recorded"}
# 這幾種跟「命令帳本」有關,內容決定結果,另有專門測試(見 test_store / test_continuity)
LEDGER_DEPENDENT = {"receipt", "delivery_unknown", "delivery_resolved", "command_voided", "command_sending", "request_received"}
# 合法但在終局狀態只留歷史
TERMINAL_HISTORY_ONLY = {"owner_closed", "routing_updated"}

MATRIX_TYPES = sorted(set(EVENT_TYPES) - LEDGER_DEPENDENT)


def test_matrix_covers_every_non_ledger_event_type():
    assert set(LEGAL) == set(MATRIX_TYPES)


def canon(w, t):
    """對 w 目前的狀態,組一個「欄位都合理」的事件。狀態不合就該被擋,內容不是被擋的理由。"""
    it = w.item
    o = it["owner"]
    ses = o["session"] if o else "S1"
    run = o["run_id"] if o else "run-x"
    h = w.latest_hash()
    ev = None
    P = {
        "intake_validated": {"text_ref": "t"},
        "interpreted": {"plan": "p", "acceptance": [{"id": "c1", "required": True}]},
        "clarification_needed": {"questions": ["q"]},
        "clarification_provided": {"text_ref": "t"},
        "dispatched": {"owner_session": "S2", "run_id": "run-new", "config_hash": "c", "input_hash": "i"},
        "work_delivered": {"run_id": run, "req_version": it["requirement_version"],
                           "artifacts": [{"path": "p", "type": "file", "hash": "h-new"}]},
        "card_raised": {"card_id": "card-new", "req_version": it["requirement_version"]},
        "answer_received": {"card_id": (it["waiting"] or {}).get("card_id", "card-none"), "req_version": it["requirement_version"],
                            "answer_ref": "a", "verified": True},
        "wait_timeout": {"timeout_seq": 1},
        "revision_requested": {"text_ref": "t-new"},
        "verification_recorded": {"condition_id": "c1", "status": "passed", "bundle_hash": h,
                                  "req_version": it["requirement_version"], "evidence": w.evidence()},
        "verification_concluded": {"verdict": "fail", "reason": "x"},
        "external_step_registered": {"step": "s", "verifier": "v"},
        "external_verified": {"step": (it["waiting"] or {}).get("step", "s"), "result": "ok"},
        "deploy_ticket_linked": {"ticket_id": "T9", "bundle_hash": h},
        "deploy_approved": {"ticket_id": (it["deploy"] or {}).get("ticket_id", "T9"), "approval_source": "faceid"},
        "deploy_rejected": {"ticket_id": (it["deploy"] or {}).get("ticket_id", "T9")},
        "deploy_result": {"ticket_id": (it["deploy"] or {}).get("ticket_id", "T9"), "success": True,
                          "bundle_hash": (it["deploy"] or {}).get("bundle_hash", h)},
        "blocker_reported": {"reason": "r", "blocker_owner": "b", "unblock_condition": "u"},
        "blocker_cleared": {"basis": "b"},
        "escalated": {"reason": "r"},
        "architect_disposed": {"next": "to_dispatch"},
        "handoff_requested": {"handoff_id": "ho-n", "reason": "r"},
        "handoff_packaged": {"handoff_id": (it["handoff"] or {}).get("handoff_id", "ho-n"), "package_hash": "pk",
                             "req_version": it["requirement_version"]},
        "handoff_acked": {"handoff_id": (it["handoff"] or {}).get("handoff_id", "ho-n"), "new_session": "S9",
                          "run_id": "run-h", "package_hash": "pk", "req_version": it["requirement_version"]},
        "owner_closed": {"session": ses},
        "pause_requested": {"decision_source": "owner"},
        "resume_requested": {"decision_source": "owner"},
        "cancel_requested": {"decision_source": "owner", "reason": "r"},
        "routing_updated": {"preferred_session": "S7"},
    }[t]
    kw = {}
    if t == "handoff_acked":
        kw["source"] = {"kind": "session", "id": "S9"}
    return w.event(t, P, **kw)


def prepared(state, etype):
    """交接回執要先有包好的交接包;其他事件直接用該狀態的標準路徑。"""
    w = build(state)
    if etype == "handoff_acked" and state == "needs_handoff":
        w.ok("handoff_packaged", {"handoff_id": w.item["handoff"]["handoff_id"], "package_hash": "pk",
                                  "req_version": w.rv})
    return w


@pytest.mark.parametrize("etype", MATRIX_TYPES)
@pytest.mark.parametrize("state", STATES)
def test_transition_matrix(state, etype):
    w = prepared(state, etype)
    before = copy.deepcopy(w.item)
    ev = canon(w, etype)
    d = decide(w.item, ev)
    legal = state in LEGAL[etype]
    if legal and state in ("done", "cancelled") and etype in TERMINAL_HISTORY_ONLY:
        assert d.outcome == "history_only", (state, etype, d.reason)
    elif legal and etype == "owner_closed" and w.item["owner"] is None:     # 還沒派工就沒有承辦可關
        assert d.outcome == "history_only" and d.reason == "not_current_owner"
    elif legal:
        assert d.outcome == "applied", (state, etype, d.outcome, d.reason)
        assert d.item["version"] == before["version"] + 1
        assert d.item["last_event_id"] == ev["event_id"]
        assert check_item(d.item) == []
    elif etype in LATE:
        assert d.outcome == "history_only", (state, etype, d.outcome, d.reason)
    else:
        assert d.outcome == "rejected", (state, etype, d.outcome, d.reason)
        assert d.reason.startswith("illegal_transition")
    if d.outcome != "applied":
        assert d.item == before                        # 沒轉移 = 工作檔一個字都沒動
    assert w.item == before                            # decide 是純的:不改傳進去的東西


def test_matrix_size():
    """19 狀態 × 30 種 = 570 格,每格都有人檢查(帳本相關的 5 種另有專門測試)。"""
    assert len(STATES) * len(MATRIX_TYPES) == 19 * 30


# ---------- 預期的下一個狀態(主要路徑)----------
@pytest.mark.parametrize("state,etype,expected", [
    ("received", "intake_validated", "to_interpret"),
    ("to_interpret", "interpreted", "to_dispatch"),
    ("to_interpret", "clarification_needed", "needs_clarification"),
    ("needs_clarification", "clarification_provided", "to_interpret"),
    ("to_dispatch", "dispatched", "awaiting_ack"),
    ("running", "work_delivered", "to_verify"),
    ("awaiting_ack", "work_delivered", "to_verify"),         # 亂序:交件比接收回執先到
    ("needs_revision", "work_delivered", "to_verify"),
    ("running", "card_raised", "awaiting_owner"),
    ("needs_architect", "card_raised", "awaiting_owner"),
    ("to_verify", "card_raised", "awaiting_owner"),
    ("awaiting_owner", "answer_received", "awaiting_ack"),   # 答案先回原班,等接收
    ("running", "external_step_registered", "awaiting_external"),
    ("awaiting_external", "external_verified", "running"),
    ("to_verify", "deploy_ticket_linked", "awaiting_deploy_approval"),
    ("awaiting_deploy_approval", "deploy_approved", "awaiting_deploy_result"),
    ("awaiting_deploy_approval", "deploy_rejected", "needs_architect"),
    ("awaiting_deploy_result", "deploy_result", "to_verify"),   # 部署≠結案:回去驗
    ("running", "blocker_reported", "blocked"),
    ("awaiting_ack", "blocker_reported", "blocked"),
    ("needs_revision", "blocker_reported", "blocked"),
    ("blocked", "blocker_cleared", "running"),
    ("running", "escalated", "needs_architect"),
    ("needs_architect", "architect_disposed", "to_dispatch"),
    ("running", "handoff_requested", "needs_handoff"),
    ("needs_handoff", "handoff_acked", "running"),
    ("running", "pause_requested", "paused"),
    ("paused", "resume_requested", "running"),
    ("running", "cancel_requested", "cancelled"),
    ("paused", "cancel_requested", "cancelled"),
    ("cancelled", "resume_requested", "to_dispatch"),
    ("to_verify", "verification_concluded", "needs_revision"),   # fail
    ("received", "revision_requested", "to_interpret"),
    ("to_dispatch", "revision_requested", "to_interpret"),
    ("running", "revision_requested", "needs_revision"),
    ("awaiting_owner", "revision_requested", "needs_revision"),
    ("to_verify", "revision_requested", "needs_revision"),
    ("needs_handoff", "revision_requested", "needs_handoff"),
    ("running", "routing_updated", "running"),
    ("blocked", "wait_timeout", "blocked"),
    ("awaiting_owner", "wait_timeout", "awaiting_owner"),
])
def test_expected_next_state(state, etype, expected):
    w = prepared(state, etype)
    ev = canon(w, etype)
    d = decide(w.item, ev)
    assert d.applied, d.reason
    assert d.item["state"] == expected


def test_pass_verification_goes_done():
    w = build("to_verify")
    w.verify_all()
    assert w.ok("verification_concluded", {"verdict": "pass"}).item["state"] == "done"


# ============================================================ B. 規則
class TestCreation:
    def test_unknown_item_rejected_unless_request(self):
        d = decide(None, make_event("W9", 1, "intake_validated", {"text_ref": "t"}))
        assert d.outcome == "rejected" and d.reason == "unknown_item"

    def test_request_creates_received(self):
        w = World()
        d = w.start()
        assert d.item["state"] == "received" and d.item["version"] == 1 and d.item["requirement_version"] == 1

    def test_second_request_for_same_item_rejected(self):
        w = build("running")
        d = w.send("request_received", {"goal": "g", "project": "p", "text_ref": "t"})
        assert d.outcome == "rejected" and d.reason == "item_exists"

    def test_item_id_mismatch_rejected(self):
        w = build("running")
        ev = make_event("OTHER", 50, "routing_updated", {"preferred_session": "S"})
        assert decide(w.item, ev).reason == "item_mismatch"

    def test_invalid_event_never_reaches_a_handler(self):
        w = build("running")
        ev = w.event("blocker_reported", {"reason": "r"})       # 缺兩個必填
        d = decide(w.item, ev)
        assert d.outcome == "rejected" and d.reason.startswith("invalid_event")


class TestDispatchAndAcceptanceGate:
    def test_cannot_leave_interpretation_without_required_acceptance(self):
        w = World()
        w.to_to_interpret()
        d = w.send("interpreted", {"plan": "p", "acceptance": [{"id": "c1", "required": False}]})
        assert d.outcome == "rejected" and d.reason == "missing_acceptance"
        d = w.send("interpreted", {"plan": "p"})
        assert d.reason == "missing_acceptance"
        assert w.state == "to_interpret"

    def test_dispatch_creates_run_owner_generation_and_one_command(self):
        w = World()
        w.to_awaiting_ack(session="S1", run="run-1")
        it = w.item
        assert it["owner"] == {"session": "S1", "generation": 1, "closed": False, "run_id": "run-1"}
        assert len(it["runs"]) == 1 and it["runs"][0]["ended_at"] is None
        assert len(w.commands) == 1 and w.commands[0]["kind"] == "dispatch" and w.commands[0]["target"] == "S1"
        assert w.commands[0]["command_id"] == f"cmd:{w.log[-1][0]['event_id']}:1"      # 由事件 id 推出,重播一致
        assert it["commands"][w.commands[0]["command_id"]]["status"] == "pending"
        assert it["awaiting_command"] == w.commands[0]["command_id"]

    def test_run_id_cannot_be_reused(self):
        w = build("to_dispatch")
        w.ok("dispatched", {"owner_session": "S1", "run_id": "run-1", "config_hash": "c", "input_hash": "i"})
        w.ack(w.cmd("dispatch")["command_id"], "failed")             # 回到待派工
        assert w.state == "to_dispatch"
        d = w.send("dispatched", {"owner_session": "S2", "run_id": "run-1", "config_hash": "c", "input_hash": "i"})
        assert d.outcome == "rejected" and d.reason == "run_id_reused"

    def test_redispatch_after_failure_bumps_generation(self):
        w = World()
        w.to_awaiting_ack(run="run-1")
        w.ack(w.cmd()["command_id"], "failed")
        assert w.state == "to_dispatch" and w.item["runs"][0]["result"] == "failed"
        w.ok("dispatched", {"owner_session": "S2", "run_id": "run-2", "config_hash": "c", "input_hash": "i"})
        assert w.item["owner"]["generation"] == 2 and w.item["owner"]["session"] == "S2"


class TestDeliveryIsNotCompletion:
    def test_delivery_moves_to_verify_not_done(self):
        w = build("running")
        d = w.deliver()
        assert d.item["state"] == "to_verify"
        assert d.item["artifacts"][-1]["hash"] == "h1"
        assert d.item["runs"][-1]["result"] == "delivered"

    def test_conclude_pass_without_evidence_rejected(self):
        w = build("to_verify")
        d = w.conclude("pass")
        assert d.outcome == "rejected" and d.reason == "missing_evidence:c1"
        assert w.state == "to_verify"

    def test_conclude_pass_with_failed_required_condition_rejected(self):
        w = build("to_verify")
        w.ok("verification_recorded", {"condition_id": "c1", "status": "failed", "bundle_hash": w.latest_hash(),
                                       "req_version": w.rv, "evidence": w.evidence()})
        assert w.conclude("pass").reason == "missing_evidence:c1"

    def test_optional_condition_does_not_block_completion(self):
        w = build("to_verify")
        w.verify_all()                      # 只驗必要的 c1
        assert w.conclude("pass").applied

    def test_evidence_for_old_artifact_is_history_only(self):
        w = build("to_verify")
        d = w.record("c1", h="h-old")
        assert d.outcome == "history_only" and d.reason == "stale_artifact"
        assert w.conclude("pass").reason == "missing_evidence:c1"

    def test_evidence_for_old_requirement_is_history_only(self):
        w = build("to_verify")
        d = w.send("verification_recorded", {"condition_id": "c1", "status": "passed", "bundle_hash": w.latest_hash(),
                                             "req_version": 99, "evidence": w.evidence()})
        assert d.reason == "stale_version"

    def test_unknown_condition_rejected(self):
        w = build("to_verify")
        assert w.record("zzz").reason == "unknown_condition"

    def test_fail_verdict_needs_a_reason_or_failed_condition(self):
        w = build("to_verify")
        assert w.conclude("fail").reason == "fail_needs_failed_condition_or_reason"
        assert w.conclude("fail", reason="測試紅燈").applied

    def test_fail_goes_back_to_same_owner_with_command(self):
        w = build("to_verify")
        d = w.conclude("fail", reason="測試紅燈")
        assert d.item["state"] == "needs_revision" and d.item["owner"]["session"] == "S1"
        c = d.commands[0]
        assert c["kind"] == "resume_owner" and c["target"] == "S1" and c["payload"]["failure"] == "測試紅燈"

    def test_new_delivery_resets_old_evidence(self):
        w = build("to_verify")
        w.verify_all()
        w.conclude("fail", reason="再改")
        w.deliver(h="h2")
        c1 = w.item["acceptance"]["conditions"][0]
        assert c1["status"] == "pending" and c1["evidence"] is None
        assert w.item["acceptance"]["history"], "舊證據要進歷史,不是消失"
        assert w.conclude("pass").reason == "missing_evidence:c1"

    def test_delivery_from_wrong_session_is_history_only(self):
        w = build("running")
        d = w.deliver(session="S-intruder")
        assert d.outcome == "history_only" and d.reason == "not_current_owner"

    def test_delivery_with_wrong_run_is_history_only(self):
        w = build("running")
        assert w.deliver(run="run-old").reason == "not_current_owner"

    def test_ai_session_cannot_conclude(self):
        w = build("to_verify")
        w.verify_all()
        d = w.send("verification_concluded", {"verdict": "pass"}, source={"kind": "session", "id": "S1"})
        assert d.outcome == "rejected" and d.reason.startswith("invalid_event")


class TestDeployIsNotClosing:
    def test_deploy_result_only_returns_to_verify(self):
        w = build("awaiting_deploy_result")
        d = w.ok("deploy_result", {"ticket_id": "T1", "success": True, "bundle_hash": w.latest_hash()})
        assert d.item["state"] == "to_verify" and d.item["deploy"]["completed"] is True

    def test_deploy_resets_verification(self):
        w = build("to_verify")
        w.verify_all()
        w.ok("deploy_ticket_linked", {"ticket_id": "T1", "bundle_hash": w.latest_hash()})
        w.ok("deploy_approved", {"ticket_id": "T1", "approval_source": "passcode"})
        w.ok("deploy_result", {"ticket_id": "T1", "success": True, "bundle_hash": w.latest_hash()})
        assert w.item["acceptance"]["conditions"][0]["status"] == "pending"
        assert w.conclude("pass").reason == "missing_evidence:c1"
        w.verify_all()
        assert w.conclude("pass").applied

    def test_requires_deploy_blocks_done_until_deployed(self):
        w = World()
        w.to_to_verify(requires_deploy=True)
        w.verify_all()
        d = w.conclude("pass")
        assert d.outcome == "rejected" and d.reason == "deploy_not_completed"

    def test_deploy_ticket_must_match_latest_artifact(self):
        w = build("to_verify")
        d = w.send("deploy_ticket_linked", {"ticket_id": "T1", "bundle_hash": "h-other"})
        assert d.reason == "artifact_mismatch"

    def test_wrong_ticket_cannot_be_approved(self):
        w = build("awaiting_deploy_approval")
        d = w.send("deploy_approved", {"ticket_id": "T-other", "approval_source": "faceid"})
        assert d.outcome == "rejected" and d.reason == "ticket_mismatch"

    def test_ai_session_cannot_approve_deploy(self):
        w = build("awaiting_deploy_approval")
        d = w.send("deploy_approved", {"ticket_id": "T1", "approval_source": "faceid"}, source={"kind": "session", "id": "S1"})
        assert d.outcome == "rejected" and d.reason.startswith("invalid_event")

    def test_failed_deploy_goes_to_architect(self):
        w = build("awaiting_deploy_result")
        d = w.ok("deploy_result", {"ticket_id": "T1", "success": False, "bundle_hash": w.latest_hash()})
        assert d.item["state"] == "needs_architect" and d.item["escalation"]["reason"] == "deploy_failed"

    def test_deploy_result_for_other_ticket_is_history(self):
        w = build("awaiting_deploy_result")
        d = w.send("deploy_result", {"ticket_id": "T-old", "success": True, "bundle_hash": w.latest_hash()})
        assert d.outcome == "history_only" and d.reason == "stale_ticket"

    def test_deploy_result_before_approval_is_late_history(self):
        w = build("awaiting_deploy_approval")
        d = w.send("deploy_result", {"ticket_id": "T1", "success": True, "bundle_hash": w.latest_hash()})
        assert d.outcome == "history_only"

    def test_rejected_deploy_clears_ticket_and_keeps_history(self):
        w = build("awaiting_deploy_approval")
        d = w.ok("deploy_rejected", {"ticket_id": "T1"})
        assert d.item["deploy"] is None and d.item["superseded"][-1]["kind"] == "deploy"


class TestWaiting:
    def test_silence_is_not_approval(self):
        w = build("awaiting_owner")
        for seq in (1, 2, 3):
            d = w.ok("wait_timeout", {"timeout_seq": seq})
            assert d.item["state"] == "awaiting_owner"
            assert d.commands[0]["kind"] == "remind_architect" and d.commands[0]["target"] == "architect"
        assert w.item["reminders"] == 3

    def test_card_must_bind_current_version(self):
        w = build("running")
        d = w.send("card_raised", {"card_id": "c", "req_version": 7})
        assert d.reason == "stale_card_version"

    def test_unverified_answer_rejected(self):
        w = build("awaiting_owner")
        assert w.answer(verified=False).reason == "unverified_answer"

    def test_answer_for_wrong_card_is_history_only(self):
        w = build("awaiting_owner")
        d = w.answer(card_id="card-OLD")
        assert d.outcome == "history_only" and d.reason == "stale_answer"
        assert w.state == "awaiting_owner"

    def test_answer_after_already_answered_is_late_history(self):
        w = build("awaiting_owner")
        w.ok("answer_received", {"card_id": "card-1", "req_version": 1, "answer_ref": "a1", "verified": True})
        d = w.answer()
        assert d.outcome == "history_only" and d.reason == "no_open_card"

    def test_external_step_needs_verifier(self):
        w = build("running")
        d = w.send("external_step_registered", {"step": "colab", "verifier": ""})
        assert d.outcome == "rejected" and d.reason.startswith("invalid_event")

    def test_external_failure_escalates(self):
        w = build("awaiting_external")
        d = w.ok("external_verified", {"step": "colab", "result": "failed"})
        assert d.item["state"] == "needs_architect"

    def test_wrong_external_step_is_history(self):
        w = build("awaiting_external")
        assert w.send("external_verified", {"step": "other", "result": "ok"}).reason == "stale_step"

    def test_blocker_requires_all_three_fields(self):
        w = build("running")
        for missing in ("reason", "blocker_owner", "unblock_condition"):
            p = {"reason": "r", "blocker_owner": "o", "unblock_condition": "u"}
            p[missing] = ""
            assert w.send("blocker_reported", p).outcome == "rejected"
        assert w.state == "running"

    def test_blocker_resumes_where_it_came_from(self):
        w = build("awaiting_ack")
        w.ok("blocker_reported", {"reason": "r", "blocker_owner": "o", "unblock_condition": "u"})
        assert w.ok("blocker_cleared", {"basis": "ok"}).item["state"] == "awaiting_ack"


class TestArchitect:
    def test_dispose_resume_returns_to_origin(self):
        w = build("running")
        w.ok("escalated", {"reason": "r"})
        d = w.ok("architect_disposed", {"next": "resume"})
        assert d.item["state"] == "running" and d.item["escalation"] is None

    def test_dispose_resume_with_owner_closed_goes_to_handoff_not_to_the_dead_session(self):
        w = build("running")
        w.ok("escalated", {"reason": "r"})
        w.ok("owner_closed", {"session": "S1"})
        d = w.ok("architect_disposed", {"next": "resume"})
        assert d.item["state"] == "needs_handoff" and d.item["resume_stack"] == ["running"]

    def test_dispose_to_clarification(self):
        w = build("needs_architect")
        assert w.ok("architect_disposed", {"next": "needs_clarification"}).item["state"] == "needs_clarification"

    def test_only_architect_may_dispose(self):
        w = build("needs_architect")
        d = w.send("architect_disposed", {"next": "resume"}, source={"kind": "session", "id": "S1"})
        assert d.outcome == "rejected"


class TestPauseCancel:
    def test_pause_needs_decision_source(self):
        w = build("running")
        assert w.send("pause_requested", {"decision_source": ""}).outcome == "rejected"

    def test_session_cannot_cancel(self):
        w = build("running")
        d = w.send("cancel_requested", {"decision_source": "me", "reason": "r"}, source={"kind": "session", "id": "S1"})
        assert d.outcome == "rejected" and w.state == "running"

    def test_cancel_marks_in_flight_commands_and_asks_store_to_void_unsent(self):
        w = build("awaiting_ack")
        cid = w.cmd("dispatch")["command_id"]
        d = w.ok("cancel_requested", {"decision_source": "owner", "reason": "不做了"})
        assert d.void_command_ids == [cid]
        assert d.item["commands"][cid]["status"] == "cancel_requested"       # 不抹掉,等核對
        assert d.item["runs"][-1]["result"] == "cancelled"
        assert d.item["state"] == "cancelled"

    def test_cancel_supersedes_open_card(self):
        w = build("awaiting_owner")
        d = w.ok("cancel_requested", {"decision_source": "owner", "reason": "r"})
        assert d.item["waiting"] is None and d.item["superseded"][-1] == {
            "kind": "card", "req_version": 1, "event_id": w.log[-1][0]["event_id"], "card_id": "card-1"}

    def test_done_cannot_be_cancelled_or_paused_or_revised(self):
        w = build("done")
        for t, p in (("cancel_requested", {"decision_source": "h", "reason": "r"}), ("pause_requested", {"decision_source": "h"}),
                     ("revision_requested", {"text_ref": "t"})):
            assert w.send(t, p).outcome == "rejected", t

    def test_delivery_unknown_cannot_be_paused(self):
        w = build("delivery_unknown")
        assert w.send("pause_requested", {"decision_source": "h"}).outcome == "rejected"

    def test_resume_from_pause_returns_to_previous_state(self):
        for s in ("running", "awaiting_owner", "to_verify", "blocked", "awaiting_deploy_approval"):
            w = build(s)
            w.ok("pause_requested", {"decision_source": "h"})
            assert w.ok("resume_requested", {"decision_source": "h"}).item["state"] == s

    def test_resume_after_cancel_restarts_from_dispatch(self):
        w = build("cancelled")
        d = w.ok("resume_requested", {"decision_source": "owner:card-77"})
        assert d.item["state"] == "to_dispatch" and d.item["decision_source"] is None


class TestRoutingNeverChangesOwner:
    @pytest.mark.parametrize("state", ["running", "awaiting_owner", "needs_revision", "to_verify", "blocked", "awaiting_ack"])
    def test_routing_update_does_not_touch_owner(self, state):
        w = build(state)
        owner = copy.deepcopy(w.item["owner"])
        d = w.ok("routing_updated", {"preferred_session": "S-better"})
        assert d.item["owner"] == owner and d.item["state"] == state and d.item["routing_hint"] == "S-better"
        assert d.commands == []


class TestVersionConflict:
    def test_expected_version_mismatch_is_conflict_and_changes_nothing(self):
        w = build("running")
        d = w.send("blocker_reported", {"reason": "r", "blocker_owner": "o", "unblock_condition": "u"}, expected_version=w.item["version"] - 1)
        assert d.outcome == "conflict" and d.item is None
        assert w.state == "running"

    def test_expected_version_match_applies(self):
        w = build("running")
        d = w.send("blocker_reported", {"reason": "r", "blocker_owner": "o", "unblock_condition": "u"}, expected_version=w.item["version"])
        assert d.applied

    def test_version_increments_by_one_per_applied_event(self):
        w = World()
        w.start()
        versions = [w.item["version"]]
        w.ok("intake_validated", {"text_ref": "t"})
        versions.append(w.item["version"])
        w.send("intake_validated", {"text_ref": "t"})           # 非法,不增
        versions.append(w.item["version"])
        assert versions == [1, 2, 2]


def test_decide_is_deterministic_and_pure():
    w = build("awaiting_owner")
    ev = canon(w, "answer_received")
    frozen_item = copy.deepcopy(w.item)
    frozen_ev = copy.deepcopy(ev)
    d1, d2 = decide(w.item, ev), decide(w.item, ev)
    assert d1.item == d2.item and d1.commands == d2.commands
    assert w.item == frozen_item and ev == frozen_ev
