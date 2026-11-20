"""獨立的業務不變條件(審查建議:不要只靠 check_item())。

這裡**不 import ops_core.core.schema、不呼叫 check_item**,每條都用工作檔的原始欄位直接判斷;
核心的跨欄位檢查和這份清單漏掉同一條時,至少有一邊會是用不同寫法寫的。
"""
OVERLAY = {"paused", "blocked", "needs_architect", "awaiting_owner", "awaiting_external", "needs_handoff",
           "awaiting_deploy_approval", "awaiting_deploy_result"}
NEEDS_OPEN_OWNER = {"running", "needs_revision", "awaiting_ack"}
OWNER_KINDS = {"dispatch", "deliver_answer", "resume_owner"}
NATIVE = {"answer_received": "awaiting_owner", "external_verified": "awaiting_external",
          "deploy_approved": "awaiting_deploy_approval", "deploy_rejected": "awaiting_deploy_approval",
          "deploy_result": "awaiting_deploy_result"}


def violations(it):
    v = []
    st = it["state"]
    stack = it["resume_stack"]
    if st in OVERLAY and not stack:
        v.append(f"{st} 沒記得蓋住了誰")
    if st not in OVERLAY and stack:
        v.append(f"{st} 有殘留 resume_stack {stack}")
    o = it["owner"]
    if o and o["closed"] and st in NEEDS_OPEN_OWNER:
        v.append(f"承辦已關閉卻在 {st}")
    b = it["current_bundle"]
    d = it["deploy"]
    if d:
        if d["req_version"] != it["requirement_version"]:
            v.append("部署紀錄綁的是舊需求版本")
        if not b or d["bundle_hash"] != b["hash"]:
            v.append("部署紀錄綁的是舊成果")
    if st == "done":
        if not b:
            v.append("done 卻沒有成果")
        req = [c for c in it["acceptance"]["conditions"] if c["required"]]
        if not req:
            v.append("done 卻沒有必要條件")
        for c in req:
            ev = c["evidence"]
            if c["status"] != "passed" or not ev or ev.get("source") is None:
                v.append(f"done 但 {c['id']} 沒有通過證據")
            if b and c["bundle_hash"] != b["hash"]:
                v.append(f"done 但 {c['id']} 的證據綁的不是目前成果")
            if c["req_version"] != it["requirement_version"]:
                v.append(f"done 但 {c['id']} 的證據是舊需求版本")
        if it["requires_deploy"] and not (d and d["completed"]):
            v.append("要部署的工作沒部署就 done")
    for cid, led in it["commands"].items():
        if led["status"] == "pending" and led["kind"] in OWNER_KINDS:
            # 帳本裡仍是 issued 的送班命令,必須就是現在有效的那一個(不得留過期的)
            pass
    w = it["waiting"]
    if w and w["kind"] == "owner" and w["req_version"] != it["requirement_version"]:
        v.append("等待中的卡綁的是舊需求版本")
    more = it.get("more_cards") or []
    ids = [w["card_id"]] if (w and w["kind"] == "owner") else []
    for k in more:
        if k["req_version"] != it["requirement_version"]:
            v.append("副卡綁的是舊需求版本")
        if k["card_id"] in ids:
            v.append("同一張卡開了兩次")
        ids.append(k["card_id"])
    if more and not (w and w["kind"] == "owner"):
        v.append("有副卡卻沒有主卡")
    if st == "awaiting_owner" and not ids:
        v.append("等決策者 卻沒有任何開著的卡")
    if it.get("unsent_answers") and st not in ("awaiting_owner", "paused", "blocked", "needs_handoff", "to_dispatch", "awaiting_ack", "needs_architect") and not (it["owner"] and it["owner"]["closed"]) and not it.get("escalation") and not it.get("handoff"):
        v.append("答案存著沒交出去卻不在等決策者")
    for dfr in it["deferred"]:
        if st == NATIVE.get(dfr["type"]):
            v.append(f"暫存的 {dfr['type']} 已經在它的等待狀態卻沒被續辦")
    return v


def issued_owner_commands_are_current(it, commands):
    """commands: store.commands(item_id=…)(含 payload / target)。帳本 issued 的送班命令不得過期或指向舊班。"""
    v = []
    for c in commands:
        led = it["commands"].get(c["command_id"], {})
        if led.get("status") == "pending" and c["kind"] in OWNER_KINDS:
            rv = c["payload"].get("req_version")
            if rv is not None and rv != it["requirement_version"]:
                v.append(f"{c['command_id']} 是過期版本 v{rv} 卻仍是有效命令")
            if not it["owner"] or c["target"] != it["owner"]["session"]:
                v.append(f"{c['command_id']} 指向舊班卻仍是有效命令")
            elif it["owner"]["closed"]:
                v.append(f"{c['command_id']} 指向已關閉的承辦卻仍是有效命令")
    return v


def _carried(cmd):
    """命令 payload 帶的 (card_id, answer_ref):批次命令有 answers 清單,單筆就是頂層欄位。"""
    p = cmd.get("payload") or {}
    if p.get("answers"):
        return {(a["card_id"], a["answer_ref"]) for a in p["answers"]}
    if p.get("card_id") and p.get("answer_ref"):
        return {(p["card_id"], p["answer_ref"])}
    return set()


def answer_holdings(it, events, commands):
    """逐卡、逐 answer_ref 的答案守恆。

    **預期清單從「答案事件」建立**(events:已被核心套用的事件;不看工作檔的 answers,所以刪光 / 改寫 answers 也抓得到):
    目前需求版本、已驗證、已套用的 answer_received → (card_id, answer_ref)。工作已終局就不查。
    每一個預期的答案**剛好出現在一個地方**,地方有五種:
      a 交接包 pending_answer 帶著這個 answer_ref;
      b 待轉交 unsent_answers 有 (card, ref);
      c 一個還活著(pending / sending / unknown / 撤銷中)或已送到且沒被轉交過的命令,
        而且 **命令 payload 真的帶著這個 (card, ref)、answers 紀錄也綁在這個命令上**(錯綁、少帶都不算);
      d 已由交接包帶走(answers 紀錄有 delivered_via);
      e 工作在等的命令已有失敗結果、但被暫停 / 受阻蓋住,等彈回時結算(命令 payload 帶著它)。
    0 個 = 答案遺失;2 個以上 = 重複(會被送兩次)。commands:這個工作發過的全部命令(含 payload)。"""
    if it["state"] in ("done", "cancelled"):
        return []
    rv = it["requirement_version"]
    expected = []
    for e in events:
        if e["type"] == "answer_received" and e["payload"].get("verified") is True and e["payload"]["req_version"] == rv:
            key = (e["payload"]["card_id"], e["payload"]["answer_ref"])
            if key not in expected:
                expected.append(key)
    pend = [x for x in ((it["handoff"] or {}).get("pending_answer") or "").split(",") if x]
    from collections import Counter
    unsent = Counter((u["card_id"], u["answer_ref"]) for u in it.get("unsent_answers") or [])      # 保留重複次數(同一個答案放兩次要抓到)
    deferred = Counter((d["payload"]["card_id"], d["payload"]["answer_ref"]) for d in it.get("deferred") or [] if d["type"] == "answer_received")
    v = []
    for card, ref in expected:
        n = 0
        n += 1 if ref in pend else 0
        n += unsent[(card, ref)]
        n += deferred[(card, ref)]                      # f 合法暫存:答案先到、對應的等待被暫停 / 交接蓋住,回到等待狀態時續辦
        entry = next((a for a in it["answers"] if a["card_id"] == card and a["answer_ref"] == ref), None)
        if entry is not None:
            cid = entry.get("command_id")
            cmd = next((c for c in commands if c["command_id"] == cid), None) if cid else None
            led = it["commands"].get(cid, {}) if cid else {}
            if cmd is not None and (card, ref) in _carried(cmd):
                st = led.get("status")
                if st in ("pending", "sending", "unknown") or (st == "cancel_requested" and led.get("inflight")) or (st == "delivered" and not led.get("forwarded")):
                    n += 1
                elif cid == it.get("awaiting_command") and st in ("failed", "rejected", "not_delivered", "voided"):
                    n += 1
            if entry.get("delivered_via"):
                n += 1
        if n != 1:
            v.append(f"答案 {ref}(卡 {card})出現在 {n} 個地方(該剛好 1 個)")
    return v


def world_holdings(w):
    """給純核心沙盒 World 用:事件 = 已套用的事件,命令 = 發過的全部命令。"""
    return answer_holdings(w.item, [e for e, d in w.log if d.applied], w.commands)
