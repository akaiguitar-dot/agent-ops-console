"""包 1-③:持久狀態與待送命令(SQLite)。

交易中斷、重開、並行、重送、亂序、送達不明。全部離線:sender 是 tests/fakes.py 的劇本假貨,
conftest 的 forbid_externals 讓任何真出口(網路 / 外部程式)一碰就失敗。
"""
import copy
import json
import multiprocessing as mp
import random
import sqlite3

import pytest

import _workers
from ops_core.core.g3_ids import receipt_id
from ops_core.core.replay import replay
from ops_core.core.schema import check_command, check_item
from ops_core.core.states import EVENT_TYPES, STATES
from fakes import ScriptedSender
from helpers import World, default_source, make_event, stamp
from ops_core.runtime.dispatcher import ForbiddenSender, dispatch_once, resolve_unknowns
from ops_core.runtime.guard import ExternalCallBlocked
from ops_core.runtime.store import OpsStore, StoreError

CLOCK_N = [0]


def clock():
    CLOCK_N[0] += 1
    return stamp(1000 + CLOCK_N[0])


class Drv:
    """對著資料庫的事件提交器(跟 helpers.World 同樣的用法,但每一步都經過 store)。"""

    def __init__(self, store, item_id="W1"):
        self.s, self.item_id, self.n = store, item_id, 0

    @property
    def item(self):
        return self.s.get_item(self.item_id)

    @property
    def state(self):
        return self.item["state"] if self.item else None

    def ev(self, t, payload, **kw):
        self.n += 1
        it = self.item
        sid = it["owner"]["session"] if it and it["owner"] else "S1"
        kw.setdefault("source", default_source(t, sid))
        kw.setdefault("event_id", f"{self.item_id}-d{self.n}")
        return make_event(self.item_id, self.n, t, payload, **kw)

    def send(self, t, payload, **kw):
        return self.s.apply(self.ev(t, payload, **kw))

    def ok(self, t, payload, **kw):
        r = self.send(t, payload, **kw)
        assert r.outcome == "applied", (t, r)
        return r

    def to_dispatched(self, session="S1", run="run-1"):
        self.ok("request_received", {"goal": "g", "project": "ops-system", "text_ref": "t"})
        self.ok("intake_validated", {"text_ref": "t"})
        self.ok("interpreted", {"plan": "p", "acceptance": [{"id": "c1", "required": True}]})
        return self.ok("dispatched", {"owner_session": session, "run_id": run, "config_hash": "c", "input_hash": "i"})

    def deliver(self, h="h1"):
        o = self.item["owner"]
        return self.send("work_delivered", {"run_id": o["run_id"], "req_version": self.item["requirement_version"],
                                            "artifacts": [{"path": "p", "type": "f", "hash": h}]},
                         source={"kind": "session", "id": o["session"]})


@pytest.fixture
def store(db):
    s = OpsStore(db, require_trusted_source=False)
    yield s
    s.close()


def running(store, sender=None):
    d = Drv(store)
    d.to_dispatched()
    sender = sender or ScriptedSender()
    dispatch_once(store, sender, clock)
    assert d.state == "running"
    return d, sender


def file_snapshot(store):
    """資料庫內容的可比較快照(不含自動編號以外的時間)。"""
    return {"items": store.items(), "events": [(e["event_id"], e["outcome"], e["reason"]) for e in store.events()],
            "commands": [(c["command_id"], c["state"], c["attempts"]) for c in store.commands()]}


# ============================================================ 基本
class TestBasics:
    def test_apply_persists_item_event_and_commands_in_one_go(self, store):
        d = Drv(store)
        r = d.to_dispatched()
        assert r.command_ids and store.commands(state="pending")[0]["command_id"] == r.command_ids[0]
        assert [e["type"] for e in store.events()] == ["request_received", "intake_validated", "interpreted", "dispatched"]
        assert check_item(store.get_item("W1")) == []

    def test_reopen_sees_everything(self, db):
        s1 = OpsStore(db, require_trusted_source=False)
        Drv(s1).to_dispatched()
        snap = file_snapshot(s1)
        s1.close()
        s2 = OpsStore(db, require_trusted_source=False)
        assert file_snapshot(s2) == snap
        s2.close()

    def test_stored_commands_are_schema_valid_in_every_state(self, store):
        d, _ = running(store)
        d.ok("revision_requested", {"text_ref": "t2"})
        for c in store.commands():
            assert check_command(c) == [], c

    def test_full_flow_through_dispatcher(self, store):
        d, sender = running(store)
        assert d.deliver().outcome == "applied"
        assert sender.calls == [(store.commands()[0]["command_id"], 1, "dispatch", "S1")]
        cmd = store.commands()[0]
        assert cmd["state"] == "delivered" and cmd["receipt_id"] == receipt_id(cmd["command_id"], "send", 1)   # 第 15 段二:統一用 g3_ids

    def test_in_memory_db_for_throwaway_use(self):
        s = OpsStore(":memory:", require_trusted_source=False)
        Drv(s).to_dispatched()
        assert s.get_item("W1")["state"] == "awaiting_ack"

    def test_garbage_events_never_crash_the_store(self, store):
        for junk in (None, "x", 5, [], {}, {"event_id": "e"}, {"event_id": "e", "dedupe_key": "d", "item_id": "I", "type": "zzz"}):
            r = store.apply(junk)
            assert r.outcome == "rejected"
        # 有身分欄位的垃圾會被記成 rejected 事件,沒有的只回拒絕
        assert [e["outcome"] for e in store.events()] == ["rejected"]

    def test_extra_protected_dir_from_env_is_refused(self, tmp_path, monkeypatch):
        monkeypatch.setenv("OPS_CORE_PROTECTED_DIRS", "my-real-state, other")
        with pytest.raises(StoreError):
            OpsStore(tmp_path / "my-real-state" / "x.db", require_trusted_source=False)
        OpsStore(tmp_path / "scratch" / "x.db", require_trusted_source=False)   # 沒列的資料夾照常可開

    def test_official_state_db_location_is_refused(self, tmp_path):
        with pytest.raises(StoreError):
            OpsStore(tmp_path / ".ops-core" / "bridge" / "state.db", require_trusted_source=False)
        from pathlib import Path
        with pytest.raises(StoreError):
            OpsStore(Path.home() / ".ops-core" / "bridge" / "ops-core.db", require_trusted_source=False)


# ============================================================ 重送 / 去重
class TestDuplicates:
    def test_same_event_twice_has_one_logical_effect(self, store):
        d = Drv(store)
        ev = d.ev("request_received", {"goal": "g", "project": "p", "text_ref": "t"})
        r1, r2 = store.apply(ev), store.apply(copy.deepcopy(ev))
        assert (r1.outcome, r2.outcome) == ("applied", "duplicate")
        assert len(store.events()) == 1 and store.get_item("W1")["version"] == 1

    def test_same_dedupe_key_with_new_event_id_is_duplicate(self, store):
        d = Drv(store)
        d.ok("request_received", {"goal": "g", "project": "p", "text_ref": "t"})
        e2 = d.ev("intake_validated", {"text_ref": "t"}, dedupe_key="W1-d1")
        assert store.apply(e2).outcome == "duplicate"
        assert d.state == "received"

    def test_resend_does_not_duplicate_commands(self, store):
        d = Drv(store)
        d.to_dispatched()
        ev = store.events()[-1]["body"]
        for _ in range(5):
            assert store.apply(copy.deepcopy(ev)).outcome == "duplicate"
        assert len(store.commands()) == 1

    def test_duplicate_of_rejected_event_stays_rejected_once(self, store):
        d = Drv(store)
        d.ok("request_received", {"goal": "g", "project": "p", "text_ref": "t"})
        bad = d.ev("intake_validated", {"text_ref": "t"}, event_id="dup-bad-1")
        store.apply(d.ev("intake_validated", {"text_ref": "t"}))
        assert store.apply(bad).outcome == "rejected"
        assert store.apply(copy.deepcopy(bad)).outcome == "duplicate"
        assert len([e for e in store.events() if e["outcome"] == "rejected"]) == 1

    def test_duplicate_receipt_event_does_not_double_advance(self, store):
        d = Drv(store)
        d.to_dispatched()
        cid = store.commands()[0]["command_id"]
        ev = d.ev("receipt", {"command_id": cid, "outcome": "accepted"})
        assert store.apply(ev).outcome == "applied"
        v = d.item["version"]
        assert store.apply(copy.deepcopy(ev)).outcome == "duplicate" and d.item["version"] == v

    def test_replaying_whole_log_into_fresh_store_with_duplicates_gives_same_result(self, db, tmp_path):
        s1 = OpsStore(db, require_trusted_source=False)
        d, _ = running(s1)
        d.deliver()
        d.ok("revision_requested", {"text_ref": "t2"})
        log = [e["body"] for e in s1.events()]
        s2 = OpsStore(tmp_path / "second.db", require_trusted_source=False)
        for e in log + log[::-1] + log:           # 重複、倒序重複都灌進去
            s2.apply(copy.deepcopy(e))
        assert s2.items() == s1.items()
        s1.close(); s2.close()


# ============================================================ 版本衝突
class TestConflicts:
    def test_stale_expected_version_is_conflict_not_recorded_and_retry_works(self, store):
        d, _ = running(store)
        v = d.item["version"]
        d.ok("routing_updated", {"preferred_session": "S2"})          # 另一班先動了 → 版本 +1
        r = d.send("blocker_reported", {"reason": "r", "blocker_owner": "o", "unblock_condition": "u"}, expected_version=v)
        assert r.outcome == "conflict"
        assert d.state == "running" and store.conflicts()[-1]["item_id"] == "W1"
        assert all(e["type"] != "blocker_reported" for e in store.events())      # 沒留下半套
        r = d.send("blocker_reported", {"reason": "r", "blocker_owner": "o", "unblock_condition": "u"}, expected_version=d.item["version"])
        assert r.outcome == "applied" and d.state == "blocked"

    def test_same_event_id_can_retry_after_conflict(self, store):
        d, _ = running(store)
        ev = d.ev("blocker_reported", {"reason": "r", "blocker_owner": "o", "unblock_condition": "u"}, expected_version=1)
        assert store.apply(ev).outcome == "conflict"
        ev["expected_version"] = d.item["version"]           # 重讀後帶新版本,同一個事件 id 重交
        assert store.apply(ev).outcome == "applied"

    def test_two_threads_race_on_expected_version_exactly_one_wins(self, db):
        import threading
        s0 = OpsStore(db, require_trusted_source=False)
        d, _ = running(s0)
        v = d.item["version"]
        out = []

        def worker(i):
            s = OpsStore(db, require_trusted_source=False)
            ev = make_event("W1", 500 + i, "blocker_reported", {"reason": f"r{i}", "blocker_owner": "o", "unblock_condition": "u"},
                            expected_version=v, event_id=f"race-{i}", source={"kind": "session", "id": "S1"})
            out.append(s.apply(ev).outcome)
            s.close()
        ts = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        assert sorted(out) == ["applied"] + ["conflict"] * 5
        assert s0.get_item("W1")["state"] == "blocked"
        s0.close()


# ============================================================ 亂序
class TestOutOfOrder:
    def _cause_effect(self, d):
        d.ok("request_received", {"goal": "g", "project": "p", "text_ref": "t"})
        cause = d.ev("intake_validated", {"text_ref": "t"})
        effect = d.ev("interpreted", {"plan": "p", "acceptance": [{"id": "c1", "required": True}]}, causation_id=cause["event_id"])
        return cause, effect

    def test_effect_before_cause_is_parked_then_released_in_causal_order(self, store):
        d = Drv(store)
        cause, effect = self._cause_effect(d)
        r = store.apply(effect)
        assert r.outcome == "parked" and d.state == "received" and len(store.parked()) == 1
        assert store.apply(copy.deepcopy(effect)).outcome == "duplicate"          # 停車中再送一次也不重複
        r = store.apply(cause)
        assert r.outcome == "applied" and d.state == "to_dispatch" and store.parked() == []
        assert [e["type"] for e in store.events()] == ["request_received", "intake_validated", "interpreted"]

    def test_three_event_chain_arriving_in_reverse(self, store):
        d = Drv(store)
        d.ok("request_received", {"goal": "g", "project": "p", "text_ref": "t"})
        e1 = d.ev("intake_validated", {"text_ref": "t"})
        e2 = d.ev("interpreted", {"plan": "p", "acceptance": [{"id": "c1", "required": True}]}, causation_id=e1["event_id"])
        e3 = d.ev("dispatched", {"owner_session": "S1", "run_id": "r1", "config_hash": "c", "input_hash": "i"}, causation_id=e2["event_id"])
        assert [store.apply(e).outcome for e in (e3, e2)] == ["parked", "parked"]
        assert store.apply(e1).outcome == "applied"
        assert d.state == "awaiting_ack" and store.parked() == []
        assert len(store.commands()) == 1

    def test_effect_of_a_rejected_cause_is_rejected_not_applied(self, store):
        d = Drv(store)
        d.ok("request_received", {"goal": "g", "project": "p", "text_ref": "t"})
        bad_cause = d.ev("interpreted", {"plan": "p", "acceptance": [{"id": "c1", "required": True}]})      # 狀態不對 → rejected
        effect = d.ev("intake_validated", {"text_ref": "t"}, causation_id=bad_cause["event_id"])
        assert store.apply(effect).outcome == "parked"
        assert store.apply(bad_cause).outcome == "rejected"
        ev = {e["event_id"]: e for e in store.events()}[effect["event_id"]]
        assert ev["outcome"] == "rejected" and ev["reason"].startswith("store:cause_not_applied")
        assert d.state == "received"

    def test_effect_of_a_history_only_cause_is_not_applied(self, store):
        d, _ = running(store)
        late = d.send("answer_received", {"card_id": "c", "req_version": 1, "answer_ref": "a", "verified": True})
        assert late.outcome == "history_only"
        effect = d.ev("blocker_reported", {"reason": "r", "blocker_owner": "o", "unblock_condition": "u"}, causation_id=store.events()[-1]["event_id"])
        assert store.apply(effect).outcome == "rejected" and d.state == "running"

    def test_delivery_arrives_before_receipt(self, store):
        d = Drv(store)
        d.to_dispatched()
        c = store.claim_pending(1)[0]                                    # 派工已送出(送出中),回執還沒到
        assert d.deliver().outcome == "applied" and d.state == "to_verify"   # 交件先到 = 隱含已接收
        cid = c["command_id"]
        assert d.item["commands"][cid]["status"] == "delivered"
        store.finish_command(cid, c["attempts"], "accepted", None, clock())  # 遲到的回執
        assert d.state == "to_verify"
        late = [e for e in store.events() if e["type"] == "receipt"][0]
        assert late["outcome"] == "history_only" and late["reason"] == "receipt_already_recorded"

    def test_delivery_before_an_unsent_dispatch_voids_the_unsent_command(self, store):
        d = Drv(store)
        d.to_dispatched()
        assert d.deliver().outcome == "applied"
        sender = ScriptedSender()
        assert dispatch_once(store, sender, clock) == [] and sender.calls == []
        assert store.commands()[0]["state"] == "voided"

    def test_event_for_missing_item_is_rejected(self, store):
        d = Drv(store, "GHOST")
        assert d.send("intake_validated", {"text_ref": "t"}).outcome == "rejected"


# ============================================================ 交易中斷與重開
FAULTS = ["after_event_insert", "after_item_update", "after_commands_insert", "before_commit"]


class TestCrashAtomicity:
    @pytest.mark.parametrize("point", FAULTS)
    def test_rollback_is_total_and_retry_gives_same_result_as_clean_run(self, tmp_path, point):
        def script(s, d, inject):
            d.ok("request_received", {"goal": "g", "project": "p", "text_ref": "t"})
            d.ok("intake_validated", {"text_ref": "t"})
            d.ok("interpreted", {"plan": "p", "acceptance": [{"id": "c1", "required": True}]})
            ev = d.ev("dispatched", {"owner_session": "S1", "run_id": "r1", "config_hash": "c", "input_hash": "i"})
            if inject:
                snap = file_snapshot(s)
                s.fault = lambda p: (_ for _ in ()).throw(RuntimeError(p)) if p == point else None
                with pytest.raises(RuntimeError):
                    s.apply(ev)
                s.fault = None
                assert file_snapshot(s) == snap, f"{point} 之後留下了半套資料"
            assert s.apply(ev).outcome == "applied"

        clean = OpsStore(tmp_path / "clean.db", require_trusted_source=False); script(clean, Drv(clean), False)
        faulty = OpsStore(tmp_path / "faulty.db", require_trusted_source=False); script(faulty, Drv(faulty), True)
        assert file_snapshot(faulty) == file_snapshot(clean)
        clean.close(); faulty.close()

    def test_process_killed_before_commit_leaves_no_partial_state(self, db):
        s = OpsStore(db, require_trusted_source=False)
        d = Drv(s)
        d.ok("request_received", {"goal": "g", "project": "p", "text_ref": "t"})
        d.ok("intake_validated", {"text_ref": "t"})
        d.ok("interpreted", {"plan": "p", "acceptance": [{"id": "c1", "required": True}]})
        before = file_snapshot(s)
        ev = d.ev("dispatched", {"owner_session": "S1", "run_id": "r1", "config_hash": "c", "input_hash": "i"})
        ctx = mp.get_context("spawn")
        p = ctx.Process(target=_workers.crash_before_commit, args=((str(db), ev),))
        p.start(); p.join(60)
        assert p.exitcode == 3, p.exitcode
        s2 = OpsStore(db, require_trusted_source=False)                       # 重開
        assert file_snapshot(s2) == before
        assert s2.apply(ev).outcome == "applied" and len(s2.commands(state="pending")) == 1
        s.close(); s2.close()

    def test_pending_commands_survive_restart_and_are_sent_exactly_once(self, db):
        s = OpsStore(db, require_trusted_source=False)
        r = Drv(s).to_dispatched()
        s.close()
        s2 = OpsStore(db, require_trusted_source=False)
        sender = ScriptedSender()
        dispatch_once(s2, sender, clock)
        dispatch_once(s2, sender, clock)
        assert sender.ids == r.command_ids
        s2.close()
        s3 = OpsStore(db, require_trusted_source=False)
        dispatch_once(s3, sender, clock)
        assert sender.ids == r.command_ids           # 重開再跑也不重送
        s3.close()

    def test_killed_after_claim_becomes_unknown_and_is_not_blindly_resent(self, db):
        s = OpsStore(db, require_trusted_source=False)
        d = Drv(s)
        d.to_dispatched()
        cid = s.commands()[0]["command_id"]
        ctx = mp.get_context("spawn")
        p = ctx.Process(target=_workers.crash_after_claim, args=(str(db),))
        p.start(); p.join(60)
        assert p.exitcode == 5
        s2 = OpsStore(db, require_trusted_source=False)
        assert s2.commands()[0]["state"] == "sending" and s2.commands()[0]["attempts"] == 1
        sender = ScriptedSender()
        assert dispatch_once(s2, sender, clock) == [] and sender.calls == []         # 「送出中」的不會被再撈
        s2.recover_sending(clock())
        c = s2.commands()[0]
        assert c["state"] == "unknown" and s2.get_item("W1")["state"] == "delivery_unknown"
        assert dispatch_once(s2, sender, clock) == [] and sender.calls == []         # 還是不盲重送
        # 查證:沒送到 → 同一個命令 id 重送,attempts=2
        resolve_unknowns(s2, lambda cmd: "not_delivered", clock)
        assert s2.get_item("W1")["state"] == "awaiting_ack" and s2.commands()[0]["state"] == "pending"
        dispatch_once(s2, sender, clock)
        assert sender.calls == [(cid, 2, "dispatch", "S1")]
        assert s2.get_item("W1")["state"] == "running"
        s.close(); s2.close()


# ============================================================ 送達不明
class TestDeliveryUnknownRuntime:
    @pytest.mark.parametrize("step", ["uncertain", "boom", ("maybe", None)])
    def test_uncertain_send_marks_unknown_without_resend(self, store, step):
        d = Drv(store)
        d.to_dispatched()
        sender = ScriptedSender([step])
        res = dispatch_once(store, sender, clock)
        assert [r[1] for r in res] == ["unknown"]
        assert store.commands()[0]["state"] == "unknown" and d.state == "delivery_unknown"
        dispatch_once(store, sender, clock)
        assert len(sender.calls) == 1

    def test_lookup_cannot_tell_keeps_waiting(self, store):
        d = Drv(store)
        d.to_dispatched()
        dispatch_once(store, ScriptedSender(["uncertain"]), clock)
        assert resolve_unknowns(store, lambda c: None, clock) == []
        assert d.state == "delivery_unknown"

    def test_lookup_delivered_continues_without_resend(self, store):
        d = Drv(store)
        d.to_dispatched()
        sender = ScriptedSender(["uncertain"])
        dispatch_once(store, sender, clock)
        resolve_unknowns(store, lambda c: "delivered", clock)
        assert d.state == "running" and store.commands()[0]["state"] == "delivered" and len(sender.calls) == 1

    def test_lookup_failed_redispatches_with_new_command(self, store):
        d = Drv(store)
        d.to_dispatched()
        dispatch_once(store, ScriptedSender(["uncertain"]), clock)
        resolve_unknowns(store, lambda c: "failed", clock)
        assert d.state == "to_dispatch" and store.commands()[0]["state"] == "failed"
        d.ok("dispatched", {"owner_session": "S2", "run_id": "run-2", "config_hash": "c", "input_hash": "i"})
        assert [c["state"] for c in store.commands()] == ["failed", "pending"]

    def test_refused_send_is_failed_not_unknown(self, store):
        d = Drv(store)
        d.to_dispatched()
        dispatch_once(store, ScriptedSender([("rejected", "班不存在")]), clock)
        assert store.commands()[0]["state"] == "rejected" and d.state == "to_dispatch"

    def test_stale_attempt_report_is_ignored(self, store):
        d = Drv(store)
        d.to_dispatched()
        c = store.claim_pending(1)[0]
        assert store.finish_command(c["command_id"], c["attempts"] + 1, "accepted", None, clock()) is None
        assert store.mark_unknown(c["command_id"], 99, clock()) is None
        assert store.finish_command(c["command_id"], c["attempts"], "accepted", None, clock()).outcome == "applied"
        assert store.finish_command(c["command_id"], c["attempts"], "failed", "x", clock()) is None     # 已經有結果

    def test_unknown_answer_delivery_then_not_delivered_resends_to_original_owner(self, store):
        d, sender = running(store)
        d.ok("card_raised", {"card_id": "card-1", "req_version": 1})
        d.ok("answer_received", {"card_id": "card-1", "req_version": 1, "answer_ref": "a", "verified": True})
        sender2 = ScriptedSender(["uncertain"])
        dispatch_once(store, sender2, clock)
        assert d.state == "delivery_unknown"
        resolve_unknowns(store, lambda c: "not_delivered", clock)
        dispatch_once(store, sender2, clock)
        assert [c[3] for c in sender2.calls] == ["S1", "S1"] and d.state == "running"


# ============================================================ 取消與在途命令
class TestCancelInFlight:
    def test_cancel_voids_unsent_commands_and_nothing_is_sent(self, store):
        d = Drv(store)
        d.to_dispatched()
        d.ok("cancel_requested", {"decision_source": "owner", "reason": "不做了"})
        cmd = store.commands()[0]
        assert cmd["state"] == "voided" and d.item["commands"][cmd["command_id"]]["status"] == "voided"
        sender = ScriptedSender()
        assert dispatch_once(store, sender, clock) == [] and sender.calls == []

    def test_cancel_after_send_keeps_command_and_reconciles_receipt(self, store):
        d = Drv(store)
        d.to_dispatched()
        c = store.claim_pending(1)[0]                                    # 已經送出去了(送出中)
        d.ok("cancel_requested", {"decision_source": "owner", "reason": "不做了"})
        assert store.commands()[0]["state"] == "sending"                 # 沒被作廢
        assert d.item["commands"][c["command_id"]]["status"] == "cancel_requested"
        store.finish_command(c["command_id"], c["attempts"], "accepted", None, clock())
        assert d.state == "cancelled" and d.item["commands"][c["command_id"]]["status"] == "delivered"      # 核對完,不復活

    def test_cancel_then_unknown_then_not_delivered_is_voided_not_resent(self, store):
        d = Drv(store)
        d.to_dispatched()
        c = store.claim_pending(1)[0]
        d.ok("cancel_requested", {"decision_source": "owner", "reason": "r"})
        store.mark_unknown(c["command_id"], c["attempts"], clock())
        store.resolve_unknown(c["command_id"], "not_delivered", clock())
        assert store.commands()[0]["state"] == "voided" and d.item["commands"][c["command_id"]]["status"] == "not_delivered"
        sender = ScriptedSender()
        assert dispatch_once(store, sender, clock) == [] and not sender.calls

    def test_late_delivery_after_cancel_is_history_in_store(self, store):
        d, _ = running(store)
        d.ok("cancel_requested", {"decision_source": "owner", "reason": "r"})
        assert d.deliver().outcome == "history_only"
        assert d.item["artifacts"] == [] and d.state == "cancelled"


# ============================================================ 並行
class TestParallel:
    def test_many_processes_create_the_db_at_the_same_time(self, tmp_path):
        ctx = mp.get_context("spawn")
        db = str(tmp_path / "fresh" / "race.db")
        with ctx.Pool(6) as pool:
            assert all(pool.map(_workers.open_fresh, [db] * 6))
        s = OpsStore(db, require_trusted_source=False)
        assert s.items() == {}
        s.close()

    def test_processes_write_different_items_without_loss(self, tmp_path):
        ctx = mp.get_context("spawn")
        db = str(tmp_path / "multi.db")
        OpsStore(db, require_trusted_source=False).close()
        jobs = []
        for w in range(4):
            evs = [make_event(f"P{w}-{i}", 1, "request_received", {"goal": "g", "project": "p", "text_ref": "t"}) for i in range(15)]
            jobs.append((db, evs))
        with ctx.Pool(4) as pool:
            res = pool.map(_workers.apply_events, jobs)
        assert all(o == "applied" for r in res for _, o in r)
        s = OpsStore(db, require_trusted_source=False)
        assert len(s.items()) == 60 and len(s.events()) == 60
        s.close()

    def test_processes_race_on_the_same_event_exactly_one_applies(self, tmp_path):
        ctx = mp.get_context("spawn")
        db = str(tmp_path / "same.db")
        OpsStore(db, require_trusted_source=False).close()
        ev = make_event("RACE", 1, "request_received", {"goal": "g", "project": "p", "text_ref": "t"})
        with ctx.Pool(6) as pool:
            res = pool.map(_workers.apply_events, [(db, [ev])] * 6)
        outs = sorted(o for r in res for _, o in r)
        assert outs == ["applied"] + ["duplicate"] * 5
        s = OpsStore(db, require_trusted_source=False)
        assert len(s.events()) == 1 and s.get_item("RACE")["version"] == 1
        s.close()

    def test_processes_claim_each_command_exactly_once(self, tmp_path):
        ctx = mp.get_context("spawn")
        db = str(tmp_path / "claim.db")
        s = OpsStore(db, require_trusted_source=False)
        for i in range(24):
            Drv(s, f"C{i}").to_dispatched()
        assert len(s.commands(state="pending")) == 24
        with ctx.Pool(4) as pool:
            res = pool.map(_workers.claim_all, [(db, 2)] * 4)
        got = [c for r in res for c in r]
        assert len(got) == 24 and len({c for c, _ in got}) == 24 and all(n == 1 for _, n in got)
        assert s.commands(state="pending") == []
        s.close()


# ============================================================ 預設 sender 與護欄
class TestOfflineGuards:
    def test_default_sender_is_forbidden_and_not_swallowed(self, store):
        Drv(store).to_dispatched()
        with pytest.raises(ExternalCallBlocked):
            dispatch_once(store, ForbiddenSender(), clock)
        assert store.commands()[0]["state"] == "sending"           # 像當機一樣:不會被當成「已送」

    def test_sender_that_touches_the_network_fails_loudly(self, store):
        import socket

        class Naughty:
            def send(self, command):
                socket.create_connection(("example.com", 80))
        Drv(store).to_dispatched()
        with pytest.raises(ExternalCallBlocked):
            dispatch_once(store, Naughty(), clock)

    def test_sender_that_spawns_a_process_fails_loudly(self, store):
        import subprocess

        class Naughty:
            def send(self, command):
                subprocess.run(["claude", "-p", "hi"])
        Drv(store).to_dispatched()
        with pytest.raises(ExternalCallBlocked):
            dispatch_once(store, Naughty(), clock)

    def test_other_external_exits_are_blocked(self):
        import os
        import webbrowser
        for fn, args in ((os.system, ("echo hi",)), (webbrowser.open, ("http://x",))):
            with pytest.raises(ExternalCallBlocked):
                fn(*args)

    def test_guard_is_restored_after_the_context(self):
        import socket
        from ops_core.runtime.guard import forbid_externals
        with pytest.raises(ExternalCallBlocked):
            socket.create_connection(("x", 1))
        # fixture 的 guard 還在外層;巢狀離開後也不該把外層拆掉
        with forbid_externals():
            pass
        with pytest.raises(ExternalCallBlocked):
            socket.create_connection(("x", 1))


# ============================================================ 重播與一致性
class TestReplayAgainstStore:
    def test_replay_equals_store_state(self, store):
        d, _ = running(store)
        d.deliver()
        d.send("answer_received", {"card_id": "x", "req_version": 1, "answer_ref": "a", "verified": True})   # late
        d.send("deploy_approved", {"ticket_id": "x", "approval_source": "faceid"})                            # rejected
        d.ok("revision_requested", {"text_ref": "t2"})
        d.ok("cancel_requested", {"decision_source": "h", "reason": "r"})
        r = replay(store.events())
        assert r.mismatches == [] and r.items == store.items()

    def test_replay_does_not_touch_store_or_world(self, store):
        d, _ = running(store)
        events = store.events()
        snap = file_snapshot(store)
        replay(events)
        assert file_snapshot(store) == snap          # 只讀事件;外部出口由 conftest 護欄把關

    def test_tampered_log_is_detected(self, store):
        d, _ = running(store)
        d.deliver()
        store.con.execute("UPDATE events SET outcome='rejected' WHERE type='work_delivered'")
        assert replay(store.events()).mismatches

    def test_store_derived_events_replay_too(self, store):
        d = Drv(store)
        d.to_dispatched()
        d.ok("cancel_requested", {"decision_source": "h", "reason": "r"})      # 產生 void:<cmd> 內部事件
        assert any(e["event_id"].startswith("void:") for e in store.events())
        assert replay(store.events()).items == store.items()


# ============================================================ 隨機打(固定種子)
def _random_event(rng, store, item_id, n):
    from test_transitions import canon
    it = store.get_item(item_id)
    w = World(item_id)
    w.item, w.n = it, n
    kinds = [t for t in EVENT_TYPES if t not in ("request_received",)]
    if rng.random() < 0.35 and it["state"] != "done":        # 三成多的事件是「合理地往前推一步」,否則隨機亂打很快全部掉進取消 / 完成
        import drive
        rec = World(item_id)
        rec.item, rec.n = it, n
        rec.send = lambda etype, payload, **kw: setattr(rec, "last", rec.event(etype, payload, **kw))
        try:
            drive.step(rec, n)
            return rec.last
        except (drive.Stuck, KeyError):
            pass
    t = rng.choice(kinds)
    while t == "cancel_requested" and rng.random() < 0.85 or t == "pause_requested" and rng.random() < 0.5:
        t = rng.choice(kinds)
    if t in ("receipt", "delivery_unknown", "delivery_resolved", "command_voided", "command_sending"):
        cmds = list(it["commands"]) or ["cmd:none"]
        cid = rng.choice(cmds)
        p = {"command_id": cid}
        if t == "receipt":
            p["outcome"] = rng.choice(["accepted", "failed", "rejected", "owner_closed"])
            if p["outcome"] in ("failed", "rejected"):
                p["detail"] = "x"
        if t == "delivery_resolved":
            p["outcome"] = rng.choice(["delivered", "not_delivered", "failed"])
        return w.event(t, p)
    return canon(w, t)


@pytest.mark.parametrize("seed", range(8))
def test_random_event_storm_keeps_every_invariant(tmp_path, seed):
    """隨機事件 + 隨機送出結果(成功 / 失敗 / 送達不明)+ 隨機查證。
    每一步同時檢查:核心跨欄位檢查(check_item)、**獨立的業務不變條件**(tests/invariants.py)、
    送出當下的獨立斷言(SpySender:暫停零送出、過期版本零送出、舊班零送出),最後重播一致。"""
    import invariants
    from fakes import SpySender
    from ops_core.runtime.dispatcher import resolve_unknowns
    rng = random.Random(seed)
    s = OpsStore(tmp_path / f"fuzz{seed}.db", require_trusted_source=False)
    ids = ["F1", "F2", "F3"]
    for i in ids:
        d = Drv(s, i)
        d.to_dispatched(run=f"run-{i}")
    spy = SpySender(s)
    applied, kinds_seen, states_seen = 0, set(), set()
    fresh = 0
    for n in range(300):
        for k, i0 in enumerate(ids):
            if s.get_item(i0)["state"] == "done":          # 做完的換新工作,讓整場一直有事可做
                fresh += 1
                ids[k] = f"G{seed}-{fresh}"
                Drv(s, ids[k]).to_dispatched(run=f"run-{ids[k]}")
        i = rng.choice(ids)
        ev = _random_event(rng, s, i, 100 + n)
        ev["event_id"] = ev["dedupe_key"] = f"fz{seed}-{n}"
        r = s.apply(ev)
        applied += r.outcome == "applied"
        if rng.random() < 0.3:
            ev2 = copy.deepcopy(ev)
            assert s.apply(ev2).outcome == "duplicate"
        if rng.random() < 0.3:
            spy.script = [rng.choice([("accepted", None)] * 5 + [("failed", "x"), "uncertain"]) for _ in range(3)]
            kinds_seen |= {c[2] for c in (dispatch_once(s, spy, clock, limit=3) and spy.calls)}
        if rng.random() < 0.05:
            resolve_unknowns(s, lambda c: rng.choice(["delivered", "not_delivered", "failed", None]), clock)
        for it in s.items().values():
            states_seen.add(it["state"])
            assert check_item(it) == [], (seed, n, ev["type"], it["state"])
            assert invariants.violations(it) == [], (seed, n, ev["type"], it["state"], invariants.violations(it))
            assert invariants.issued_owner_commands_are_current(it, s.commands(item_id=it["item_id"])) == [], (seed, n, ev["type"])
            held = invariants.answer_holdings(it, [e["body"] for e in s.events(it["item_id"]) if e["outcome"] == "applied"], s.commands(item_id=it["item_id"]))
            assert held == [], (seed, n, ev["type"], it["state"], held)             # 隨機事件 + 隨機送出結果:每個答案(逐卡逐 answer_ref)任何時刻都剛好在一個地方
    assert spy.violations == [], spy.violations[:3]
    assert applied > 30, "隨機事件幾乎都被擋 = 產生器壞了"
    assert len(spy.calls) > 5, "幾乎沒送出東西 = 這個種子沒測到送出器"
    assert len(states_seen) >= 8, states_seen
    r = replay(s.events())
    assert r.mismatches == [] and r.items == s.items()
    assert {c["state"] for c in s.commands()} <= {"pending", "sending", "delivered", "failed", "rejected", "unknown", "voided"}
    ids_sent = [c[0] for c in spy.calls]
    for cid in set(ids_sent):
        assert s.command(cid)["attempts"] >= ids_sent.count(cid)
    s.close()
