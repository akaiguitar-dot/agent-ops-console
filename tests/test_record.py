"""包 2:統一任務紀錄雛形 —— 一次工作可以追到全部嘗試、配置與驗收。"""
import copy
import json

import pytest

from ops_core.core import factory_loader as fl
from ops_core.core.record import RECORD_SCHEMA, build_record
from fakes import ScriptedSender
from ops_core.runtime.dispatcher import dispatch_once
from ops_core.runtime.store import OpsStore
from test_store import Drv, clock
from test_factory import COMMITTED


@pytest.fixture
def story(db):
    """一件曲折的工作:派工被拒 → 重派 → 問卡 → 交件 → 驗收退修 → 決策者 要改 → 原班關掉 → 換班 → 驗收通過。"""
    s = OpsStore(db, require_trusted_source=False)
    eff = fl.resolve_release(fl.load_tree(COMMITTED), "rel-neutral")
    h = s.save_config(fl.snapshot(eff))
    d = Drv(s, "W1")
    snd = ScriptedSender([("rejected", "班不存在")])
    d.ok("request_received", {"goal": "修好漏回訊息", "project": "ops-system", "text_ref": "t1"})
    d.ok("intake_validated", {"text_ref": "t1"})
    d.ok("interpreted", {"plan": "p", "acceptance": [{"id": "c1", "required": True}, {"id": "c2", "required": False}]})
    d.ok("dispatched", {"owner_session": "S1", "run_id": "run-1", "config_hash": h, "input_hash": "in1"})
    dispatch_once(s, snd, clock)                                                    # 被拒 → 待派工
    d.ok("dispatched", {"owner_session": "S2", "run_id": "run-2", "config_hash": h, "input_hash": "in2"})
    dispatch_once(s, snd, clock)                                                    # 接收 → 執行中
    d.ok("card_raised", {"card_id": "card-1", "req_version": 1})
    d.ok("answer_received", {"card_id": "card-1", "req_version": 1, "answer_ref": "ans-1", "verified": True})
    dispatch_once(s, snd, clock)
    d.deliver("h1")
    d.ok("verification_recorded", {"condition_id": "c1", "status": "failed", "bundle_hash": s.get_item("W1")["current_bundle"]["hash"], "req_version": 1,
                                   "evidence": {"source": "pytest", "observed_at": "2026-10-24T11:00:00", "measurement_version": "v1",
                                                "estimate": False, "reason": None}})
    d.ok("verification_concluded", {"verdict": "fail"})
    dispatch_once(s, snd, clock)                                                    # resume_owner 送出
    d.ok("revision_requested", {"text_ref": "t2"})                                  # 決策者 要改
    d.ok("owner_closed", {"session": "S2"})
    d.ok("handoff_packaged", {"handoff_id": s.get_item("W1")["handoff"]["handoff_id"], "package_hash": "pk", "req_version": 2})
    d.ok("handoff_acked", {"handoff_id": s.get_item("W1")["handoff"]["handoff_id"], "new_session": "S3", "run_id": "run-3",
                           "package_hash": "pk", "req_version": 2}, source={"kind": "session", "id": "S3"})
    o = s.get_item("W1")["owner"]
    r = d.send("work_delivered", {"run_id": o["run_id"], "req_version": 2, "artifacts": [{"path": "out/b", "type": "file", "hash": "h2"}]},
               source={"kind": "session", "id": "S3"})
    assert r.outcome == "applied", r
    d.ok("verification_recorded", {"condition_id": "c1", "status": "passed", "bundle_hash": s.get_item("W1")["current_bundle"]["hash"], "req_version": 2,
                                   "evidence": {"source": "pytest", "observed_at": "2026-10-24T12:00:00", "measurement_version": "v1",
                                                "estimate": False, "reason": None}})
    d.ok("verification_concluded", {"verdict": "pass"})
    yield s, h
    s.close()


def test_story_ends_done(story):
    s, _ = story
    assert s.get_item("W1")["state"] == "done"


def test_record_lists_every_attempt_with_owner_config_and_result(story):
    s, h = story
    rec = s.task_record("W1")
    assert rec["schema"] == RECORD_SCHEMA and rec["state"] == "done" and rec["state_label"] == "已完成"
    runs = [(a["run_id"], a["owner_session"], a["generation"], a["result"]) for a in rec["attempts"]]
    assert runs == [("run-1", "S1", 1, "failed"), ("run-2", "S2", 2, "delivered"), ("run-2#1", "S2", 2, "superseded"),
                    ("run-2#2", "S2", 2, "owner_closed"), ("run-3", "S3", 3, "delivered")]
    for a in rec["attempts"][:2]:
        assert a["config"]["hash"] == h and a["config"]["snapshot"]["release"] == "rel-neutral" and a["config"]["reason"] is None
    assert rec["attempts"][-1]["config"]["hash"] == "handoff" and rec["attempts"][-1]["config"]["reason"]
    assert [a["input_hash"] for a in rec["attempts"][:2]] == ["in1", "in2"]


def test_record_maps_artifacts_to_the_attempt_that_made_them(story):
    s, _ = story
    rec = s.task_record("W1")
    by = {a["run_id"]: [x["hash"] for x in a["artifacts"]] for a in rec["attempts"]}
    assert by["run-2"] == ["h1"] and by["run-3"] == ["h2"] and by["run-1"] == []
    assert [x["hash"] for x in rec["artifacts"]] == ["h1", "h2"]


def test_record_shows_acceptance_with_evidence_and_the_failed_round(story):
    s, _ = story
    acc = s.task_record("W1")["acceptance"]
    c1 = next(c for c in acc["conditions"] if c["id"] == "c1")
    assert c1["status"] == "passed" and c1["bundle_hash"] == s.get_item("W1")["current_bundle"]["hash"] and c1["evidence"]["source"] == "pytest" and c1["req_version"] == 2
    c2 = next(c for c in acc["conditions"] if c["id"] == "c2")
    assert c2["status"] == "pending" and c2["evidence"]["source"] is None and c2["evidence"]["reason"]      # 沒證據 = null + 原因,不是 0
    failed_round = [h for h in acc["history"] if any(c["status"] == "failed" for c in h["conditions"])]
    assert failed_round, "驗收失敗那一輪的證據要留在歷史"


def test_record_cards_commands_and_interventions(story):
    s, _ = story
    rec = s.task_record("W1")
    assert [(c["card_id"], c["state"], c["answer_ref"]) for c in rec["cards"]] == [("card-1", "answered", "ans-1")]
    kinds = [(c["kind"], c["target"], c["delivery"]) for c in rec["commands"]]
    assert kinds[0] == ("dispatch", "S1", "rejected") and ("deliver_answer", "S2", "delivered") in kinds
    first = rec["commands"][0]
    assert first["receipts"] == ["rejected"] and first["ledger"] == "rejected"
    kinds = [(i["type"], i["kind"], i["phase"]) for i in rec["interventions"]]
    assert kinds == [("answer_received", "approval_or_answer", "during_execution"), ("revision_requested", "requirement_revision", "during_execution")]
    assert [i["req_version"] for i in rec["interventions"]] == [1, 2]
    assert all(i["who"]["kind"] == "entry" for i in rec["interventions"])           # 只有人;架構班是 AI,不算人工介入
    assert not any(i["type"] in ("interpreted", "dispatched", "handoff_packaged") for i in rec["interventions"])
    assert not any(i["type"] in ("request_received", "intake_validated") for i in rec["interventions"])        # 原始需求不是介入


def test_actors_are_split_into_human_ai_and_program(story):
    s, _ = story
    rec = s.task_record("W1")
    a = rec["actors"]
    assert a["human"]["interventions"] == 2 and a["human"]["events"] == 4              # 原始需求 2 + 答案 + 修改
    ai_types = {t["type"] for t in rec["timeline"] if t["actor_class"] == "ai"}
    assert {"interpreted", "dispatched", "handoff_packaged"} <= ai_types
    prog_types = {t["type"] for t in rec["timeline"] if t["actor_class"] == "program"}
    assert {"receipt", "owner_closed", "verification_recorded", "verification_concluded"} <= prog_types
    assert a["human"]["events"] + a["ai"]["events"] + a["program"]["events"] == len(rec["timeline"])
    assert a["ai"]["by_source"]["architect"] > 0 and a["ai"]["by_source"]["session"] > 0


def test_a_human_act_that_changed_nothing_is_still_listed_but_not_counted_as_applied(db):
    s = OpsStore(db, require_trusted_source=False)
    d = Drv(s)
    d.to_dispatched()
    dispatch_once(s, ScriptedSender(), clock)
    d.send("answer_received", {"card_id": "nope", "req_version": 1, "answer_ref": "a", "verified": True})          # 沒有這張卡 → 歷史
    rec = s.task_record("W1")
    assert [(i["type"], i["outcome"]) for i in rec["interventions"]] == [("answer_received", "history_only")]
    assert rec["actors"]["human"]["interventions"] == 0
    s.close()


def test_record_timeline_is_the_whole_history_in_order(story):
    s, _ = story
    rec = s.task_record("W1")
    evs = s.events(item_id="W1")
    assert [t["event_id"] for t in rec["timeline"]] == [e["event_id"] for e in evs]
    assert rec["counts"]["events"] == len(evs) and rec["counts"]["attempts"] == 5
    assert rec["counts"]["applied"] + rec["counts"]["history_only"] + rec["counts"]["rejected"] == len(evs)


def test_complete_when_everything_is_stored(story):
    s, _ = story
    assert s.task_record("W1")["completeness"] == {"complete": True, "gaps": []}


def test_gaps_are_named_when_config_snapshot_was_never_saved(db):
    s = OpsStore(db, require_trusted_source=False)
    d = Drv(s)
    d.to_dispatched()
    rec = s.task_record("W1")
    assert rec["completeness"]["complete"] is False
    gap = rec["completeness"]["gaps"][0]
    assert gap["missing"] == "config" and "config_snapshot_missing" in gap["reason"]
    s.close()


def test_record_is_json_serializable_and_pure(story):
    s, _ = story
    item = s.get_item("W1")
    args = (item, s.events(item_id="W1"), s.commands(item_id="W1"), s.receipts("W1"), s.configs())
    frozen = copy.deepcopy(args)
    r1, r2 = build_record(*args), build_record(*args)
    assert r1 == r2 and args == frozen
    json.dumps(r1, ensure_ascii=False)


def test_record_for_unknown_item_is_none(db):
    s = OpsStore(db, require_trusted_source=False)
    assert s.task_record("nope") is None
    s.close()


def test_record_survives_restart(db):
    s = OpsStore(db, require_trusted_source=False)
    d = Drv(s)
    d.to_dispatched()
    a = s.task_record("W1")
    s.close()
    s2 = OpsStore(db, require_trusted_source=False)
    assert s2.task_record("W1") == a
    s2.close()


def test_receipts_helper_filters_by_item(db):
    s = OpsStore(db, require_trusted_source=False)
    Drv(s, "A").to_dispatched()
    Drv(s, "B").to_dispatched()
    dispatch_once(s, ScriptedSender(), clock, limit=5)
    assert len(s.receipts()) == 2 and len(s.receipts("A")) == 1 and s.receipts("A")[0]["command_id"].startswith("cmd:A-")
    s.close()


def test_rejected_and_late_events_appear_in_the_timeline_not_hidden(db):
    s = OpsStore(db, require_trusted_source=False)
    d = Drv(s)
    d.to_dispatched()
    dispatch_once(s, ScriptedSender(), clock)
    d.send("intake_validated", {"text_ref": "t"})                                                     # rejected(狀態不對)
    d.send("answer_received", {"card_id": "c", "req_version": 1, "answer_ref": "a", "verified": True})    # history_only
    rec = s.task_record("W1")
    outs = [t["outcome"] for t in rec["timeline"]]
    assert "rejected" in outs and "history_only" in outs
    assert rec["counts"]["rejected"] == 1 and rec["counts"]["history_only"] == 1
    s.close()
