"""把任何一個工作走到「已完成」的通用駕駛(純核心 World 版)。

用途:審查指出「合法轉移表只驗接受與否,抓不到合法但後續卡死」。這裡對每個狀態、每種蓋住組合,
都要求**能一步一步走到 done**,而且每一步都要 applied、每一步都滿足 invariants.violations。
"""
from helpers import World
import invariants


class Stuck(AssertionError):
    pass


def step(w: World, n: int):
    """依目前狀態做「下一個合理的合法事件」。回傳 Decision。"""
    it, st = w.item, w.item["state"]
    o = it["owner"]
    if st == "received":
        return w.send("intake_validated", {"text_ref": "t1"})
    if st == "to_interpret":
        return w.send("interpreted", {"plan": "p", "acceptance": [{"id": "c1", "required": True}]})
    if st == "needs_clarification":
        return w.send("clarification_provided", {"text_ref": "t1"})
    if st == "to_dispatch":
        return w.send("dispatched", {"owner_session": f"D{n}", "run_id": f"drv-run-{n}", "config_hash": "c", "input_hash": "i"})
    if st == "awaiting_ack":
        return w.send("receipt", {"command_id": it["awaiting_command"], "outcome": "accepted"})
    if st == "delivery_unknown":
        return w.send("delivery_resolved", {"command_id": it["unknown"]["command_id"], "outcome": "delivered"})
    if st in ("running", "needs_revision"):
        return w.send("work_delivered", {"run_id": o["run_id"], "req_version": it["requirement_version"],
                                         "artifacts": [{"path": "a.txt", "type": "file", "hash": f"a{n}"},
                                                       {"path": "b.txt", "type": "file", "hash": "b-const"}]},
                      source={"kind": "session", "id": o["session"]})
    if st == "to_verify":
        d = it["deploy"]
        if it["requires_deploy"] and not (d and d["completed"]):
            return w.send("deploy_ticket_linked", {"ticket_id": f"T{n}", "bundle_hash": it["current_bundle"]["hash"]})
        for c in it["acceptance"]["conditions"]:
            if c["required"] and c["status"] != "passed":
                return w.send("verification_recorded", {"condition_id": c["id"], "status": "passed", "bundle_hash": it["current_bundle"]["hash"],
                                                       "req_version": it["requirement_version"], "evidence": w.evidence()})
        return w.send("verification_concluded", {"verdict": "pass"})
    if st == "awaiting_owner":
        wt = it["waiting"]
        return w.send("answer_received", {"card_id": wt["card_id"], "req_version": it["requirement_version"], "answer_ref": f"ans{n}", "verified": True})
    if st == "awaiting_external":
        return w.send("external_verified", {"step": it["waiting"]["step"], "result": "ok"})
    if st == "awaiting_deploy_approval":
        return w.send("deploy_approved", {"ticket_id": it["deploy"]["ticket_id"], "approval_source": "faceid"})
    if st == "awaiting_deploy_result":
        return w.send("deploy_result", {"ticket_id": it["deploy"]["ticket_id"], "success": True, "bundle_hash": it["deploy"]["bundle_hash"]})
    if st == "blocked":
        return w.send("blocker_cleared", {"basis": "ok"})
    if st == "needs_architect":
        return w.send("architect_disposed", {"next": "resume" if it["resume_stack"] else "to_dispatch"})
    if st == "needs_handoff":
        h = it["handoff"]
        if h["package_hash"] is None:
            return w.send("handoff_packaged", {"handoff_id": h["handoff_id"], "package_hash": f"pk{n}", "req_version": it["requirement_version"]})
        return w.send("handoff_acked", {"handoff_id": h["handoff_id"], "new_session": f"H{n}", "run_id": f"drv-ho-{n}",
                                        "package_hash": h["package_hash"], "req_version": it["requirement_version"]},
                      source={"kind": "session", "id": f"H{n}"})
    if st in ("paused", "cancelled"):
        return w.send("resume_requested", {"decision_source": "owner"})
    raise Stuck(f"不知道怎麼推進 {st}")


def drive_to_done(w: World, max_steps=60, check=True):
    trace = []
    for n in range(1, max_steps + 1):
        if w.state == "done":
            return trace
        before = w.state
        d = step(w, n)
        trace.append((before, d.outcome, d.reason, w.state))
        if d.outcome != "applied":
            raise Stuck(f"卡在 {before}:{d.outcome} {d.reason};路徑 {trace}")
        if check:
            bad = invariants.violations(w.item)
            assert not bad, (bad, trace)
    raise Stuck(f"{max_steps} 步還沒完成,路徑 {trace}")
