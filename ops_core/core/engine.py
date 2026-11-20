"""純狀態轉移核心:decide(item, event) → Decision。

純 = 同樣的 (item, event) 永遠得到同樣的結果:不讀時鐘、不讀檔、不連網、不開班、不呼叫 AI。
時間只用 event["at"],命令 id 由 event_id 推出來(cmd:<event_id>:<序號>),所以重播一定一致。

誰能動狀態:只有這裡。入口與 AI 班只能「提交事件」;事件過了身分、版本、關卡才會產生新狀態與待送命令。

結果 outcome:
  applied      轉移成功:新工作檔 + 待送命令
  history_only 過期 / 重複 / 沒有對應脈絡:事件留歷史,工作不變
  rejected     不合法:事件留歷史(含原因),工作不變
  conflict     expected_version 對不上(兩班同時回報)。不留歷史,呼叫端重讀後再交

事件處理的三個結構:
  1. resume_stack:會「蓋住」別的狀態的狀態(暫停 / 受阻 / 交接 / 等決策者 …)進入時把原狀態推進堆疊,離開時彈回,
     彈回時重新檢查(_normalize / _resume):命令已收到回執、承辦已關、等待已不存在 → 不會回到一個進不去的狀態。
  2. deferred:對應的等待還開著、但現在被別的狀態蓋住時到達的有效事件(答案 / 外部結果 / 部署核准與結果),
     排進工作檔(事件算 applied),回到那個等待狀態時自動續辦。不是「遲到歷史」——歷史事件的去重鍵已消耗,重送會被擋。
  3. bundle:驗收與部署綁「一次交件的完整成果清單 hash」(core/bundle.py),不綁最後一個檔;部署另外綁需求版本。
"""
from __future__ import annotations

import contextlib
import copy
from dataclasses import dataclass, field

from . import card_gate
from .bundle import bundle_hash
from .schema import check_event, check_item
from .states import (ACTIVE, DEFERRABLE, LATE_TOLERANT, LEDGER_FINAL, NEED_OWNER_STATES, STATES, TERMINAL, WORKING_STATES)

ITEM_SCHEMA = "ops-core.work-item/1"
ALL = frozenset(STATES)
ACTIVE_SET = frozenset(ACTIVE)
OWNER_KINDS = ("dispatch", "deliver_answer", "resume_owner")      # 送給承辦班的命令
PRE_DISPATCH = ("received", "to_interpret", "needs_clarification", "to_dispatch")


@dataclass
class Decision:
    outcome: str
    reason: str = ""
    item: dict | None = None
    commands: list = field(default_factory=list)
    void_command_ids: list = field(default_factory=list)      # 這些命令若還沒送出就作廢(已送出的留著核對)
    requeue_command_ids: list = field(default_factory=list)   # 確認沒送到:原命令 id 重新排隊

    @property
    def applied(self) -> bool:
        return self.outcome == "applied"


def _hist(reason):
    return ("history_only", reason)


def _rej(reason):
    return ("rejected", reason)


class Ctx:
    """handler 的工作區:拿到的是工作檔的副本,改完由 decide 檢查後才算數。"""

    def __init__(self, item, ev, verification_gate=None):
        self.it = copy.deepcopy(item)
        self.ev = ev
        self.p = ev["payload"]
        self.verification_gate = verification_gate
        self.commands: list = []
        self.void: list = []
        self.requeue: list = []

    @property
    def state(self):
        return self.it["state"]

    def go(self, state):
        self.it["state"] = state

    def push(self, state):
        self.it["resume_stack"].append(state)

    def pop(self):
        st = self.it["resume_stack"]
        return st.pop() if st else None

    def owner_open(self):
        o = self.it["owner"]
        return bool(o) and not o["closed"]

    def open_run(self):
        for r in reversed(self.it["runs"]):
            if r["ended_at"] is None:
                return r
        return None

    def end_run(self, result, reason=None):
        r = self.open_run()
        if r:
            r["ended_at"] = self.ev["at"]
            r["result"] = result
            r["result_reason"] = reason

    def new_command(self, kind, target, payload):
        cid = f"cmd:{self.ev['event_id']}:{len(self.commands) + 1}"
        self.commands.append({
            "schema": "ops-core.command/1", "command_id": cid, "item_id": self.it["item_id"],
            "event_id": self.ev["event_id"], "kind": kind, "target": target, "payload": payload,
            "state": "pending", "attempts": 0, "created_at": self.ev["at"], "receipt_id": None})
        o = self.it.get("owner")
        self.it["commands"][cid] = {"kind": kind, "status": "pending", "event_id": self.ev["event_id"], "target": target,
                                    "generation": o["generation"] if (o and kind in ("dispatch", "deliver_answer", "resume_owner")) else None}
        return cid

    def void_issued(self, kinds=None, answers="return"):
        """**撤銷命令的唯一入口**(第六審:全專案所有撤銷都走這裡)。
        還沒收到回執的命令一律「要求撤銷」:沒送出的(pending)由儲存層作廢,已送出的(sending)留著等結果核對。
        **撤銷之前,強制先把「還沒送出的回覆命令」帶的答案收回待轉交**(answers="return",預設);
        只有兩種情況可以明講丟棄(answers="discard"):需求改版(舊版答案本來就不套新版)與取消(終局)。
        送出中 / 送達不明的回覆保留原綁定,等結果出來再結算。"""
        if answers == "return":
            for cid, led in list(self.it["commands"].items()):
                if led["kind"] == "deliver_answer" and led["status"] == "pending" and (kinds is None or led["kind"] in kinds):
                    _return_side(self, cid, "void")
        for cid, led in self.it["commands"].items():
            if led["status"] in ("pending", "sending") and (kinds is None or led["kind"] in kinds):
                led["inflight"] = led["status"] == "sending"       # 撤銷時已經交給 sender 的(要等結果核對)vs 還沒送的(儲存層直接作廢)
                led["status"] = "cancel_requested"
                self.void.append(cid)
                if self.it["awaiting_command"] == cid:
                    self.it["awaiting_command"] = None

    def bundle_hash(self):
        b = self.it["current_bundle"]
        return b["hash"] if b else None

    def supersede(self, kind, **info):
        self.it["superseded"].append({"kind": kind, "req_version": self.it["requirement_version"],
                                      "event_id": self.ev["event_id"], **info})

    def reset_conditions(self, new_conditions=None):
        """需求或成果換版:舊證據進歷史,條件回到待驗。"""
        acc = self.it["acceptance"]
        acc.setdefault("history", []).append({
            "contract_version": acc["contract_version"], "req_version": self.it["requirement_version"],
            "event_id": self.ev["event_id"], "conditions": copy.deepcopy(acc["conditions"])})
        src = new_conditions if new_conditions is not None else acc["conditions"]
        acc["conditions"] = [_fresh_cond(c, self.it["requirement_version"]) for c in src]

    @contextlib.contextmanager
    def as_event(self, d):
        """重放暫存事件時,暫時把它當成目前的事件(命令 id、時間都由它推)。"""
        saved = self.ev, self.p
        self.ev = {"event_id": d["event_id"], "at": d["at"], "source": d["source"], "type": d["type"], "payload": d["payload"]}
        self.p = d["payload"]
        try:
            yield
        finally:
            self.ev, self.p = saved


def _continue_run(c, reason):
    """原班續辦 = 同一個承辦、同一個世代,但開一筆新的執行紀錄(每次退修的投入與結果各自留下)。回傳新 run_id。"""
    it = c.it
    o = it["owner"]
    prev = next(r for r in it["runs"] if r["run_id"] == o["run_id"])
    base = prev["run_id"].split("#")[0]
    k = sum(1 for r in it["runs"] if r["run_id"].split("#")[0] == base)
    c.end_run("superseded", reason)
    new = {**prev, "run_id": f"{base}#{k}", "requirement_version": it["requirement_version"], "started_at": c.ev["at"],
           "ended_at": None, "result": None, "result_reason": None}
    if "extensions" in prev:                # 擴充欄位是「那一次執行」的資料,新的一筆執行從空的開始
        new["extensions"] = {}
    it["runs"].append(new)
    o["run_id"] = new["run_id"]
    return new["run_id"]


def _fresh_cond(c, req_version):
    return {"id": c["id"], "required": bool(c["required"]), "validator": c.get("validator"),
            "description": c.get("description"), "status": "pending", "evidence": None,
            "bundle_hash": None, "req_version": req_version}


# ============================================================ 建立
def _create(ev):
    p = ev["payload"]
    it = {
        "schema": ITEM_SCHEMA, "item_id": ev["item_id"], "project": p["project"], "line": p.get("line"),
        "parent_id": p.get("parent_id"), "goal": p["goal"], "state": "received", "version": 1,
        "requirement_version": 1,
        "requirements": [{"version": 1, "text_ref": p["text_ref"], "source_event": ev["event_id"], "at": ev["at"]}],
        "created_at": ev["at"], "updated_at": ev["at"], "owner": None, "runs": [],
        "acceptance": {"contract_version": 1, "conditions": []}, "artifacts": [], "current_bundle": None,
        "commands": {}, "superseded": [], "waiting": None, "more_cards": [], "side_cards": [], "unsent_answers": [], "blocker": None, "handoff": None, "deploy": None,
        "requires_deploy": False, "resume_stack": [], "deferred": [], "unknown": None, "awaiting_command": None,
        "decision_source": None, "routing_hint": None, "answers": [], "reminders": 0,
        "policy": {"card_gate": (p.get("policy") or {}).get("card_gate") is True},       # 開卡門檻:入口層建新工作時設 True(core/card_gate.py);預設關,舊資料與影子匯入照舊
        "last_event_id": ev["event_id"],
    }
    if "projection_evidence_sha256" in p:
        evidence_hash = p["projection_evidence_sha256"]
        if not isinstance(evidence_hash, str) or len(evidence_hash) != 64 or any(c not in "0123456789abcdef" for c in evidence_hash):
            return Decision("rejected", "invalid_projection_evidence")
        it["projection_evidence_sha256"] = evidence_hash
    for key in ('audit_required', 'audit_gate'):
        if key in (p.get('policy') or {}):
            it['policy'][key] = p['policy'][key]
    bad = check_item(it)
    if bad:
        return Decision("rejected", "invariant_violation: " + "; ".join(bad))
    return Decision("applied", "created", it)


# ============================================================ handlers
HANDLERS: dict = {}
LEGAL: dict = {}


def on(etype, states=ALL):
    def deco(fn):
        HANDLERS[etype] = fn
        LEGAL[etype] = frozenset(states)
        return fn
    return deco


# ---------- 蓋住 / 彈回 ----------
def _begin_handoff(c, reason, push_state=None, handoff_id=None, pending_answer=None):
    it = c.it
    if it.get("unsent_answers") and not pending_answer:       # 承辦關了時答完的卡:答案進交接包
        pending_answer = ",".join(a["answer_ref"] for a in it["unsent_answers"])
        it["unsent_answers"] = []
    c.void_issued(OWNER_KINDS)                    # 換班前還沒送出的舊命令一律失效(新班靠交接包接手)
    if push_state is not None:
        c.push(push_state)
    it["handoff"] = {"handoff_id": handoff_id or f"ho:{c.ev['event_id']}", "reason": reason,
                     "req_version": it["requirement_version"], "package_hash": None,
                     "pending_answer": pending_answer, "requested_event": c.ev["event_id"]}
    c.go("needs_handoff")


def _normalize(c, st):
    """彈回的目標狀態可能已經過時(命令在被遮住期間已經有結果了)。**依帳本結算**,不看表層:回傳真正該去的狀態;
    若這裡已經自己轉移了(命令失敗 / 承辦已關 / 要重新查證)就回傳 None。"""
    it = c.it
    if st not in ("awaiting_ack", "needs_revision"):
        return st
    cid = it["awaiting_command"]
    led = it["commands"].get(cid) if cid else None
    if led is None:
        it["awaiting_command"] = None
        return "running" if st == "awaiting_ack" else "needs_revision"
    status = led["status"]
    if status in ("failed", "rejected", "not_delivered", "voided", "cancel_requested"):
        out = "owner_closed" if it["owner"] and it["owner"]["closed"] else "failed"
        _settle(c, led["kind"], st, out, cid)
        return None
    if status == "unknown":
        it["unknown"] = {"command_id": cid, "from_state": st}
        c.go("delivery_unknown")
        return None
    if status in ("pending", "sending"):
        return st
    it["awaiting_command"] = None                     # delivered
    return "running" if st == "awaiting_ack" else "needs_revision"


def _resume(c, default="running"):
    """離開一個「蓋住別人」的狀態:彈回原狀態,重新檢查承辦與命令,再續辦暫存的有效事件。"""
    st = c.pop() or default
    st = _normalize(c, st)
    if st is None:
        return
    if st in NEED_OWNER_STATES and not c.owner_open():
        _begin_handoff(c, "owner_closed", push_state="needs_revision" if st == "needs_revision" else "running")
        return
    c.go(st)
    _replay_deferred(c)
    _flush_unsent(c)                          # 離開蓋住的狀態、承辦活著:待轉交答案補送


def _settle(c, kind, base_state, outcome, cid=None):
    """命令的結果落到工作狀態。outcome: delivered / failed / owner_closed。"""
    it = c.it
    it["awaiting_command"] = None
    if outcome == "delivered":
        target = "running" if base_state == "awaiting_ack" else base_state
        if target in NEED_OWNER_STATES and not c.owner_open():     # 回執成功,但承辦其實已關
            if kind == "dispatch":
                c.end_run("owner_closed", "dispatch_owner_closed")
                c.go("to_dispatch")
            else:
                _begin_handoff(c, "owner_closed", push_state=target)
            return
        c.go(target)
        _flush_unsent(c)
        return
    if outcome == "owner_closed" and it["owner"]:
        it["owner"]["closed"] = True
        c.void_issued(OWNER_KINDS)
    if kind == "dispatch":
        c.end_run("failed" if outcome == "failed" else "owner_closed", f"dispatch_{outcome}")
        c.go("to_dispatch")
    elif kind == "deliver_answer":
        if cid:                                  # 這個命令帶的答案沒送到:退回待轉交(交接包或下一個承辦接手),不能跟著命令消失
            _return_side(c, cid, outcome)
        if outcome == "failed":
            c.push("running")
            it["escalation"] = {"reason": "answer_delivery_failed", "event_id": c.ev["event_id"]}
            c.go("needs_architect")
        else:
            _begin_handoff(c, "owner_closed", push_state="running")
    else:  # resume_owner 等
        _begin_handoff(c, "owner_closed" if outcome == "owner_closed" else "resume_failed", push_state="needs_revision")


def _replay_deferred(c):
    """回到某個等待狀態後,把先前暫存、屬於這個狀態的有效事件接著辦。辦完狀態變了就換下一輪。"""
    it = c.it
    progressed = True
    while progressed and it["deferred"]:
        progressed = False
        for d in list(it["deferred"]):
            if c.state in DEFERRABLE[d["type"]]:
                it["deferred"].remove(d)
                with c.as_event(d):
                    bad = _VALIDATE[d["type"]](c)
                    if bad:
                        it.setdefault("deferred_dropped", []).append({"event_id": d["event_id"], "type": d["type"], "reason": bad[1]})
                    else:
                        _APPLY[d["type"]](c)
                progressed = True
                break


# ---------- 簡單階段 ----------
@on("intake_validated", {"received"})
def _h_intake(c):
    c.go("to_interpret")


@on("interpreted", {"to_interpret"})
def _h_interpreted(c):
    acc = c.p.get("acceptance")
    if acc is not None:
        c.it["acceptance"]["conditions"] = [_fresh_cond(x, c.it["requirement_version"]) for x in acc]
    if not any(x["required"] for x in c.it["acceptance"]["conditions"]):
        return _rej("missing_acceptance")
    c.it["requires_deploy"] = bool(c.p.get("requires_deploy", c.it.get("requires_deploy", False)))
    c.it["plan"] = c.p["plan"]
    c.go("to_dispatch")


@on("clarification_needed", {"to_interpret"})
def _h_clar_needed(c):
    c.it["clarification"] = {"questions": c.p["questions"]}
    c.go("needs_clarification")


@on("clarification_provided", {"needs_clarification"})
def _h_clar_provided(c):
    c.it["clarification"] = None
    c.go("to_interpret")


@on("dispatched", {"to_dispatch"})
def _h_dispatched(c):
    p = c.p
    gen = (c.it["owner"]["generation"] if c.it["owner"] else 0) + 1
    if any(r["run_id"] == p["run_id"] for r in c.it["runs"]):
        return _rej("run_id_reused")
    c.it["runs"].append({
        "schema": "ops-core.run/1", "run_id": p["run_id"], "owner_session": p["owner_session"], "generation": gen,
        "requirement_version": c.it["requirement_version"], "input_hash": p["input_hash"],
        "config_hash": p["config_hash"], "started_at": c.ev["at"], "ended_at": None, "result": None,
        "result_reason": None})
    c.it["owner"] = {"session": p["owner_session"], "generation": gen, "closed": False, "run_id": p["run_id"]}
    cid = c.new_command("dispatch", p["owner_session"], {
        "run_id": p["run_id"], "req_version": c.it["requirement_version"], "input_hash": p["input_hash"],
        "config_hash": p["config_hash"]})
    c.it["awaiting_command"] = cid
    c.go("awaiting_ack")


def _side_sent(it, cid) -> list:
    """某個非阻擋回覆命令所帶的答案(從 answers 反推,只留還屬於目前需求版本的)。"""
    out = []
    for a in it["answers"]:
        if a.get("command_id") == cid and a["req_version"] == it["requirement_version"]:
            out.append({"card_id": a["card_id"], "answer_ref": a["answer_ref"], "req_version": a["req_version"],
                        "card_generation": a.get("owner_generation")})
    return out


def _return_side(c, cid, why):
    """這個回覆命令不再有效(失敗 / 換班 / 沒送到又換了承辦):答案退回「待轉交」,由現任或下一任承辦接收後補送。"""
    it = c.it
    sent = _side_sent(it, cid)
    for a in it["answers"]:
        if a.get("command_id") == cid:
            a["command_id"] = None
    pending = {u["card_id"] for u in it.get("unsent_answers") or []}
    it.setdefault("unsent_answers", []).extend(x for x in sent if x["card_id"] not in pending)
    return sent


def _flush_unsent(c):
    """待轉交答案 → 補送給**現任**承辦(各自一個回覆命令,綁世代 / 版本)。交接進行中、終局、承辦已關都不送(留著等下一個承辦)。"""
    it = c.it
    if not it.get("unsent_answers") or it["handoff"] or c.state in TERMINAL or not c.owner_open():
        return
    for sent in it["unsent_answers"]:
        cid = c.new_command("deliver_answer", it["owner"]["session"], {**sent, "run_id": it["owner"]["run_id"], "blocking": False})
        it["commands"][cid].update(side=True, target=it["owner"]["session"], generation=it["owner"]["generation"],
                                   req_version=it["requirement_version"])
        for a in it["answers"]:
            if a["card_id"] == sent["card_id"] and a.get("command_id") is None:
                a["command_id"] = cid
    it["unsent_answers"] = []


def _side_failed(c, cid, led, kind_of_failure):
    """非阻擋回覆送失敗 / 被拒:不停工,答案退回待轉交,並留 escalation 讓架構班看見。"""
    sent = _return_side(c, cid, kind_of_failure)
    if sent:
        c.it["escalation"] = {"reason": f"side_answer_{kind_of_failure}", "event_id": c.ev["event_id"], "cards": [x["card_id"] for x in sent]}


# ---------- 命令結果:唯一的結算入口----------
_RESULT_LEDGER = {"delivered": "delivered", "failed": "failed", "rejected": "rejected", "owner_closed": "failed"}


def _wait_base(c, cid):
    """這個命令如果就是工作在等的那一個(awaiting_command),回傳它「被遮住的等待脈絡」:
    (base_state, surface)。base_state ∈ awaiting_ack / needs_revision;surface=True 表示表面狀態就是那個等待
    (awaiting_ack / needs_revision / delivery_unknown),False 表示被別的狀態蓋住(暫停 / 受阻…,脈絡在 resume_stack 裡)。"""
    it = c.it
    if it["awaiting_command"] != cid:
        return None, False
    u = it["unknown"]
    if c.state == "delivery_unknown" and u and u["command_id"] == cid:
        return u["from_state"], True
    if c.state in ("awaiting_ack", "needs_revision"):
        return c.state, True
    for st in reversed(it["resume_stack"]):
        if st in ("awaiting_ack", "needs_revision"):
            return st, False
    return None, False


def _result(c, cid, outcome):
    """所有命令結果(正式回執、查證結果)走這一個函式。outcome: delivered / failed / rejected / owner_closed / not_delivered。
    依命令的種類與「被遮住的等待脈絡」結算,**不看表層狀態**:
      · 終局 → 只核對(不重排、不轉交、不補送);
      · 非阻擋回覆 → _result_side;
      · 工作在等的命令 → 表層就是那個等待時立刻結算;被暫停 / 受阻等蓋住時只記帳本(not_delivered 同命令 id 重排),彈回時 _normalize 照帳本結算;
      · 其他(過期 / 已被取代)→ 只記帳本,但回覆命令帶的答案一律退回待轉交,不能消失。"""
    it, led = c.it, c.it["commands"][cid]
    kind = led["kind"]
    base, surface = _wait_base(c, cid)
    u = it["unknown"]
    if u and u["command_id"] == cid:
        it["unknown"] = None
    if c.state in TERMINAL:
        led["status"] = "not_delivered" if outcome == "not_delivered" else _RESULT_LEDGER[outcome]
        if outcome == "not_delivered":
            c.void.append(cid)
        return
    o = it["owner"]
    # 只有「命令發給的就是現任承辦(同班、同世代)」時,owner_closed 才代表現任關了;舊班的收據只結算舊命令(第五審 P1①)
    current_target = o is not None and led.get("target") == o["session"] and led.get("generation") == o["generation"]
    gone = outcome == "owner_closed" and current_target and kind in OWNER_KINDS and not o["closed"]
    if outcome == "owner_closed" and not gone:
        led["status"] = "failed"
    if gone:
        led["status"] = "failed"
    if led.get("side"):
        _result_side(c, cid, led, outcome)
        if gone:
            _owner_gone(c)                              # 答案先退回待轉交,再轉交接(交接包會帶走)
        elif outcome == "owner_closed":
            _flush_unsent(c)                            # 舊班命令回 owner_closed:答案退回後補送給現任(不關現任)
        return
    if base is None:                                    # 不是工作現在在等的命令
        led["status"] = "not_delivered" if outcome == "not_delivered" else _RESULT_LEDGER[outcome]
        if outcome == "not_delivered":
            c.void.append(cid)
        if kind == "deliver_answer":
            moved = (not o) or o["session"] != led.get("target") or o["generation"] != led.get("generation") or bool(it["handoff"])
            if outcome != "delivered" or moved:     # 沒送到 → 退回待轉交;送到的是舊承辦(換班 / 交接中)→ 轉交一份給現任(舊承辦的包可能早就封好)
                _return_side(c, cid, outcome if outcome != "delivered" else "delivered_to_previous_owner")
                if outcome == "delivered":
                    led["forwarded"] = True
                if not gone:
                    _flush_unsent(c)
        if gone:
            _owner_gone(c)
        return
    if gone:                                            # 工作在等這個命令:只標記關閉;表層等待由 _settle 結算,被蓋住的由 _normalize 結算
        it["owner"]["closed"] = True
        c.void_issued(OWNER_KINDS)
    res = "delivered" if outcome == "delivered" else ("owner_closed" if outcome == "owner_closed" else "failed")
    if outcome == "not_delivered":
        if c.owner_open():                              # 同命令 id 重排(被暫停遮住時也一樣:暫停中儲存層不送,恢復後才送)
            led["status"] = "pending"
            it["awaiting_command"] = cid
            c.requeue.append(cid)
            if surface:
                c.go(base)
        else:                                           # 承辦已關:不重排給關掉的班
            led["status"] = "not_delivered"
            c.void.append(cid)
            if surface:
                it["awaiting_command"] = None
                _settle(c, kind, base, "owner_closed", cid)
        return
    led["status"] = _RESULT_LEDGER[outcome]
    if surface:
        _settle(c, kind, base, res, cid)


def _result_side(c, cid, led, out):
    """非阻擋回覆命令的結果。換班 / 交接中 / 世代變了 = moved;需求版本變了的答案不補送(_return_side 會濾掉)。"""
    it = c.it
    o = it["owner"]
    moved = (not o) or o["session"] != led.get("target") or o["generation"] != led.get("generation") or bool(it["handoff"])
    if out == "delivered":
        led["status"] = "delivered"
        if moved:                           # 送到的是舊承辦:新承辦不一定知道(舊承辦的包可能早就封好)→ 轉交一份給現任
            led["forwarded"] = True
            _return_side(c, cid, "delivered_to_previous_owner")
            _flush_unsent(c)
    elif out in ("failed", "rejected", "owner_closed"):
        led["status"] = "rejected" if out == "rejected" else "failed"
        if out == "owner_closed":           # 承辦已關:答案進交接包 / 待轉交
            _return_side(c, cid, "owner_closed")
        else:
            _side_failed(c, cid, led, out)
    else:                                   # not_delivered
        if not moved and c.owner_open() and led.get("req_version") == it["requirement_version"]:
            led["status"] = "pending"       # 同承辦 / 同世代 / 同版本 → 同一個命令 id 重排
            c.requeue.append(cid)
        else:
            led["status"] = "not_delivered"
            c.void.append(cid)
            _return_side(c, cid, "not_delivered")
            _flush_unsent(c)


# ---------- 回執與送達不明 ----------
@on("command_sending")
def _h_command_sending(c):
    led = c.it["commands"].get(c.p["command_id"])
    if led is None:
        return _rej("unknown_command")
    if led["status"] != "pending":
        return _hist("not_pending")
    led["status"] = "sending"


@on("receipt")
def _h_receipt(c):
    cid, out = c.p["command_id"], c.p["outcome"]
    led = c.it["commands"].get(cid)
    if led is None:
        return _rej("unknown_command")
    if led["status"] in LEDGER_FINAL:
        return _hist("receipt_already_recorded")
    led["receipt_event"] = c.ev["event_id"]
    _result(c, cid, "delivered" if out == "accepted" else out)


@on("delivery_unknown")
def _h_delivery_unknown(c):
    cid = c.p["command_id"]
    led = c.it["commands"].get(cid)
    if led is None:
        return _rej("unknown_command")
    if led["status"] not in ("pending", "sending", "cancel_requested"):
        return _hist("not_in_flight")
    prev = led["status"]
    base, surface = _wait_base(c, cid)
    led["status"] = "unknown"
    if surface and prev in ("pending", "sending") and c.state in ("awaiting_ack", "needs_revision"):
        c.it["unknown"] = {"command_id": cid, "from_state": c.state}
        c.go("delivery_unknown")
    # 被暫停 / 取消 / 受阻…蓋住時:只在帳本標記送達不明,等核對;彈回時 _normalize 會接著處理


@on("delivery_resolved")
def _h_delivery_resolved(c):
    cid, out = c.p["command_id"], c.p["outcome"]
    led = c.it["commands"].get(cid)
    if led is None:
        return _rej("unknown_command")
    if led["status"] != "unknown":
        return _hist("not_unknown")
    _result(c, cid, out)


# ---------- 交件 / 卡 / 答案 ----------
@on("work_delivered", {"running", "needs_revision", "awaiting_ack"})
def _h_delivered(c):
    p, it = c.p, c.it
    if p["req_version"] < it["requirement_version"]:
        return _hist("stale_version")
    if p["req_version"] > it["requirement_version"]:
        return _rej("future_version")
    o = it["owner"]
    if not o or p["run_id"] != o["run_id"] or c.ev["source"]["id"] != o["session"]:
        return _hist("not_current_owner")
    if o["closed"]:                                   # 已關閉的承辦班不再被採計(審查 ⑤)
        return _hist("owner_closed")
    if c.state == "awaiting_ack":   # 亂序:交件比接收回執先到 = 隱含已接收
        led = it["commands"].get(it["awaiting_command"] or "")
        if led:
            led["status"] = "delivered"
            led["receipt_event"] = c.ev["event_id"]
        it["awaiting_command"] = None
    bh = bundle_hash(p["artifacts"])
    for a in p["artifacts"]:
        it["artifacts"].append({**a, "run_id": p["run_id"], "req_version": p["req_version"], "event_id": c.ev["event_id"],
                                "bundle_hash": bh})
    it["current_bundle"] = {"hash": bh, "event_id": c.ev["event_id"], "req_version": p["req_version"], "run_id": p["run_id"],
                            "artifacts": [{"path": a["path"], "type": a["type"], "hash": a["hash"]} for a in p["artifacts"]]}
    if it["deploy"] and it["deploy"]["bundle_hash"] != bh:      # 成果換了,舊的部署紀錄不能拿來結案
        c.supersede("deploy", ticket_id=it["deploy"]["ticket_id"], why="new_bundle")
        it["deploy"] = None
    for k in open_cards(it):                              # 成果換版:綁舊成果的卡標失效(答案本來就會被擋成 stale_answer)
        if k.get("bundle_hash") and k["bundle_hash"] != bh and not k.get("stale"):
            k["stale"] = True
            c.supersede("card", card_id=k["card_id"], why="new_bundle")
    c.end_run("delivered")
    c.reset_conditions()
    c.go("to_verify")


def blocking_cards(it) -> list:
    """會擋住工作的卡:主卡(waiting)+ 副卡(more_cards)。有任何一張開著,工作就停在「等決策者」。"""
    w = it.get("waiting")
    main = [w] if (w and w.get("kind") == "owner") else []
    return main + list(it.get("more_cards") or [])


def open_cards(it) -> list:
    """目前開著的決定卡 = 阻擋的卡 + 非阻擋的卡(side_cards:不停工,答案另外送)。
    每張卡綁:需求版本、成果版本、承辦世代(提卡時的承辦)、回覆命令(答了之後由哪個命令送回承辦,記在 answers[].command_id)。"""
    return blocking_cards(it) + list(it.get("side_cards") or [])


def _gate_on(it) -> bool:
    return (it.get("policy") or {}).get("card_gate") is True


def _gate_shape(c, allowed):
    """開卡 / 卡住門檻的形狀檢查(世界檢查在儲存層 / 入口層,見 core/card_gate.py)。"""
    if not _gate_on(c.it):
        return None
    bad = card_gate.check_shape(c.p.get("gate"), allowed)
    return _rej("card_gate:" + bad) if bad else None


@on("card_raised", {"running", "needs_architect", "to_verify", "awaiting_owner"})
def _h_card(c):
    it = c.it
    r = _gate_shape(c, card_gate.CARD_REASONS)
    if r:
        return r
    if c.p["req_version"] != it["requirement_version"]:
        return _rej("stale_card_version")
    cur_bundle = c.bundle_hash()
    if c.p.get("bundle_hash") and c.p["bundle_hash"] != cur_bundle:
        return _rej("stale_card_bundle")
    if any(k["card_id"] == c.p["card_id"] for k in open_cards(it)):
        return _rej("duplicate_card")
    o = it.get("owner")
    blocking = c.p.get("blocking", True) is not False
    card = {"kind": "owner", "card_id": c.p["card_id"], "req_version": c.p["req_version"],
            "bundle_hash": c.p.get("bundle_hash") or cur_bundle, "raised_in": c.state, "blocking": blocking,
            "owner_session": o["session"] if o else None, "owner_generation": o["generation"] if o else None,
            "raised_by": dict(c.ev["source"]), "relayed_by": c.p.get("relayed_by"),                    # 誰提的、誰轉的(答卡時記『該不該問』用)
            "gate_reason": (c.p.get("gate") or {}).get("reason") if isinstance(c.p.get("gate"), dict) else None}
    if not blocking:                          # 非阻擋的卡:工作照做,答案另外送
        it.setdefault("side_cards", []).append(card)
        return
    if c.state == "awaiting_owner":          # 已經在等決策者:這張卡並行加進來,不重複蓋住狀態
        it.setdefault("more_cards", []).append(card)
        return
    it["waiting"] = card
    c.push(c.state)
    c.go("awaiting_owner")


# ---------- 可暫存的有效事件:驗證 + 套用 ----------
def _v_answer(c):
    p, it = c.p, c.it
    if p["verified"] is not True:
        return _rej("unverified_answer")
    cards = open_cards(it)
    if not cards:
        return _hist("no_open_card")
    card = next((k for k in cards if k["card_id"] == p["card_id"]), None)
    if card is None:
        return _hist("stale_answer")
    if p["req_version"] != it["requirement_version"] or p["req_version"] != card["req_version"]:
        return _hist("stale_answer")
    if card.get("bundle_hash") and card["bundle_hash"] != c.bundle_hash():      # 成果已換版:舊卡的答案不套到新成果
        return _hist("stale_answer")
    return None


def _is_side_answer(c) -> bool:
    return any(k["card_id"] == c.p["card_id"] for k in (c.it.get("side_cards") or []))


def _record_answer(c, card):
    p, it = c.p, c.it
    it["answers"].append({"card_id": p["card_id"], "answer_ref": p["answer_ref"], "event_id": c.ev["event_id"],
                          "req_version": p["req_version"], "owner_generation": card.get("owner_generation"), "command_id": None,
                          # 決策者 答卡時記『這題該不該問』,記到提問的人與轉卡的架構班名下(進日常即評測)
                          "should_ask": p.get("should_ask"), "asker": card.get("raised_by"), "relayed_by": card.get("relayed_by"),
                          "gate_reason": card.get("gate_reason")})
    return {"card_id": p["card_id"], "answer_ref": p["answer_ref"], "req_version": p["req_version"],
            "card_generation": card.get("owner_generation")}


def _a_answer_side(c):
    """非阻擋卡的答案:不動工作狀態;承辦還在 → 另開一個回覆命令送回去(帳本記著,失敗 / 送達不明由核對處理);承辦已關 → 進交接包。"""
    it, p = c.it, c.p
    card = next(k for k in it["side_cards"] if k["card_id"] == p["card_id"])
    it["side_cards"] = [k for k in it["side_cards"] if k["card_id"] != p["card_id"]]
    sent = _record_answer(c, card)
    if c.owner_open() and not it["handoff"]:               # 交接進行中(包封好了、原班還沒關)也不能送給舊班:先存「待轉交答案」
        cid = c.new_command("deliver_answer", it["owner"]["session"], {**sent, "run_id": it["owner"]["run_id"], "blocking": False})
        it["answers"][-1]["command_id"] = cid
        it["commands"][cid].update(side=True, target=it["owner"]["session"], generation=it["owner"]["generation"],
                                   req_version=it["requirement_version"])
    else:
        it.setdefault("unsent_answers", []).append(sent)


def _a_answer(c):
    p, it = c.p, c.it
    if _is_side_answer(c):
        return _a_answer_side(c)
    card = next(k for k in blocking_cards(it) if k["card_id"] == p["card_id"])
    sent_one = _record_answer(c, card)
    it.setdefault("unsent_answers", []).append(sent_one)
    rest = [k for k in blocking_cards(it) if k["card_id"] != p["card_id"]]
    it["waiting"] = rest[0] if rest else None
    it["more_cards"] = rest[1:]
    if rest:                                 # 還有別張阻擋的卡開著:留在等決策者,答案先存著,最後一張答完一起交給承辦
        return
    sent = list(it.get("unsent_answers") or [])
    it["unsent_answers"] = []
    origin = c.pop()
    if origin == "needs_architect":          # 架構班問的卡:答案回到架構班手上,由它處置
        refs = {a["answer_ref"] for a in sent}
        for a in it["answers"]:              # 記下「交給了架構班」,答案才有明確的去處(可追、不算遺失)
            if a["answer_ref"] in refs and a.get("command_id") is None and not a.get("delivered_via"):
                a["delivered_via"] = "architect"
        c.go("needs_architect")
        return
    if c.owner_open():                       # 答案先回原班;不看路由提示
        cid = c.new_command("deliver_answer", it["owner"]["session"], {
            "card_id": p["card_id"], "answer_ref": p["answer_ref"], "req_version": p["req_version"],
            "run_id": it["owner"]["run_id"], **({"answers": sent} if len(sent) > 1 else {})})
        it["commands"][cid].update(target=it["owner"]["session"], generation=it["owner"]["generation"], req_version=it["requirement_version"])
        ids = {a["card_id"] for a in sent}
        for a in it["answers"]:
            if a["card_id"] in ids and a.get("command_id") is None:
                a["command_id"] = cid
        it["awaiting_command"] = cid
        c.go("awaiting_ack")
    else:                                    # 原班已關:答案收進交接包,交新班
        _begin_handoff(c, "owner_closed", push_state="running", pending_answer=",".join(a["answer_ref"] for a in sent))


def _v_external(c):
    w = c.it["waiting"]
    if not w or w.get("kind") != "external":
        return _hist("no_open_wait")
    if c.p["step"] != w["step"]:
        return _hist("stale_step")
    return None


def _a_external(c):
    w = c.it["waiting"]
    c.it["waiting"] = None
    if c.p["result"] == "ok":
        _resume(c)
    else:
        c.it["escalation"] = {"reason": f"external_failed:{w['step']}", "event_id": c.ev["event_id"]}
        c.go("needs_architect")


def _v_dep(c, need_approved=False, need_unapproved=False):
    d = c.it["deploy"]
    if not d:
        return _hist("no_open_deploy")
    if c.p["ticket_id"] != d["ticket_id"]:
        return _rej("ticket_mismatch") if not need_approved else _hist("stale_ticket")
    if d["completed"] or d["failed"]:
        return _hist("deploy_already_settled")
    if need_unapproved and d["approved"]:
        return _hist("already_approved")
    return None


def _v_dep_approve(c):
    return _v_dep(c, need_unapproved=True)


def _v_dep_result(c):
    bad = _v_dep(c, need_approved=True)
    if bad:
        return bad
    d = c.it["deploy"]
    if c.p["bundle_hash"] != d["bundle_hash"]:
        return _hist("stale_ticket")
    if not d["approved"]:
        return _hist("not_approved")
    return None


def _a_dep_approved(c):
    c.it["deploy"]["approved"] = True
    c.it["deploy"]["approval_source"] = c.p["approval_source"]
    c.go("awaiting_deploy_result")


def _a_dep_rejected(c):
    c.supersede("deploy", ticket_id=c.p["ticket_id"], why="rejected")
    c.it["deploy"] = None
    c.it["escalation"] = {"reason": "deploy_rejected", "event_id": c.ev["event_id"]}
    c.go("needs_architect")


def _a_dep_result(c):
    d = c.it["deploy"]
    if c.p["success"]:
        d["completed"] = True
        c.reset_conditions()     # 部署只解除等待;需求要在部署後重驗
        _resume(c)
    else:
        d["failed"] = True
        c.it["escalation"] = {"reason": "deploy_failed", "event_id": c.ev["event_id"]}
        c.go("needs_architect")


_VALIDATE = {"answer_received": _v_answer, "external_verified": _v_external, "deploy_approved": _v_dep_approve,
             "deploy_rejected": _v_dep_approve, "deploy_result": _v_dep_result}
_APPLY = {"answer_received": _a_answer, "external_verified": _a_external, "deploy_approved": _a_dep_approved,
          "deploy_rejected": _a_dep_rejected, "deploy_result": _a_dep_result}


def _deferrable(etype):
    native = DEFERRABLE[etype]

    def handler(c):
        bad = _VALIDATE[etype](c)
        if bad:
            return bad
        if etype == "answer_received" and _is_side_answer(c):
            return _APPLY[etype](c)                 # 非阻擋卡的答案:任何狀態都直接套(不等 awaiting_owner)
        if c.state in native:
            return _APPLY[etype](c)
        if any(d["type"] == etype and d["payload"] == c.p for d in c.it["deferred"]):
            return _hist("already_deferred")
        # 有效,但這個等待現在被別的狀態蓋住:排進佇列,回到等待狀態時自動續辦
        c.it["deferred"].append({"event_id": c.ev["event_id"], "type": etype, "payload": c.p, "source": c.ev["source"], "at": c.ev["at"]})
    handler.__name__ = f"_h_{etype}"
    on(etype, ACTIVE_SET)(handler)


for _t in DEFERRABLE:
    _deferrable(_t)


@on("wait_timeout", {"awaiting_owner", "awaiting_external", "awaiting_deploy_approval", "blocked"})
def _h_timeout(c):
    c.it["reminders"] += 1      # 沉默不是核准:只提醒架構班,狀態不動
    c.new_command("remind_architect", "architect", {"item_id": c.it["item_id"], "state": c.state,
                                                    "timeout_seq": c.p["timeout_seq"]})


@on("revision_requested", {"received", "to_interpret", "needs_clarification", "to_dispatch", "awaiting_ack",
                           "running", "to_verify", "awaiting_owner", "awaiting_external", "needs_revision",
                           "awaiting_deploy_approval", "awaiting_deploy_result", "blocked", "needs_architect",
                           "needs_handoff"})
def _h_revision(c):
    it, st = c.it, c.state
    old_cid = it["awaiting_command"]
    cmd = it["commands"].get(old_cid or "")
    awaiting_dispatch = st == "awaiting_ack" and cmd is not None and cmd["kind"] == "dispatch" and cmd["status"] in ("pending", "sending")
    for k in open_cards(it):
        c.supersede("card", card_id=k["card_id"])
    it["more_cards"] = []
    it["side_cards"] = []
    it["unsent_answers"] = []
    if it["deploy"]:                       # 需求換版:不管部署做完沒有,舊部署都不能拿來結新版的案
        c.supersede("deploy", ticket_id=it["deploy"]["ticket_id"], why="revision")
        it["deploy"] = None
    if it["deferred"]:
        it.setdefault("deferred_dropped", []).extend({"event_id": d["event_id"], "type": d["type"], "reason": "revision"} for d in it["deferred"])
        it["deferred"] = []
    it["waiting"] = None
    it["blocker"] = None
    it["escalation"] = None
    c.void_issued(OWNER_KINDS, answers="discard")      # 舊版的待送命令全部失效(舊版答案不套新版,明講丟棄),不能跟新命令一起送出去(審查 ②)
    it["requirement_version"] += 1
    it["requirements"].append({"version": it["requirement_version"], "text_ref": c.p["text_ref"],
                               "source_event": c.ev["event_id"], "at": c.ev["at"]})
    it["acceptance"]["contract_version"] += 1
    c.reset_conditions(c.p.get("acceptance"))
    if st in PRE_DISPATCH:
        it["clarification"] = None
        it["resume_stack"] = []
        c.go("to_interpret")
        return
    if st == "needs_handoff":              # 交接包做舊了:作廢,重做
        it["handoff"]["req_version"] = it["requirement_version"]
        it["handoff"]["package_hash"] = None
        it["resume_stack"] = ["needs_revision"]
        return
    it["resume_stack"] = []
    if c.owner_open():                     # 原班續辦:同一個承辦、同一個世代,新的一筆執行
        prev = next(r for r in it["runs"] if r["run_id"] == it["owner"]["run_id"])
        run_id = _continue_run(c, "revision")
        if awaiting_dispatch:              # 班還沒確認收到第一份派工:新命令必須是完整的派工,不能只是「續辦」
            cid = c.new_command("dispatch", it["owner"]["session"], {
                "run_id": run_id, "req_version": it["requirement_version"], "input_hash": prev["input_hash"],
                "config_hash": prev["config_hash"], "supersedes": old_cid})
            it["awaiting_command"] = cid
            c.go("awaiting_ack")
        else:
            cid = c.new_command("resume_owner", it["owner"]["session"], {
                "run_id": run_id, "req_version": it["requirement_version"], "text_ref": c.p["text_ref"]})
            it["awaiting_command"] = cid
            c.go("needs_revision")
    else:
        _begin_handoff(c, "revision_owner_closed", push_state="needs_revision")


# ---------- 驗收 ----------
@on("verification_recorded", {"to_verify"})
def _h_ver_rec(c):
    p, it = c.p, c.it
    cond = next((x for x in it["acceptance"]["conditions"] if x["id"] == p["condition_id"]), None)
    if cond is None:
        return _rej("unknown_condition")
    if p["req_version"] != it["requirement_version"]:
        return _hist("stale_version")
    if p["bundle_hash"] != c.bundle_hash():
        return _hist("stale_artifact")
    cond.update(status=p["status"], evidence=p["evidence"], bundle_hash=p["bundle_hash"], req_version=p["req_version"])


def _deploy_current(it):
    d = it["deploy"]
    return bool(d and d["completed"] and d["req_version"] == it["requirement_version"]
                and it["current_bundle"] and d["bundle_hash"] == it["current_bundle"]["hash"])


@on("verification_concluded", {"to_verify"})
def _h_ver_concl(c):
    it = c.it
    if c.p["verdict"] == "fail":
        if not any(x["status"] == "failed" for x in it["acceptance"]["conditions"]) and not c.p.get("reason"):
            return _rej("fail_needs_failed_condition_or_reason")
        it["last_failure"] = {"reason": c.p.get("reason"), "event_id": c.ev["event_id"]}
        if c.owner_open():
            run_id = _continue_run(c, "verification_failed")
            cid = c.new_command("resume_owner", it["owner"]["session"], {
                "run_id": run_id, "req_version": it["requirement_version"],
                "failure": c.p.get("reason") or "verification_failed"})
            it["awaiting_command"] = cid
            c.go("needs_revision")
        else:
            _begin_handoff(c, "verification_failed_owner_closed", push_state="needs_revision")
        return
    req = [x for x in it["acceptance"]["conditions"] if x["required"]]
    h = c.bundle_hash()
    if not req or h is None:
        return _rej("missing_acceptance")
    for x in req:
        if x["status"] != "passed" or not x["evidence"] or x["bundle_hash"] != h or x["req_version"] != it["requirement_version"]:
            return _rej(f"missing_evidence:{x['id']}")
    # 由可信 store 接頭提供證據；最終確認事件的 override / provider / reviews 均不讀。
    if c.verification_gate is not None:
        try:
            allowed, reason = c.verification_gate(it)
        except Exception:
            return _rej('audit_gate_unavailable')
        if allowed is not True:
            return _rej('audit_gate:' + str(reason))
    elif (it.get('policy') or {}).get('audit_gate') == 'block':
        return _rej('audit_gate_unavailable')
    if it["requires_deploy"] and not _deploy_current(it):
        return _rej("deploy_not_completed")
    c.go("done")


# ---------- 外部步驟 ----------
@on("external_step_registered", {"running"})
def _h_ext_reg(c):
    c.it["waiting"] = {"kind": "external", "step": c.p["step"], "verifier": c.p["verifier"]}
    c.push("running")
    c.go("awaiting_external")


# ---------- 部署(部署≠結案)----------
@on("deploy_ticket_linked", {"to_verify"})
def _h_dep_link(c):
    if c.p["bundle_hash"] != c.bundle_hash():
        return _rej("artifact_mismatch")
    c.it["deploy"] = {"ticket_id": c.p["ticket_id"], "bundle_hash": c.p["bundle_hash"], "req_version": c.it["requirement_version"],
                      "approved": False, "completed": False, "failed": False}
    c.push(c.state)
    c.go("awaiting_deploy_approval")


# ---------- 受阻 / 架構審理 ----------
@on("blocker_reported", {"running", "awaiting_ack", "needs_revision"})
def _h_block(c):
    r = _gate_shape(c, card_gate.BLOCK_REASONS)
    if r:
        return r
    c.it["blocker"] = {"reason": c.p["reason"], "blocker_owner": c.p["blocker_owner"],
                       "unblock_condition": c.p["unblock_condition"]}
    c.push(c.state)
    c.go("blocked")


@on("blocker_cleared", {"blocked"})
def _h_unblock(c):
    c.it["blocker"] = None
    _resume(c)


@on("escalated", {"running", "needs_revision", "to_verify"})
def _h_escalate(c):
    r = _gate_shape(c, card_gate.BLOCK_REASONS)
    if r:
        return r
    c.it["escalation"] = {"reason": c.p["reason"], "event_id": c.ev["event_id"]}
    c.push(c.state)
    c.go("needs_architect")


@on("architect_disposed", {"needs_architect"})
def _h_dispose(c):
    it, nxt = c.it, c.p["next"]
    if nxt == "resume":
        if not it["resume_stack"]:
            return _rej("nothing_to_resume")
        it["escalation"] = None
        _resume(c)                       # 承辦已關就自動轉交接,不會回到已關閉的班
    elif nxt == "to_dispatch":
        c.end_run("superseded", "architect_redispatch")
        c.void_issued(OWNER_KINDS)
        it["escalation"] = None
        it["awaiting_command"] = None
        it["resume_stack"] = []
        c.go("to_dispatch")
    else:
        it["escalation"] = None
        it["resume_stack"] = []
        it["clarification"] = {"questions": [c.p.get("note") or "architect_requested_clarification"]}
        c.go("needs_clarification")


# ---------- 交接 / 原班關閉 ----------
@on("handoff_requested", {"running", "needs_revision", "awaiting_owner", "awaiting_external", "blocked",
                          "needs_architect", "awaiting_ack", "to_verify"})
def _h_handoff_req(c):
    _begin_handoff(c, c.p["reason"], push_state=c.state, handoff_id=c.p["handoff_id"])


@on("handoff_packaged", {"needs_handoff"})
def _h_handoff_pkg(c):
    h = c.it["handoff"]
    if c.p["handoff_id"] != h["handoff_id"]:
        return _rej("handoff_mismatch")
    if c.p["req_version"] != c.it["requirement_version"]:
        return _rej("stale_package")
    h["package_hash"] = c.p["package_hash"]


@on("handoff_acked", {"needs_handoff"})
def _h_handoff_ack(c):
    it, p = c.it, c.p
    h = it["handoff"]
    if p["handoff_id"] != h["handoff_id"]:
        return _rej("handoff_mismatch")
    if h["package_hash"] is None:
        return _rej("package_not_ready")
    if p["req_version"] != it["requirement_version"] or p["package_hash"] != h["package_hash"]:
        return _rej("stale_package")
    if c.ev["source"]["kind"] != "session" or c.ev["source"]["id"] != p["new_session"]:
        return _rej("ack_not_from_new_owner")
    if any(r["run_id"] == p["run_id"] for r in it["runs"]):
        return _rej("run_id_reused")
    c.end_run("handed_off", "handoff_acked")
    gen = (it["owner"]["generation"] if it["owner"] else 0) + 1
    it["runs"].append({
        "schema": "ops-core.run/1", "run_id": p["run_id"], "owner_session": p["new_session"], "generation": gen,
        "requirement_version": it["requirement_version"], "input_hash": p["package_hash"],
        "config_hash": "handoff", "started_at": c.ev["at"], "ended_at": None, "result": None, "result_reason": None})
    it["owner"] = {"session": p["new_session"], "generation": gen, "closed": False, "run_id": p["run_id"]}
    carried = {x for x in (h.get("pending_answer") or "").split(",") if x}
    for a in it["answers"]:                        # 交接包帶走的答案:記下是哪個包帶的(逐筆可追:不是遺失,也不會再送一次)
        if a["answer_ref"] in carried and a.get("command_id") is None and not a.get("delivered_via"):
            a["delivered_via"] = h["handoff_id"]
    it["handoff"] = None
    it["awaiting_command"] = None
    _resume(c)
    # 待轉交答案由 _resume 末尾補送(新承辦接手後,綁命令 / 世代)


def _owner_gone(c):
    """承辦班關了(owner_closed 事件、或命令結果告訴我們它已關):標記、撤銷還沒送出的送班命令、依表層狀態轉交接 / 重新派工。"""
    o, st = c.it["owner"], c.state
    o["closed"] = True
    c.void_issued(OWNER_KINDS)             # 對已關閉的班,還沒送出的命令一律失效
    if st in WORKING_STATES:
        c.end_run("owner_closed")
        _begin_handoff(c, "owner_closed", push_state=st)
    elif st == "awaiting_ack":             # 班還沒確認收到派工就關了:重新派工
        c.end_run("owner_closed", "dispatch_owner_closed")
        c.it["awaiting_command"] = None
        c.go("to_dispatch")
    # 其他狀態:只標記。彈回到需要承辦的狀態時(_resume)會自動轉交接


@on("owner_closed")
def _h_owner_closed(c):
    o, st = c.it["owner"], c.state
    if st in TERMINAL:
        return _hist("terminal_state")
    if not o or o["session"] != c.p["session"]:
        return _hist("not_current_owner")
    _owner_gone(c)


# ---------- 暫停 / 恢復 / 取消 ----------
@on("pause_requested", ACTIVE_SET - {"paused", "delivery_unknown"})
def _h_pause(c):
    c.push(c.state)
    c.it["decision_source"] = c.p["decision_source"]
    c.go("paused")                         # 暫停 = 凍結:儲存層不會撈出暫停中工作的待送命令


@on("resume_requested", {"paused", "cancelled"})
def _h_resume(c):
    it = c.it
    it["decision_source"] = None
    if c.state == "paused":
        _resume(c)
    else:
        it["awaiting_command"] = None
        it["resume_stack"] = []
        c.go("to_dispatch")      # 已取消的恢復:重新評估,不假裝從中斷處繼續


@on("cancel_requested", ACTIVE_SET)
def _h_cancel(c):
    it = c.it
    c.void_issued(answers="discard")       # 取消 = 終局:停新動作,在途的留著核對,答案不再需要
    it["decision_source"] = c.p["decision_source"]
    it["cancel_reason"] = c.p["reason"]
    for k in open_cards(it):
        c.supersede("card", card_id=k["card_id"])
    it["more_cards"] = []
    it["side_cards"] = []
    it["unsent_answers"] = []
    it["waiting"] = None
    it["resume_stack"] = []
    it["deferred"] = []
    c.end_run("cancelled", c.p["reason"])
    it["awaiting_command"] = None
    c.go("cancelled")


@on("routing_updated")
def _h_routing(c):
    if c.state in TERMINAL:
        return _hist("terminal_state")
    c.it["routing_hint"] = c.p["preferred_session"]       # 只是提示;不換班、不動承辦


@on("command_voided")
def _h_voided(c):
    led = c.it["commands"].get(c.p["command_id"])
    if led is None:
        return _rej("unknown_command")
    if led["status"] not in ("pending", "cancel_requested"):
        return _hist("not_voidable")
    led["status"] = "voided"
    if c.it["awaiting_command"] == c.p["command_id"]:      # 被作廢的正好是我們在等的命令(防禦用):不能留一個等不到的狀態
        c.it["awaiting_command"] = None
        if c.state == "awaiting_ack":
            c.end_run("failed", "command_voided")
            c.go("to_dispatch")
        elif c.state == "needs_revision":
            _begin_handoff(c, "resume_command_voided", push_state="needs_revision")


# ============================================================ 入口
def decide(item, event, *, verification_gate=None) -> Decision:
    errs = check_event(event)
    if errs:
        return Decision("rejected", "invalid_event: " + "; ".join(errs))
    t = event["type"]
    if item is None:
        if t != "request_received":
            return Decision("rejected", "unknown_item")
        return _create(event)
    if t == "request_received":
        return Decision("rejected", "item_exists")
    if event["item_id"] != item["item_id"]:
        return Decision("rejected", "item_mismatch")
    ev_ver = event.get("expected_version")
    if ev_ver is not None and ev_ver != item["version"]:
        return Decision("conflict", f"version_conflict: expected {ev_ver}, now {item['version']}")
    if item["state"] not in LEGAL[t]:
        if t in LATE_TOLERANT:
            return Decision("history_only", f"late_{t}@{item['state']}", item)
        return Decision("rejected", f"illegal_transition: {t}@{item['state']}", item)
    c = Ctx(item, event, verification_gate=verification_gate)
    res = HANDLERS[t](c)
    if res:
        return Decision(res[0], res[1], item)
    c.it["version"] += 1
    c.it["updated_at"] = event["at"]
    c.it["last_event_id"] = event["event_id"]
    bad = check_item(c.it)
    if bad:
        return Decision("rejected", "invariant_violation: " + "; ".join(bad), item)
    return Decision("applied", "", c.it, c.commands, c.void, c.requeue)
