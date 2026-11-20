"""包 1-①:版本化 Schema + 跨欄位檢查。"""
import copy
import json

import pytest

from ops_core.core import schema
from ops_core.core.schema import check_command, check_event, check_item, check_receipt, check_run, validate
from ops_core.core.states import AUTHORITY, EVENT_TYPES, STATES
from helpers import World, build, make_event, stamp
from test_authority_matrix import VALID_PAYLOADS


# ---------- Schema 檔本身 ----------
@pytest.mark.parametrize("name", ["event", "run", "command", "receipt", "work_item"])
def test_schema_files_are_versioned_and_loadable(name):
    s = schema.load_schema(name)
    assert s["$id"].startswith("ops-core.") and s["$id"].endswith("/1")
    assert s["type"] == "object" and s["required"]


def test_every_event_type_has_a_payload_schema_and_vice_versa():
    spec = schema.load_schema("event")["x-payloads"]
    assert set(spec) == set(EVENT_TYPES)
    assert set(schema.load_schema("event")["properties"]["type"]["enum"]) == set(EVENT_TYPES)


def test_generated_schema_files_match_generator(tmp_path):
    """JSON 是由 build_schemas.py 產生的;有人手改 JSON 這裡會抓到。"""
    import importlib.util
    from pathlib import Path
    p = Path(schema.SCHEMA_DIR) / "build_schemas.py"
    spec = importlib.util.spec_from_file_location("build_schemas", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    for name, expected in m.OUT.items():
        assert json.loads((Path(schema.SCHEMA_DIR) / name).read_text(encoding="utf-8")) == expected, name


def test_state_enum_is_single_sourced():
    assert schema.load_schema("work_item")["properties"]["state"]["enum"] == list(STATES)


# ---------- 迷你驗證器 ----------
@pytest.mark.parametrize("obj,sch,fragment", [
    ("x", {"type": "integer"}, "型別"),
    (True, {"type": "integer"}, "型別"),          # bool 不是 integer
    (0, {"type": "integer", "minimum": 1}, "不可小於"),
    ("", {"type": "string", "minLength": 1}, "空字串"),
    ("a", {"enum": ["b"]}, "不在允許值"),
    ("a", {"const": "b"}, "必須是"),
    ("abc", {"type": "string", "pattern": "^x"}, "格式"),
    ({}, {"type": "object", "required": ["k"]}, "缺必填"),
    ({"k": 1, "z": 2}, {"type": "object", "properties": {"k": {}}, "additionalProperties": False}, "不允許"),
    ([], {"type": "array", "minItems": 1}, "至少"),
    ([1, "x"], {"type": "array", "items": {"type": "integer"}}, "[1]"),
])
def test_mini_validator_rejects(obj, sch, fragment):
    errs = validate(obj, sch)
    assert errs and any(fragment in e for e in errs), errs


def test_mini_validator_accepts_null_in_union_type():
    assert validate(None, {"type": ["string", "null"]}) == []


# ---------- 事件 ----------
def good_event():
    return make_event("W1", 1, "request_received", {"goal": "g", "project": "p", "text_ref": "t"})


def test_good_event_passes():
    assert check_event(good_event()) == []


@pytest.mark.parametrize("mutate,fragment", [
    (lambda e: e.pop("event_id"), "event_id"),
    (lambda e: e.pop("dedupe_key"), "dedupe_key"),
    (lambda e: e.update(type="nope"), "type"),
    (lambda e: e.update(schema="ops-core.event/2"), "schema"),
    (lambda e: e.update(at="昨天"), "at"),
    (lambda e: e["source"].update(kind="god"), "source.kind"),
    (lambda e: e.update(extra=1), "extra"),
    (lambda e: e.update(expected_version=0), "expected_version"),
    (lambda e: e["payload"].pop("goal"), "goal"),
    (lambda e: e.update(causation_id="E"), "自己"),     # event_id 在下面測試設成 E
])
def test_event_rejections(mutate, fragment):
    e = good_event()
    e["event_id"] = "E"
    mutate(e)
    errs = check_event(e)
    assert errs and any(fragment in x for x in errs), errs


def test_event_not_an_object():
    assert check_event("x") == ["事件必須是物件"]


def test_session_cannot_approve_answer_verify_or_cancel():
    """設計第四節:AI 班只能提交成果,不能自己核准 / 答卡 / 驗收 / 取消。"""
    for et in ("deploy_approved", "answer_received", "verification_concluded", "cancel_requested"):
        e = make_event('W1', 99, et, VALID_PAYLOADS[et])
        e["source"] = {"kind": "session", "id": "S1"}
        assert any("不能提交" in x for x in check_event(e)), et


def test_verification_evidence_null_requires_reason():
    base = {"condition_id": "c1", "status": "failed", "bundle_hash": "h", "req_version": 1,
            "evidence": {"source": None, "observed_at": None, "measurement_version": None, "estimate": False, "reason": None}}
    e = make_event("W1", 1, "verification_recorded", base)
    assert any("null + reason" in x for x in check_event(e))
    base["evidence"]["reason"] = "量測工具壞了"
    assert check_event(make_event("W1", 1, "verification_recorded", base)) == []


def test_passed_verification_needs_source_and_time():
    p = {"condition_id": "c1", "status": "passed", "bundle_hash": "h", "req_version": 1,
         "evidence": {"source": None, "observed_at": None, "measurement_version": None, "estimate": False, "reason": "拿不到"}}
    assert any("通過必須" in x for x in check_event(make_event("W1", 1, "verification_recorded", p)))


def test_interpreted_duplicate_condition_ids():
    p = {"plan": "p", "acceptance": [{"id": "a", "required": True}, {"id": "a", "required": False}]}
    assert any("重複" in x for x in check_event(make_event("W1", 1, "interpreted", p)))


def test_rejected_receipt_needs_detail():
    p = {"command_id": "c", "outcome": "rejected"}
    assert any("原因" in x for x in check_event(make_event("W1", 1, "receipt", p)))


# ---------- 命令 / 回執 / 執行 ----------
def good_command(**kw):
    c = {"schema": "ops-core.command/1", "command_id": "cmd:1", "item_id": "W1", "event_id": "e1", "kind": "dispatch",
         "target": "S1", "payload": {}, "state": "pending", "attempts": 0, "created_at": stamp(1), "receipt_id": None}
    c.update(kw)
    return c


def test_good_command_passes():
    assert check_command(good_command()) == []


@pytest.mark.parametrize("kw,fragment", [
    ({"kind": "rm_rf"}, "kind"), ({"state": "lost"}, "state"), ({"attempts": -1}, "attempts"),
    ({"target": ""}, "target"), ({"state": "sending", "attempts": 0}, "至少送過 1 次"),
    ({"state": "unknown", "attempts": 0}, "至少送過 1 次"),
    ({"state": "delivered", "attempts": 1}, "回執 id"),
    ({"state": "pending", "receipt_id": "r1"}, "不該有回執"),
])
def test_command_rejections(kw, fragment):
    errs = check_command(good_command(**kw))
    assert errs and any(fragment in x for x in errs), errs


def test_delivered_command_with_receipt_passes():
    assert check_command(good_command(state="delivered", attempts=1, receipt_id="r1")) == []


def good_receipt(**kw):
    r = {"schema": "ops-core.receipt/1", "receipt_id": "r1", "command_id": "c", "outcome": "accepted", "at": stamp(1)}
    r.update(kw)
    return r


def test_receipt_rules():
    assert check_receipt(good_receipt()) == []
    assert check_receipt(good_receipt(outcome="failed"))                    # 缺原因
    assert check_receipt(good_receipt(outcome="failed", reason="斷線")) == []
    assert check_receipt(good_receipt(outcome="maybe"))
    assert check_receipt(good_receipt(at="x"))


def good_run(**kw):
    r = {"schema": "ops-core.run/1", "run_id": "r", "owner_session": "S", "generation": 1, "requirement_version": 1,
         "input_hash": "i", "config_hash": "c", "started_at": stamp(1), "ended_at": None, "result": None}
    r.update(kw)
    return r


def test_run_rules():
    assert check_run(good_run()) == []
    assert check_run(good_run(ended_at=stamp(2), result="delivered")) == []
    assert any("要嘛都有" in x for x in check_run(good_run(ended_at=stamp(2))))
    assert any("要嘛都有" in x for x in check_run(good_run(result="failed")))
    assert check_run(good_run(result="exploded", ended_at=stamp(2)))
    assert check_run(good_run(generation=0))


# ---------- 工作檔:跨欄位 ----------
@pytest.mark.parametrize("state", STATES)
def test_every_reachable_state_item_is_valid(state):
    assert check_item(build(state).item) == []


def _mut(state, fn):
    it = copy.deepcopy(build(state).item)
    fn(it)
    return check_item(it)


@pytest.mark.parametrize("state,fn,fragment", [
    ("awaiting_owner", lambda i: i.update(waiting=None), "有效決定卡"),
    ("awaiting_owner", lambda i: i["waiting"].update(req_version=99), "需求版本"),
    ("awaiting_external", lambda i: i["waiting"].pop("verifier"), "驗證方式"),
    ("blocked", lambda i: i["blocker"].update(unblock_condition=""), "不可為空"),
    ("blocked", lambda i: i.update(blocker=None), "原因、承接者"),
    ("needs_handoff", lambda i: i.update(handoff=None), "交接 id"),
    ("delivery_unknown", lambda i: i.update(unknown=None), "送達不明"),
    ("paused", lambda i: i.update(decision_source=None), "決定來源"),
    ("cancelled", lambda i: i.update(decision_source=""), "決定來源"),
    ("awaiting_deploy_approval", lambda i: i.update(deploy=None), "部署票"),
    ("awaiting_deploy_result", lambda i: i["deploy"].update(approved=False), "已核准"),
    ("awaiting_ack", lambda i: i["commands"].clear(), "awaiting_command"),
    ("running", lambda i: i.update(owner=None), "必須有承辦"),
    ("running", lambda i: i["owner"].update(run_id="ghost"), "找不到"),
    ("running", lambda i: i["runs"].append({**i["runs"][0], "run_id": "r2"}), "同時只能有一個"),
    ("running", lambda i: i["requirements"][-1].update(version=7), "requirement_version"),
    ("running", lambda i: i["commands"].__setitem__("x", {"kind": "dispatch", "status": "weird"}), "status"),
    ("done", lambda i: i["acceptance"]["conditions"][0].update(status="pending"), "通過證據"),
    ("done", lambda i: i["acceptance"]["conditions"][0].update(evidence=None), "通過證據"),
    ("done", lambda i: i["acceptance"]["conditions"][0].update(bundle_hash="舊產物"), "目前成果版本"),
    ("done", lambda i: i["acceptance"]["conditions"].clear(), "必要驗收條件"),
    ("done", lambda i: i["artifacts"].clear(), "產物"),
    ("done", lambda i: i.update(deploy={"ticket_id": "T", "bundle_hash": i["current_bundle"]["hash"], "req_version": 1, "approved": True, "completed": False, "failed": False}), "部署票還沒完成"),
])
def test_item_cross_field_violations(state, fn, fragment):
    errs = _mut(state, fn)
    assert errs and any(fragment in e for e in errs), errs


def test_item_schema_level_errors():
    it = copy.deepcopy(build("running").item)
    it["state"] = "在推"
    assert check_item(it)
    it = copy.deepcopy(build("running").item)
    it["version"] = 0
    assert check_item(it)
    it = copy.deepcopy(build("running").item)
    del it["goal"]
    assert check_item(it)


def test_done_item_with_unrequired_failed_condition_is_still_valid():
    """c2 不是必要條件:沒過也不擋完成。"""
    w = build("done")
    assert [c["status"] for c in w.item["acceptance"]["conditions"]] == ["passed", "pending"]
    assert check_item(w.item) == []


# ============================================================ 巢狀契約(審查 ⑦:acceptance.conditions=None 以前仍算合法)
def _leaves(o, path=()):
    if isinstance(o, dict):
        for k, v in o.items():
            yield from _leaves(v, path + (k,))
    elif isinstance(o, list):
        for i, v in enumerate(o):
            yield from _leaves(v, path + (i,))
    else:
        yield path, o


def _set(o, path, value):
    for k in path[:-1]:
        o = o[k]
    o[path[-1]] = value


NESTED_RICH_STATES = ["done", "awaiting_owner", "blocked", "awaiting_deploy_result", "needs_handoff", "delivery_unknown",
                      "needs_revision", "paused", "awaiting_external"]

# schema 明確放行的自由欄位(內容由別的檢查把關,或本來就是歷史快照)
FREE_FORM = ("acceptance.history", "plan", "escalation", "clarification", "last_failure", "cancel_reason", "deferred_dropped",
             "decision_source", "routing_hint", "last_event_id", "approval_source")


def _is_free(path):
    dotted = ".".join(str(p) for p in path if not isinstance(p, int))
    return any(dotted == f or dotted.startswith(f + ".") for f in FREE_FORM)


@pytest.mark.parametrize("state", NESTED_RICH_STATES)
def test_every_constrained_leaf_rejects_a_wrong_type(state):
    """把工作檔裡每一個葉節點(受 Schema 管轄的)換成一個誰都不是的值,Schema 必須抓到。抓不到的只能是白名單內的自由欄位。"""
    base = build(state).item
    assert check_item(base) == []
    unguarded = []
    for path, _ in _leaves(base):
        if _is_free(path) or path[0] in ("last_event_id",):
            continue
        it = copy.deepcopy(base)
        _set(it, path, object())
        if not validate(it, schema.load_schema("work_item")):
            unguarded.append(".".join(str(p) for p in path))
    assert unguarded == [], unguarded


@pytest.mark.parametrize("state,fn", [
    ("done", lambda i: i["acceptance"].update(conditions=None)),                       # 審查原話:改成 None 仍合法
    ("done", lambda i: i["acceptance"].update(conditions="x")),
    ("done", lambda i: i.update(acceptance=None)),
    ("done", lambda i: i["acceptance"]["conditions"][0].pop("status")),
    ("done", lambda i: i["acceptance"]["conditions"][0].update(status="weird")),
    ("done", lambda i: i["acceptance"]["conditions"][0].update(evidence="trust me")),
    ("done", lambda i: i["acceptance"]["conditions"][0]["evidence"].pop("reason")),
    ("done", lambda i: i["runs"].append(None)),
    ("done", lambda i: i["runs"][0].pop("run_id")),
    ("done", lambda i: i["runs"][0].update(result="exploded")),
    ("done", lambda i: i.update(artifacts=None)),
    ("done", lambda i: i["artifacts"][0].pop("hash")),
    ("done", lambda i: i["artifacts"][0].update(bundle_hash="")),
    ("done", lambda i: i["current_bundle"].update(artifacts=[])),
    ("done", lambda i: i["current_bundle"].pop("hash")),
    ("done", lambda i: i["commands"].update(x="oops")),
    ("done", lambda i: i["commands"][next(iter(i["commands"]))].update(status="weird")),
    ("done", lambda i: i["commands"][next(iter(i["commands"]))].update(kind="rm_rf")),
    ("done", lambda i: i["requirements"][0].pop("text_ref")),
    ("done", lambda i: i.update(superseded=[{"kind": "x"}])),
    ("done", lambda i: i.update(resume_stack=["nope"])),
    ("done", lambda i: i.update(resume_stack=None)),
    ("done", lambda i: i.update(deferred=[{}])),
    ("done", lambda i: i.update(answers=[1])),
    ("done", lambda i: i.update(reminders=-1)),
    ("done", lambda i: i.update(requires_deploy="yes")),
    ("awaiting_owner", lambda i: i["waiting"].update(kind="x")),
    ("awaiting_owner", lambda i: i["waiting"].update(req_version="1")),
    ("blocked", lambda i: i["blocker"].pop("blocker_owner")),
    ("awaiting_deploy_result", lambda i: i["deploy"].pop("approved")),
    ("awaiting_deploy_result", lambda i: i["deploy"].update(completed="no")),
    ("needs_handoff", lambda i: i["handoff"].pop("handoff_id")),
    ("delivery_unknown", lambda i: i["unknown"].update(from_state="nowhere")),
    ("delivery_unknown", lambda i: i["unknown"].pop("command_id")),
])
def test_nested_contract_breaks_are_caught(state, fn):
    it = copy.deepcopy(build(state).item)
    assert check_item(it) == []
    fn(it)
    assert check_item(it), "巢狀破壞沒被抓到"


def test_validator_supports_schema_valued_additional_properties():
    sch = {"type": "object", "additionalProperties": {"type": "integer"}}
    assert validate({"a": 1}, sch) == [] and validate({"a": "x"}, sch)


# ============================================================ 數值下限涵蓋浮點,拒 NaN / Infinity(複審 ③)
@pytest.mark.parametrize("value,ok", [
    (0, True), (0.0, True), (1, True), (0.25, True), (1e-9, True), (12.5, True),
    (-1, False), (-0.5, False), (-1e-9, False),
    (float("nan"), False), (float("inf"), False), (float("-inf"), False),
])
def test_number_with_minimum_zero(value, ok):
    sch = {"type": ["number", "null"], "minimum": 0}
    assert (validate(value, sch) == []) is ok


@pytest.mark.parametrize("value,ok", [(0, True), (3, True), (-1, False), (1.5, False), (float("nan"), False), (True, False)])
def test_integer_minimum(value, ok):
    assert (validate(value, {"type": "integer", "minimum": 0}) == []) is ok


def test_minimum_without_a_type_still_applies_to_floats_and_maximum_works():
    assert validate(-0.5, {"minimum": 0}) and validate(float("nan"), {"minimum": 0}) and validate(0.5, {"minimum": 0}) == []
    assert validate(2.5, {"type": "number", "maximum": 1}) and validate(0.5, {"type": "number", "maximum": 1}) == []
    assert validate(None, {"type": ["number", "null"], "minimum": 0}) == []


def test_booleans_are_not_numbers():
    assert validate(True, {"type": "number"}) and validate(False, {"type": "integer", "minimum": 0})


@pytest.mark.parametrize("bad", [-1, -0.5, float("nan"), float("inf"), float("-inf")])
def test_formal_cost_field_rejects_negative_and_non_finite(bad):
    """G 的有效 run 把 cost_usd 改成負的 / NaN,以前 check_run() 回空錯誤。"""
    from test_run_extensions import with_ext
    from ops_core.core.schema import check_run
    r = with_ext()
    r["extensions"]["opsval"]["usage"]["cost_usd"] = bad
    assert check_run(r), bad
    r["extensions"]["opsval"]["usage"].update(cost_usd=None, unknown_reason="未知原因")
    assert check_run(r) == []


@pytest.mark.parametrize("field", ["input_tokens", "output_tokens"])
@pytest.mark.parametrize("bad", [-1, -0.5, 1.5, float("nan")])
def test_token_counts_must_be_non_negative_integers(field, bad):
    from test_run_extensions import with_ext
    from ops_core.core.schema import check_run
    r = with_ext()
    r["extensions"]["opsval"]["usage"][field] = bad
    assert check_run(r), (field, bad)


def test_non_finite_numbers_inside_event_payloads_are_refused():
    import json as _json
    ev = make_event("W1", 1, "request_received", {"goal": "g", "project": "p", "text_ref": "t", "weight": float("nan")})
    assert check_event(_json.loads(_json.dumps(ev))) == []        # 沒被 schema 管轄的欄位不在這條的範圍
    e2 = make_event("W1", 2, "wait_timeout", {"timeout_seq": float("nan")})
    assert check_event(e2)
    e3 = make_event("W1", 3, "wait_timeout", {"timeout_seq": 2.5})
    assert check_event(e3)
