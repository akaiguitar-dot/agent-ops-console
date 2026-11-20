"""測試用小工具:組事件、把工作推到指定狀態。只用純核心(ops_core.core.engine.decide),不碰資料庫。"""
from __future__ import annotations

import copy
import datetime as dt

from ops_core.core.engine import decide
from ops_core.core.states import AUTHORITY

BASE = dt.datetime(2026, 10, 24, 10, 0, 0)
PREFERENCE = ["entry", "architect", "system", "verifier", "runtime", "session"]


def stamp(n):
    return (BASE + dt.timedelta(seconds=n)).strftime("%Y-%m-%dT%H:%M:%S")


def default_source(etype, sid="S1"):
    allowed = AUTHORITY.get(etype)
    if allowed is None:
        return {"kind": "session", "id": sid}
    kind = next(k for k in PREFERENCE if k in allowed)
    return {"kind": kind, "id": sid if kind == "session" else f"{kind}-1"}


def make_event(item_id, n, etype, payload, source=None, causation_id=None, expected_version=None, event_id=None, dedupe_key=None):
    eid = event_id or f"{item_id}-e{n}"
    return {
        "schema": "ops-core.event/1", "event_id": eid, "dedupe_key": dedupe_key or eid, "type": etype,
        "item_id": item_id, "source": source or default_source(etype), "causation_id": causation_id,
        "expected_version": expected_version, "at": stamp(n), "payload": payload,
    }


class World:
    """一件工作的純核心沙盒:send() 之後如果 applied 就更新 item。"""

    def __init__(self, item_id="W1"):
        self.item_id = item_id
        self.item = None
        self.n = 0
        self.commands = []
        self.log = []

    # -- 基本 --
    def event(self, etype, payload, **kw):
        self.n += 1
        kw.setdefault("source", default_source(etype, self.owner_session()))
        return make_event(self.item_id, self.n, etype, payload, **kw)

    def send(self, etype, payload, **kw):
        ev = self.event(etype, payload, **kw)
        return self.submit(ev)

    def submit(self, ev):
        d = decide(self.item, ev)
        if d.applied:
            self.item = d.item
            self.commands += d.commands
        self.log.append((ev, d))
        return d

    def ok(self, etype, payload, **kw):
        d = self.send(etype, payload, **kw)
        assert d.applied, f"{etype} 應該成功,實際 {d.outcome}: {d.reason}"
        return d

    def clone(self):
        w = World(self.item_id)
        w.item = copy.deepcopy(self.item)
        w.n = self.n
        w.commands = copy.deepcopy(self.commands)
        return w

    # -- 讀 --
    @property
    def state(self):
        return self.item["state"] if self.item else None

    def owner_session(self):
        return self.item["owner"]["session"] if self.item and self.item["owner"] else "S1"

    def latest_hash(self):
        b = self.item["current_bundle"]
        return b["hash"] if b else "h0"

    def cmd(self, kind=None):
        cs = [c for c in self.commands if kind is None or c["kind"] == kind]
        return cs[-1] if cs else None

    @property
    def rv(self):
        return self.item["requirement_version"]

    # -- 常用動作 --
    def start(self, goal="修好中控漏回訊息"):
        return self.ok("request_received", {"goal": goal, "project": "ops-system", "text_ref": "t1"})

    def to_to_interpret(self):
        self.start()
        self.ok("intake_validated", {"text_ref": "t1"})

    def to_to_dispatch(self, requires_deploy=False):
        self.to_to_interpret()
        self.ok("interpreted", {"plan": "p", "acceptance": [{"id": "c1", "required": True}, {"id": "c2", "required": False}],
                                "requires_deploy": requires_deploy})

    def to_awaiting_ack(self, session="S1", run="run-1", requires_deploy=False):
        self.to_to_dispatch(requires_deploy)
        self.ok("dispatched", {"owner_session": session, "run_id": run, "config_hash": "cfg1", "input_hash": "in1"})

    def to_running(self, **kw):
        self.to_awaiting_ack(**kw)
        self.ack(self.cmd("dispatch")["command_id"])

    def ack(self, cid, outcome="accepted", detail=None):
        p = {"command_id": cid, "outcome": outcome}
        if outcome in ("rejected", "failed"):
            p["detail"] = detail or "x"
        return self.ok("receipt", p)

    def deliver(self, h="h1", run=None, rv=None, session=None):
        o = self.item["owner"]
        return self.send("work_delivered", {"run_id": run or o["run_id"], "req_version": rv or self.rv,
                                            "artifacts": [{"path": "out/a.txt", "type": "file", "hash": h}]},
                         source={"kind": "session", "id": session or o["session"]})

    def to_to_verify(self, **kw):
        self.to_running(**kw)
        d = self.deliver()
        assert d.applied, d.reason

    def evidence(self, ok=True):
        return {"source": "pytest", "observed_at": stamp(self.n + 1), "measurement_version": "v1", "estimate": False,
                "reason": None} if ok else {"source": None, "observed_at": None, "measurement_version": None,
                                            "estimate": False, "reason": "tool_unavailable"}

    def record(self, cid, status="passed", h=None, rv=None):
        return self.send("verification_recorded", {"condition_id": cid, "status": status,
                                                   "bundle_hash": h or self.latest_hash(), "req_version": rv or self.rv,
                                                   "evidence": self.evidence(status == "passed")})

    def verify_all(self):
        self.ok("verification_recorded", {"condition_id": "c1", "status": "passed", "bundle_hash": self.latest_hash(),
                                          "req_version": self.rv, "evidence": self.evidence()})

    def conclude(self, verdict="pass", reason=None):
        p = {"verdict": verdict}
        if reason:
            p["reason"] = reason
        return self.send("verification_concluded", p)

    def card(self, card_id="card-1"):
        return self.ok("card_raised", {"card_id": card_id, "req_version": self.rv})

    def answer(self, card_id="card-1", rv=None, verified=True):
        return self.send("answer_received", {"card_id": card_id, "req_version": rv or self.rv, "answer_ref": "ans-1",
                                             "verified": verified})

    def revise(self, ref="t2", acceptance=None):
        p = {"text_ref": ref}
        if acceptance is not None:
            p["acceptance"] = acceptance
        return self.send("revision_requested", p)

    def handoff_to(self, new_session="S2", run="run-2", hid="ho-1"):
        self.ok("handoff_requested", {"handoff_id": hid, "reason": "test"})
        self.ok("handoff_packaged", {"handoff_id": hid, "package_hash": "pk1", "req_version": self.rv})
        return self.send("handoff_acked", {"handoff_id": hid, "new_session": new_session, "run_id": run,
                                           "package_hash": "pk1", "req_version": self.rv},
                         source={"kind": "session", "id": new_session})


# ---- 一個狀態一條路 ----
def build(state):
    w = World()
    if state == "received":
        w.start()
    elif state == "to_interpret":
        w.to_to_interpret()
    elif state == "to_dispatch":
        w.to_to_dispatch()
    elif state == "needs_clarification":
        w.to_to_interpret()
        w.ok("clarification_needed", {"questions": ["哪一個?"]})
    elif state == "awaiting_ack":
        w.to_awaiting_ack()
    elif state == "running":
        w.to_running()
    elif state == "to_verify":
        w.to_to_verify()
    elif state == "done":
        w.to_to_verify()
        w.verify_all()
        w.ok("verification_concluded", {"verdict": "pass"})
    elif state == "needs_architect":
        w.to_running()
        w.ok("escalated", {"reason": "卡住"})
    elif state == "awaiting_owner":
        w.to_running()
        w.card()
    elif state == "awaiting_external":
        w.to_running()
        w.ok("external_step_registered", {"step": "colab", "verifier": "external_step_watch"})
    elif state == "needs_revision":
        w.to_to_verify()
        w.ok("verification_concluded", {"verdict": "fail", "reason": "測試不過"})
    elif state == "awaiting_deploy_approval":
        w.to_to_verify()
        w.ok("deploy_ticket_linked", {"ticket_id": "T1", "bundle_hash": w.latest_hash()})
    elif state == "awaiting_deploy_result":
        w.to_to_verify()
        w.ok("deploy_ticket_linked", {"ticket_id": "T1", "bundle_hash": w.latest_hash()})
        w.ok("deploy_approved", {"ticket_id": "T1", "approval_source": "faceid"})
    elif state == "delivery_unknown":
        w.to_awaiting_ack()
        w.ok("delivery_unknown", {"command_id": w.cmd("dispatch")["command_id"]})
    elif state == "blocked":
        w.to_running()
        w.ok("blocker_reported", {"reason": "缺金鑰", "blocker_owner": "owner", "unblock_condition": "放金鑰檔"})
    elif state == "needs_handoff":
        w.to_running()
        w.ok("handoff_requested", {"handoff_id": "ho-1", "reason": "原班不能續辦"})
    elif state == "paused":
        w.to_running()
        w.ok("pause_requested", {"decision_source": "owner:card-9"})
    elif state == "cancelled":
        w.to_running()
        w.ok("cancel_requested", {"decision_source": "owner:card-9", "reason": "不做了"})
    else:
        raise KeyError(state)
    assert w.state == state, (state, w.state)
    return w
