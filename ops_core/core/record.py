"""統一任務紀錄:一件工作 = 一份可查詢的完整任務檔案。

不是把所有東西塞進一列反覆覆寫,而是**從不可覆蓋的歷史(事件、命令、回執)與工作檔組出來**的檢視:
  需求版本 → 全部執行嘗試(承辦、配置、輸入包 hash、結果)→ 產物 → 驗收(每條件的證據與歷史)
  → 卡與票 → 命令與送達狀態 → 人工介入 → 完整時間線;
  再加一份「證據完整性」:缺什麼就明說缺什麼(null + 原因),不填零、不裝完整。

build_record() 是純函式(吃資料、吐字典);OpsStore.task_record(item_id) 負責把資料撈齊。
"""
from __future__ import annotations

from .states import LABELS_ZH

RECORD_SCHEMA = "ops-core.task-record/1"
# 誰做的:人 / AI / 程式(複審 ⑤:架構班的 interpreted、dispatched、handoff_packaged 是 AI 動作,不是人工介入)
ACTOR_CLASS = {"entry": "human", "architect": "ai", "session": "ai", "runtime": "program", "system": "program", "verifier": "program"}
# 人做的事分類(只有 human 的事件才可能是「人工介入」)
HUMAN_ACT = {
    "request_received": "original_requirement", "intake_validated": "original_requirement",     # 原始需求,不算介入
    "clarification_provided": "clarification",
    "answer_received": "approval_or_answer",          # 正常核准 / 回答卡
    "deploy_approved": "approval", "deploy_rejected": "approval",
    "revision_requested": "requirement_revision",     # 執行中改需求
    "pause_requested": "control", "resume_requested": "control", "cancel_requested": "control",
    "blocker_cleared": "unblock",
}


def _pl(e):
    p = e["body"].get("payload") if isinstance(e["body"], dict) else None
    return p if isinstance(p, dict) else {}


def _src(e):
    s = e["body"].get("source") if isinstance(e["body"], dict) else None
    return s if isinstance(s, dict) and "kind" in s else {"kind": "unknown", "id": None}


def _config_view(config_hash, configs):
    if config_hash == "handoff":
        return {"hash": "handoff", "snapshot": None, "reason": "交接嘗試:沿用交接包,沒有獨立配置"}
    snap = (configs or {}).get(config_hash)
    if snap is None:
        return {"hash": config_hash, "snapshot": None, "reason": "配置快照沒有存進紀錄庫(config_snapshot_missing)"}
    return {"hash": config_hash, "snapshot": snap, "reason": None}


def build_record(item, events, commands, receipts=(), configs=None) -> dict:
    """item: 工作檔;events: store.events(item_id);commands: store.commands(item_id=…);receipts: 該工作命令的回執列;
    configs: {config_hash: 快照}。"""
    by_event = {e["event_id"]: e for e in events}
    run_ids = [r["run_id"] for r in item["runs"]]
    base_of = {rid: rid.split("#")[0] for rid in run_ids}

    # --- 嘗試 ---
    attempts = []
    for r in item["runs"]:
        delivered = [a for a in item["artifacts"] if a["run_id"] == r["run_id"]]
        cmds = [c["command_id"] for c in commands if c["payload"].get("run_id") == r["run_id"]]
        evs = [e["event_id"] for e in events if _pl(e).get("run_id") == r["run_id"]]
        attempts.append({
            "run_id": r["run_id"], "attempt_of": base_of[r["run_id"]], "owner_session": r["owner_session"],
            "generation": r["generation"], "requirement_version": r["requirement_version"],
            "input_hash": r["input_hash"], "config": _config_view(r["config_hash"], configs),
            "started_at": r["started_at"], "ended_at": r["ended_at"], "result": r["result"], "result_reason": r.get("result_reason"),
            "extensions": r.get("extensions") or {},
            "artifacts": [{"path": a["path"], "type": a["type"], "hash": a["hash"], "req_version": a["req_version"]} for a in delivered],
            "commands": cmds, "events": evs})

    # --- 驗收 ---
    acc = item["acceptance"]
    acceptance = {
        "contract_version": acc["contract_version"],
        "conditions": [{"id": c["id"], "required": c["required"], "status": c["status"], "req_version": c.get("req_version"),
                        "bundle_hash": c.get("bundle_hash"),
                        "evidence": c.get("evidence") or {"source": None, "observed_at": None, "measurement_version": None,
                                                           "estimate": False, "reason": "尚未驗收(沒有證據)"}}
                       for c in acc["conditions"]],
        "history": acc.get("history", [])}

    # --- 卡與票 ---
    cards = {}
    for e in events:
        p = _pl(e)
        if e["type"] == "card_raised" and e["outcome"] == "applied":
            cards[p["card_id"]] = {"card_id": p["card_id"], "req_version": p["req_version"], "state": "open", "answer_ref": None,
                                   "raised_event": e["event_id"]}
        if e["type"] == "answer_received" and e["outcome"] == "applied" and p["card_id"] in cards:
            cards[p["card_id"]].update(state="answered", answer_ref=p["answer_ref"], answer_event=e["event_id"])
    for s in item["superseded"]:
        if s["kind"] == "card" and s.get("card_id") in cards and cards[s["card_id"]]["state"] == "open":
            cards[s["card_id"]]["state"] = "superseded"
    tickets = {}
    for e in events:
        p = _pl(e)
        if e["outcome"] != "applied":
            continue
        if e["type"] == "deploy_ticket_linked":
            tickets[p["ticket_id"]] = {"ticket_id": p["ticket_id"], "bundle_hash": p["bundle_hash"], "state": "awaiting_approval"}
        elif e["type"] == "deploy_approved" and p["ticket_id"] in tickets:
            tickets[p["ticket_id"]].update(state="approved", approval_source=p["approval_source"])
        elif e["type"] == "deploy_rejected" and p["ticket_id"] in tickets:
            tickets[p["ticket_id"]]["state"] = "rejected"
        elif e["type"] == "deploy_result" and p["ticket_id"] in tickets:
            tickets[p["ticket_id"]]["state"] = "deployed" if p["success"] else "deploy_failed"
    for s in item["superseded"]:
        if s["kind"] == "deploy" and s.get("ticket_id") in tickets and tickets[s["ticket_id"]]["state"] in ("awaiting_approval", "approved"):
            tickets[s["ticket_id"]]["state"] = "superseded"

    # --- 命令 ---
    rec_by_cmd = {}
    for r in receipts:
        rec_by_cmd.setdefault(r["command_id"], []).append(r)
    cmd_view = [{"command_id": c["command_id"], "kind": c["kind"], "target": c["target"], "event_id": c["event_id"],
                 "ledger": item["commands"].get(c["command_id"], {}).get("status"), "delivery": c["state"],
                 "attempts": c["attempts"], "receipt_id": c.get("receipt_id"),
                 "receipts": [r["outcome"] for r in rec_by_cmd.get(c["command_id"], [])]} for c in commands]

    # --- 人工介入 / 時間線 ---
    timeline = [{"seq": e["seq"], "event_id": e["event_id"], "type": e["type"], "outcome": e["outcome"], "reason": e["reason"],
                 "source": _src(e), "actor_class": ACTOR_CLASS.get(_src(e)["kind"], "unknown"), "at": e["body"].get("at")} for e in events]
    interventions, req_v, dispatched = [], 1, False
    for t in timeline:
        if t["type"] == "dispatched" and t["outcome"] == "applied":
            dispatched = True
        if t["outcome"] == "applied" and t["type"] == "revision_requested":
            req_v += 1
        if t["actor_class"] == "human":
            act = HUMAN_ACT.get(t["type"], "other_human_act")
            if act != "original_requirement":
                p = _pl(next(e for e in events if e["event_id"] == t["event_id"]))
                interventions.append({
                    "event_id": t["event_id"], "type": t["type"], "kind": act, "who": t["source"], "at": t["at"], "outcome": t["outcome"],
                    "phase": "during_execution" if dispatched else "before_dispatch", "req_version": req_v,
                    "ref": p.get("answer_ref") or p.get("text_ref") or p.get("decision_source") or p.get("ticket_id"),
                    "is_rescue": False})        # 正常核准與救援修正要分開;第一階段沒有救援流程,一律 False,不猜
    actors = {c: {"events": 0, "applied": 0} for c in ("human", "ai", "program")}
    for t in timeline:
        a_ = actors.setdefault(t["actor_class"], {"events": 0, "applied": 0})
        a_["events"] += 1
        a_["applied"] += t["outcome"] == "applied"
    actors["human"]["interventions"] = sum(1 for i in interventions if i["outcome"] == "applied")
    actors["ai"]["by_source"] = {k: sum(1 for t in timeline if t["source"]["kind"] == k) for k in ("architect", "session")}

    rec = {
        "schema": RECORD_SCHEMA, "item_id": item["item_id"], "project": item["project"], "line": item.get("line"),
        "parent_id": item.get("parent_id"), "goal": item["goal"], "state": item["state"], "state_label": LABELS_ZH[item["state"]],
        "version": item["version"], "requirement_version": item["requirement_version"], "requirements": item["requirements"],
        "owner": item["owner"], "attempts": attempts, "artifacts": item["artifacts"], "acceptance": acceptance,
        "cards": list(cards.values()), "deploys": list(tickets.values()), "commands": cmd_view,
        "interventions": interventions, "actors": actors, "timeline": timeline,
        "counts": {"events": len(events), "applied": sum(t["outcome"] == "applied" for t in timeline),
                   "history_only": sum(t["outcome"] == "history_only" for t in timeline),
                   "rejected": sum(t["outcome"] == "rejected" for t in timeline), "attempts": len(attempts)},
    }
    rec["completeness"] = _completeness(rec, item)
    return rec


def _completeness(rec, item) -> dict:
    gaps = []
    for a in rec["attempts"]:
        if a["config"]["snapshot"] is None and a["config"]["hash"] != "handoff":
            gaps.append({"where": f"attempt {a['run_id']}", "missing": "config", "reason": a["config"]["reason"]})
        if a["result"] == "delivered" and not a["artifacts"]:
            gaps.append({"where": f"attempt {a['run_id']}", "missing": "artifacts", "reason": "結果是交件但找不到產物"})
        if a["ended_at"] is not None and a["result"] is None:
            gaps.append({"where": f"attempt {a['run_id']}", "missing": "result", "reason": "已結束卻沒有結果"})
    if item["state"] == "done":
        for c in rec["acceptance"]["conditions"]:
            if c["required"] and (c["status"] != "passed" or c["evidence"]["source"] is None):
                gaps.append({"where": f"condition {c['id']}", "missing": "evidence", "reason": "已完成卻缺必要條件證據"})
    for c in rec["commands"]:
        if c["ledger"] is None:
            gaps.append({"where": f"command {c['command_id']}", "missing": "ledger", "reason": "命令不在工作帳本裡"})
    ids = {c["command_id"] for c in rec["commands"]}
    for cid in item["commands"]:
        if cid not in ids:
            gaps.append({"where": f"command {cid}", "missing": "command_row", "reason": "帳本有、命令表沒有"})
    return {"complete": not gaps, "gaps": gaps}
