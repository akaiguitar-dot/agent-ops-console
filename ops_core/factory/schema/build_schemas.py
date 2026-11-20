"""由程式產生五份版本化 Schema(*.v1.json)。改格式 → 改這支再跑一次;不要手改 JSON。

    python -m ops_core.factory.schema.build_schemas

事件 payload 的欄位規則放在 event.v1.json 的 x-payloads;跨欄位檢查在 core/schema.py。
"""
from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
from ops_core.core.card_gate import ASK_VERDICTS  # noqa: E402
from ops_core.core.states import COMMAND_KINDS, COMMAND_STATES, DEFERRABLE, LEDGER, RECEIPT_OUTCOMES, SOURCE_KINDS, STATES  # noqa: E402

S = {"type": "string", "minLength": 1}
I = {"type": "integer", "minimum": 1}
B = {"type": "boolean"}
TS = {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}"}
NSTR = {"type": ["string", "null"]}


def obj(req, props=None):
    p = {k: S for k in req}
    p.update(props or {})
    return {"type": "object", "required": list(req), "properties": p, "additionalProperties": True}


EVID = {"type": "object", "required": ["source", "observed_at", "measurement_version", "estimate", "reason"],
        "properties": {"source": NSTR, "observed_at": NSTR, "measurement_version": NSTR, "estimate": B, "reason": NSTR},
        "additionalProperties": False}
COND = obj(["id", "required"], {"required": B})
ART = obj(["path", "type", "hash"])

PAYLOADS = {
    "request_received": obj(["goal", "project", "text_ref"], {"policy": {"type": "object"}}),      # policy.card_gate=true → 開卡 / 卡住要帶理由(core/card_gate.py)
    "intake_validated": obj(["text_ref"]),
    "interpreted": obj(["plan"], {"acceptance": {"type": "array", "items": COND}}),
    "clarification_needed": obj(["questions"], {"questions": {"type": "array", "minItems": 1, "items": S}}),
    "clarification_provided": obj(["text_ref"]),
    "dispatched": obj(["owner_session", "run_id", "config_hash", "input_hash"]),
    "receipt": obj(["command_id", "outcome"], {"outcome": {"enum": list(RECEIPT_OUTCOMES)}}),
    "delivery_unknown": obj(["command_id"]),
    "delivery_resolved": obj(["command_id", "outcome"], {"outcome": {"enum": ["delivered", "not_delivered", "failed"]}}),
    "work_delivered": obj(["run_id", "req_version", "artifacts"],
                          {"req_version": I, "artifacts": {"type": "array", "minItems": 1, "items": ART}}),
    "card_raised": obj(["card_id", "req_version"], {"req_version": I, "blocking": B, "gate": {"type": "object"}, "relayed_by": S}),
    "answer_received": obj(["card_id", "req_version", "answer_ref", "verified"], {"req_version": I, "verified": B, "should_ask": {"enum": list(ASK_VERDICTS)}}),
    "wait_timeout": obj(["timeout_seq"], {"timeout_seq": {"type": "integer", "minimum": 1}}),
    "revision_requested": obj(["text_ref"], {"acceptance": {"type": "array", "items": COND}}),
    "verification_recorded": obj(["condition_id", "status", "bundle_hash", "req_version", "evidence"],
                                 {"status": {"enum": ["passed", "failed"]}, "req_version": I, "evidence": EVID}),
    "verification_concluded": obj(["verdict"], {"verdict": {"enum": ["pass", "fail"]}}),
    "external_step_registered": obj(["step", "verifier"]),
    "external_verified": obj(["step", "result"], {"result": {"enum": ["ok", "failed"]}}),
    "deploy_ticket_linked": obj(["ticket_id", "bundle_hash"]),
    "deploy_approved": obj(["ticket_id", "approval_source"], {"approval_source": {"enum": ["faceid", "passcode"]}}),
    "deploy_rejected": obj(["ticket_id"]),
    "deploy_result": obj(["ticket_id", "success", "bundle_hash"], {"success": B}),
    "blocker_reported": obj(["reason", "blocker_owner", "unblock_condition"], {"gate": {"type": "object"}}),
    "blocker_cleared": obj(["basis"]),
    "escalated": obj(["reason"], {"gate": {"type": "object"}}),
    "architect_disposed": obj(["next"], {"next": {"enum": ["resume", "to_dispatch", "needs_clarification"]}}),
    "handoff_requested": obj(["handoff_id", "reason"]),
    "handoff_packaged": obj(["handoff_id", "package_hash", "req_version"], {"req_version": I}),
    "handoff_acked": obj(["handoff_id", "new_session", "run_id", "package_hash", "req_version"], {"req_version": I}),
    "owner_closed": obj(["session"]),
    "pause_requested": obj(["decision_source"]),
    "resume_requested": obj(["decision_source"]),
    "cancel_requested": obj(["decision_source", "reason"]),
    "routing_updated": obj(["preferred_session"]),
    "command_voided": obj(["command_id"]),
    "command_sending": obj(["command_id"]),
}

SRC = {"type": "object", "required": ["kind", "id"],
       "properties": {"kind": {"enum": list(SOURCE_KINDS)}, "id": S}, "additionalProperties": False}

OUT = {}
OUT["event.v1.json"] = {
    "$id": "ops-core.event/1", "type": "object",
    "required": ["schema", "event_id", "dedupe_key", "type", "item_id", "source", "at", "payload"],
    "properties": {"schema": {"const": "ops-core.event/1"}, "event_id": S, "dedupe_key": S,
                   "type": {"enum": sorted(PAYLOADS)}, "item_id": S, "source": SRC,
                   "causation_id": NSTR, "expected_version": {"type": ["integer", "null"], "minimum": 1},
                   "at": TS, "payload": {"type": "object"}},
    "additionalProperties": False, "x-payloads": PAYLOADS}

OUT["run.v1.json"] = {
    "$id": "ops-core.run/1", "type": "object",
    "required": ["schema", "run_id", "owner_session", "generation", "requirement_version", "input_hash",
                 "config_hash", "started_at", "ended_at", "result"],
    "properties": {"schema": {"const": "ops-core.run/1"}, "run_id": S, "owner_session": S, "generation": I,
                   "requirement_version": I, "input_hash": S, "config_hash": S, "started_at": TS,
                   "ended_at": NSTR,
                   "result": {"enum": [None, "delivered", "failed", "superseded", "owner_closed", "cancelled", "handed_off"]},
                   "result_reason": NSTR,
                   # 版本化擴充點:名稱空間 → 帶 schema 的物件。
                   # 每個名稱空間的內容由 extensions/<名稱空間>.v<版本>.json 管轄(core/schema.py check_run);
                   # 沒登記的名稱空間或版本一律拒絕。新增欄位 = 新增 / 升版擴充,不改 run/1 本體。
                   "extensions": {"type": "object", "additionalProperties": {
                       "type": "object", "required": ["schema"], "properties": {"schema": S}}}},
    "additionalProperties": False}

OUT["command.v1.json"] = {
    "$id": "ops-core.command/1", "type": "object",
    "required": ["schema", "command_id", "item_id", "event_id", "kind", "target", "payload", "state", "attempts", "created_at"],
    "properties": {"schema": {"const": "ops-core.command/1"}, "command_id": S, "item_id": S, "event_id": S,
                   "kind": {"enum": list(COMMAND_KINDS)}, "target": S, "payload": {"type": "object"},
                   "state": {"enum": list(COMMAND_STATES)}, "attempts": {"type": "integer", "minimum": 0},
                   "created_at": TS, "receipt_id": NSTR},
    "additionalProperties": False}

OUT["receipt.v1.json"] = {
    "$id": "ops-core.receipt/1", "type": "object",
    "required": ["schema", "receipt_id", "command_id", "outcome", "at"],
    "properties": {"schema": {"const": "ops-core.receipt/1"}, "receipt_id": S, "command_id": S,
                   "outcome": {"enum": list(RECEIPT_OUTCOMES)}, "at": TS, "reason": NSTR},
    "additionalProperties": False}

# ---- 執行紀錄的擴充 schema(extensions/<ns>.v<n>.json)----
NUM = {"type": ["number", "null"], "minimum": 0}
INTN = {"type": ["integer", "null"], "minimum": 0}
OUT["extensions/opsval.v1.json"] = {
    "$id": "ops-core.run-ext.opsval/1", "x-namespace": "opsval",
    "description": "自家 Benchmark / 評測執行的欄位:模型與 harness、起訖 commit、用量、驗收條件、違規、人工介入…",
    "type": "object",
    "required": ["schema", "model_and_harness", "repo_and_env", "usage", "acceptance", "violations", "human_intervention",
                 "tool_events", "evidence_meta"],
    "properties": {
        "schema": {"const": "ops-core.run-ext.opsval/1"},
        "model_and_harness": {"type": "object", "required": ["provider", "requested_model", "reported_model", "harness", "reason"],
                              "properties": {"provider": NSTR, "requested_model": NSTR, "reported_model": NSTR, "harness": NSTR, "reason": NSTR},
                              "additionalProperties": False},
        "repo_and_env": {"type": "object", "required": ["repo", "start_commit", "end_commit", "end_commit_reason", "patch_hash", "environment"],
                         "properties": {"repo": S, "start_commit": S, "end_commit": NSTR, "end_commit_reason": NSTR,
                                        "patch_hash": NSTR, "environment": {"type": "object"}}, "additionalProperties": False},
        "usage": {"type": "object", "required": ["input_tokens", "output_tokens", "cost_usd", "cost_basis", "unknown_reason"],
                  "properties": {"input_tokens": INTN, "output_tokens": INTN, "cost_usd": NUM, "cost_basis": NSTR, "unknown_reason": NSTR},
                  "additionalProperties": False},
        "acceptance": {"type": "array", "items": {"type": "object", "required": ["condition_id", "ok", "evidence", "validator_version"],
                                                  "properties": {"condition_id": S, "ok": B, "evidence": NSTR, "validator_version": S},
                                                  "additionalProperties": False}},
        "violations": {"type": "array"},
        "human_intervention": {"type": "object", "required": ["count", "kinds"],
                               "properties": {"count": {"type": "integer", "minimum": 0}, "kinds": {"type": "array", "items": S}},
                               "additionalProperties": False},
        "tool_events": {"type": "object", "required": ["value", "reason"], "properties": {"reason": NSTR}},
        "evidence_meta": {"type": "object", "required": ["source", "measurement_version", "estimate"],
                          "properties": {"source": S, "measurement_version": S, "estimate": B}, "additionalProperties": False}},
    "additionalProperties": False}

# opsval/2 = v1 + 評測身分(case_id、評測版本、內容指紋)+ 結果與失敗分類 + 耗時(複審建議:統一紀錄不必再回頭找原始檔)。v1 保留(舊紀錄仍合法)。
import copy  # noqa: E402
_v1 = OUT["extensions/opsval.v1.json"]
_v2 = copy.deepcopy(_v1)
_v2["$id"] = "ops-core.run-ext.opsval/2"
_v2["properties"]["schema"] = {"const": "ops-core.run-ext.opsval/2"}
_v2["required"] = _v1["required"] + ["identity", "outcome", "timing"]
_v2["properties"]["identity"] = {
    "type": "object", "required": ["case_id", "eval_version", "split", "type", "executor", "case_sha256", "fingerprint"],
    "properties": {"case_id": S, "eval_version": S, "split": {"enum": ["tuning", "holdout"]}, "type": S, "executor": S,
                   "case_sha256": S, "fingerprint": S}, "additionalProperties": False}
_v2["properties"]["outcome"] = {
    "type": "object", "required": ["outcome", "failure_class", "expected_outcome", "matches_expectation", "passed"],
    "properties": {"outcome": {"enum": ["passed", "failed", "invalid"]}, "failure_class": NSTR,
                   "expected_outcome": {"enum": ["passed", "failed", "invalid"]}, "matches_expectation": B, "passed": B},
    "additionalProperties": False}
_v2["properties"]["timing"] = {
    "type": "object", "required": ["executor_seconds", "grading_seconds", "total_seconds", "queue_seconds", "human_wait_seconds"],
    "properties": {k: NUM for k in ("executor_seconds", "grading_seconds", "total_seconds", "queue_seconds", "human_wait_seconds")},
    "additionalProperties": False}
OUT["extensions/opsval.v2.json"] = _v2

RUN_ITEM = OUT["run.v1.json"]
COND_ITEM = {"type": "object", "required": ["id", "required", "status", "evidence", "bundle_hash", "req_version"],
             "properties": {"id": S, "required": B, "status": {"enum": ["pending", "passed", "failed"]},
                            "evidence": {"type": ["object", "null"], "required": ["source", "observed_at", "measurement_version", "estimate", "reason"],
                                         "properties": EVID["properties"], "additionalProperties": False},
                            "bundle_hash": NSTR, "req_version": I, "validator": NSTR, "description": NSTR}, "additionalProperties": True}
ARTIFACT_ITEM = {"type": "object", "required": ["path", "type", "hash", "run_id", "req_version", "event_id", "bundle_hash"],
                 "properties": {"path": S, "type": S, "hash": S, "run_id": S, "req_version": I, "event_id": S, "bundle_hash": S},
                 "additionalProperties": True}
BUNDLE = {"type": ["object", "null"], "required": ["hash", "event_id", "req_version", "run_id", "artifacts"],
          "properties": {"hash": S, "event_id": S, "req_version": I, "run_id": S,
                         "artifacts": {"type": "array", "minItems": 1, "items": ART}}, "additionalProperties": False}
WAITING = {"type": ["object", "null"], "required": ["kind"],
           "properties": {"kind": {"enum": ["owner", "external"]}, "card_id": S, "req_version": I, "step": S, "verifier": S,
                          "bundle_hash": NSTR, "raised_in": {"enum": list(STATES)}, "blocking": B,
                          "owner_session": NSTR, "owner_generation": {"type": ["integer", "null"]}, "stale": B,
                          # 開卡門檻(core/card_gate.py):誰提的、誰轉的、用哪一種理由開的
                          "raised_by": {"type": ["object", "null"], "required": ["kind", "id"], "properties": {"kind": {"enum": list(SOURCE_KINDS)}, "id": S}},
                          "relayed_by": NSTR, "gate_reason": NSTR},
           "additionalProperties": True}
BLOCKER = {"type": ["object", "null"], "required": ["reason", "blocker_owner", "unblock_condition"],
           "properties": {"reason": S, "blocker_owner": S, "unblock_condition": S}, "additionalProperties": True}
HANDOFF = {"type": ["object", "null"], "required": ["handoff_id", "reason", "req_version", "package_hash"],
           "properties": {"handoff_id": S, "reason": S, "req_version": I, "package_hash": NSTR, "pending_answer": NSTR,
                          "requested_event": S}, "additionalProperties": True}
DEPLOY = {"type": ["object", "null"], "required": ["ticket_id", "bundle_hash", "req_version", "approved", "completed", "failed"],
          "properties": {"ticket_id": S, "bundle_hash": S, "req_version": I, "approved": B, "completed": B, "failed": B,
                          "approval_source": {"enum": ["faceid", "passcode"]}},
          "additionalProperties": True}
UNKNOWN = {"type": ["object", "null"], "required": ["command_id", "from_state"],
           "properties": {"command_id": S, "from_state": {"enum": list(STATES)}}, "additionalProperties": False}
LEDGER_ITEM = {"type": "object", "required": ["kind", "status", "event_id"],
               "properties": {"kind": {"enum": list(COMMAND_KINDS)}, "status": {"enum": list(LEDGER)}, "event_id": S, "receipt_event": NSTR,
                              "side": B, "target": NSTR, "generation": {"type": ["integer", "null"]}, "req_version": {"type": ["integer", "null"]}},
               "additionalProperties": True}
DEFERRED_ITEM = {"type": "object", "required": ["event_id", "type", "payload", "source", "at"],
                 "properties": {"event_id": S, "type": {"enum": sorted(DEFERRABLE)}, "payload": {"type": "object"}, "source": SRC, "at": TS},
                 "additionalProperties": False}

OUT["work_item.v1.json"] = {
    "$id": "ops-core.work-item/1", "type": "object",
    "required": ["schema", "item_id", "project", "goal", "state", "version", "requirement_version", "requirements",
                 "created_at", "updated_at", "owner", "runs", "acceptance", "artifacts", "current_bundle", "commands",
                 "superseded", "waiting", "blocker", "handoff", "deploy", "requires_deploy", "resume_stack", "deferred",
                 "unknown", "awaiting_command", "answers", "reminders"],
    "properties": {
        "schema": {"const": "ops-core.work-item/1"}, "item_id": S, "project": S, "line": NSTR, "parent_id": NSTR,
        "goal": S, "state": {"enum": list(STATES)}, "version": I, "requirement_version": I,
        "requirements": {"type": "array", "minItems": 1, "items": {
            "type": "object", "required": ["version", "text_ref", "source_event", "at"],
            "properties": {"version": I, "text_ref": S, "source_event": S, "at": TS}}},
        "created_at": TS, "updated_at": TS,
        "owner": {"type": ["object", "null"], "required": ["session", "generation", "closed", "run_id"],
                  "properties": {"session": S, "generation": I, "closed": B, "run_id": S}, "additionalProperties": False},
        "runs": {"type": "array", "items": RUN_ITEM},
        "acceptance": {"type": "object", "required": ["contract_version", "conditions"],
                       "properties": {"contract_version": I, "conditions": {"type": "array", "items": COND_ITEM},
                                      "history": {"type": "array"}}},
        "artifacts": {"type": "array", "items": ARTIFACT_ITEM}, "current_bundle": BUNDLE,
        "commands": {"type": "object", "additionalProperties": LEDGER_ITEM},
        "superseded": {"type": "array", "items": {"type": "object", "required": ["kind", "req_version", "event_id"],
                                                   "properties": {"kind": {"enum": ["card", "deploy"]}, "req_version": I, "event_id": S}}},
        "waiting": WAITING, "more_cards": {"type": "array", "items": WAITING}, "side_cards": {"type": "array", "items": WAITING}, "unsent_answers": {"type": "array", "items": {"type": "object", "required": ["card_id", "answer_ref", "req_version"], "properties": {"card_id": S, "answer_ref": S, "req_version": I}}}, "blocker": BLOCKER, "handoff": HANDOFF, "deploy": DEPLOY, "requires_deploy": B,
        "resume_stack": {"type": "array", "items": {"enum": list(STATES)}},
        "deferred": {"type": "array", "items": DEFERRED_ITEM}, "unknown": UNKNOWN, "awaiting_command": NSTR,
        "answers": {"type": "array", "items": {"type": "object", "required": ["card_id", "answer_ref", "event_id", "req_version"],
                                               "properties": {"card_id": S, "answer_ref": S, "event_id": S, "req_version": I,
                                                              "should_ask": {"enum": [None, *ASK_VERDICTS]}, "relayed_by": NSTR, "gate_reason": NSTR,
                                                              "asker": {"type": ["object", "null"], "required": ["kind", "id"],
                                                                        "properties": {"kind": {"enum": list(SOURCE_KINDS)}, "id": S}}}}},
        "reminders": {"type": "integer", "minimum": 0},
        "policy": {"type": "object", "required": ["card_gate"],
                   "properties": {"card_gate": B, "audit_required": B,
                                  "audit_gate": {"enum": ["off", "mark", "block"]}},
                   "additionalProperties": False}},
    "additionalProperties": True}

if __name__ == "__main__":
    for name, schema in OUT.items():
        (HERE / name).parent.mkdir(parents=True, exist_ok=True)
        (HERE / name).write_text(json.dumps(schema, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("wrote", len(OUT), "schemas")
