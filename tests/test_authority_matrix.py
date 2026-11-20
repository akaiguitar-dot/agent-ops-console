"""身分政策:**手寫的獨立角色矩陣**(照設計文件第三、四節「入口與 AI 只能提交事件;核心驗身分」)。

審查指出舊測試是從實作的 AUTHORITY 推導預期,等於自己對自己。這裡矩陣是字面值,
同時逐格(35 種事件 × 6 種來源 = 210 格)驗證 check_event 的實際行為。

來源可信度:事件上的 source 是**自己填的**,不可信。可信來源由入口層簽發,交給 OpsStore.apply(trusted_source=…);
公開 API 預設強制可信來源,沒有簽發的事件一律拒絕 —— 見 test_trusted_source。
"""
import pytest

from ops_core.core.schema import check_event
from ops_core.core.states import AUTHORITY, EVENT_TYPES, SOURCE_KINDS
from helpers import make_event

E, A, S, R, SY, V = "entry", "architect", "session", "runtime", "system", "verifier"

# 誰可以提交什麼(字面值)
MATRIX = {
    "request_received": {E, A, SY},
    "intake_validated": {E, A, SY},
    "clarification_provided": {E, A},
    "revision_requested": {E, A},
    "answer_received": {E},
    "pause_requested": {E, A},
    "resume_requested": {E, A},
    "cancel_requested": {E, A},
    "architect_disposed": {A},
    "blocker_cleared": {E, A, SY},
    "interpreted": {S, A, SY},
    "clarification_needed": {S, A, SY},
    "dispatched": {A, SY},
    "handoff_requested": {S, A, SY, R},
    "handoff_packaged": {A, SY},
    "handoff_acked": {S},
    "work_delivered": {S},
    "card_raised": {S, A},
    "blocker_reported": {S, A},
    "escalated": {S, A},
    "external_step_registered": {S},
    "deploy_ticket_linked": {S, A, SY},
    "verification_recorded": {V, SY},
    "verification_concluded": {V, SY},
    "external_verified": {V, SY, R},
    "deploy_approved": {E, SY},
    "deploy_rejected": {E, SY},
    "deploy_result": {SY, R},
    "receipt": {R, SY},
    "delivery_unknown": {R, SY},
    "delivery_resolved": {R, SY},
    "command_voided": {R, SY},
    "command_sending": {R, SY},
    "owner_closed": {R, SY},
    "wait_timeout": {R, SY},
    "routing_updated": {SY, A, R},
}

EVID = {"source": "s", "observed_at": "2026-10-24T10:00:00", "measurement_version": "v", "estimate": False, "reason": None}
VALID_PAYLOADS = {
    "request_received": {"goal": "g", "project": "p", "text_ref": "t"}, "intake_validated": {"text_ref": "t"},
    "interpreted": {"plan": "p", "acceptance": [{"id": "c1", "required": True}]}, "clarification_needed": {"questions": ["q"]},
    "clarification_provided": {"text_ref": "t"},
    "dispatched": {"owner_session": "S", "run_id": "r", "config_hash": "c", "input_hash": "i"},
    "receipt": {"command_id": "c", "outcome": "accepted"}, "delivery_unknown": {"command_id": "c"},
    "delivery_resolved": {"command_id": "c", "outcome": "delivered"},
    "work_delivered": {"run_id": "r", "req_version": 1, "artifacts": [{"path": "p", "type": "f", "hash": "h"}]},
    "card_raised": {"card_id": "c", "req_version": 1},
    "answer_received": {"card_id": "c", "req_version": 1, "answer_ref": "a", "verified": True},
    "wait_timeout": {"timeout_seq": 1}, "revision_requested": {"text_ref": "t"},
    "verification_recorded": {"condition_id": "c1", "status": "passed", "bundle_hash": "h", "req_version": 1, "evidence": EVID},
    "verification_concluded": {"verdict": "pass"}, "external_step_registered": {"step": "s", "verifier": "v"},
    "external_verified": {"step": "s", "result": "ok"}, "deploy_ticket_linked": {"ticket_id": "t", "bundle_hash": "h"},
    "deploy_approved": {"ticket_id": "t", "approval_source": "faceid"}, "deploy_rejected": {"ticket_id": "t"},
    "deploy_result": {"ticket_id": "t", "success": True, "bundle_hash": "h"},
    "blocker_reported": {"reason": "r", "blocker_owner": "o", "unblock_condition": "u"}, "blocker_cleared": {"basis": "b"},
    "escalated": {"reason": "r"}, "architect_disposed": {"next": "resume"},
    "handoff_requested": {"handoff_id": "h", "reason": "r"}, "handoff_packaged": {"handoff_id": "h", "package_hash": "p", "req_version": 1},
    "handoff_acked": {"handoff_id": "h", "new_session": "S", "run_id": "r", "package_hash": "p", "req_version": 1},
    "owner_closed": {"session": "S"}, "pause_requested": {"decision_source": "d"}, "resume_requested": {"decision_source": "d"},
    "cancel_requested": {"decision_source": "d", "reason": "r"}, "routing_updated": {"preferred_session": "S"},
    "command_voided": {"command_id": "c"},
    "command_sending": {"command_id": "c"},
}


def test_matrix_covers_exactly_the_event_types():
    assert set(MATRIX) == set(EVENT_TYPES) == set(VALID_PAYLOADS)


def test_implementation_matches_the_hand_written_matrix():
    assert {k: set(v) for k, v in AUTHORITY.items()} == MATRIX


@pytest.mark.parametrize("etype", sorted(MATRIX))
@pytest.mark.parametrize("kind", SOURCE_KINDS)
def test_every_cell_of_the_matrix(etype, kind):
    ev = make_event("W1", 1, etype, VALID_PAYLOADS[etype], source={"kind": kind, "id": "x"})
    errs = check_event(ev)
    if kind in MATRIX[etype]:
        assert errs == [], (etype, kind, errs)
    else:
        assert any("不能提交" in e for e in errs), (etype, kind, errs)


def test_ai_session_can_only_submit_work_product_style_events():
    allowed = sorted(t for t, ks in MATRIX.items() if S in ks)
    assert allowed == ["blocker_reported", "card_raised", "clarification_needed", "deploy_ticket_linked", "escalated",
                       "external_step_registered", "handoff_acked", "handoff_requested", "interpreted", "work_delivered"]
    for forbidden in ("answer_received", "deploy_approved", "verification_concluded", "cancel_requested", "revision_requested", "owner_closed"):
        assert S not in MATRIX[forbidden]
