"""重播:只用事件紀錄重建所有工作檔。純函式,不開班、不呼叫模型、不送命令。

用法:replay(store.events()) → ReplayResult(items, issued_commands, ledger, mismatches)
  items = 重建出的工作檔(含命令「帳本」:每個命令的邏輯狀態 issued / acked / cancel_requested / voided …)
  issued_commands = **歷史上發出過的全部命令**(只是紀錄)。它不是「現在待送的佇列」:命令後來被送出 / 回執 / 作廢,
    這個清單不會知道。要恢復待送佇列請讀資料庫的 commands 表(或看 items 的帳本 + 資料庫實體狀態),不要拿它重送。
  ledger = {item_id: {command_id: 帳本狀態}},邏輯狀態的重建結果。
  mismatches = 重算結果跟當時記下的結果不一樣的事件(核心改版或資料被動過的警訊)。
  projection_snapshot_stale = 快照事件之後還有任何事件；此時快照僅供歷史參考，不可視為現況。
store: 開頭的事件(reason 以 "store:" 起頭,例:cause_not_applied)是儲存層的決定,不是核心算的,照記錄跳過。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .engine import decide


@dataclass
class ReplayResult:
    items: dict = field(default_factory=dict)
    issued_commands: list = field(default_factory=list)
    mismatches: list = field(default_factory=list)
    ledger: dict = field(default_factory=dict)
    goal_contracts: dict = field(default_factory=dict)
    projection_snapshot: dict | None = None
    projection_snapshot_stale: bool = False


def replay(events, goal_authority=None) -> ReplayResult:
    res = ReplayResult()
    goal_required = set()
    declared_refs = {}
    invalid_order = set()
    pending_registration = None
    for e in events:
        if res.projection_snapshot is not None:
            # 與 project() 的事件截止點同一規則：包含拒絕及 store: 事件。
            res.projection_snapshot_stale = True
        if pending_registration is not None and not (e.get("type") == "goal_contract_registered" and e.get("item_id") == pending_registration):
            res.mismatches.append({"item_id": pending_registration, "reason": "goal_contract_out_of_order"})
            invalid_order.add(pending_registration)
            pending_registration = None
        if e.get("type") == "projection_snapshot_saved":
            from ops_core.adapters.g3_projection_store import digest, encoded
            b = e.get("body") or {}
            snapshot = b.get("snapshot")
            if (res.projection_snapshot is not None or e.get("outcome") != "applied"
                    or e.get("reason") != "store:projection_snapshot" or not isinstance(snapshot, dict)
                    or b.get("sha256") != digest(encoded(snapshot))
                    or snapshot.get("items_sha256") != digest(encoded(res.items))):
                res.mismatches.append({"event_id": e.get("event_id"), "reason": "projection_snapshot_invalid"})
            else:
                res.projection_snapshot = snapshot
            continue
        if e.get("type") == "goal_contract_registered":
            b = e["body"]
            goal = b.get("goal") or {}
            goal_required.add(e.get("item_id"))
            try:
                from ops_core.adapters.goal_ac_view import goal_ac_view
                parent = res.items.get(b.get("parent_id"))
                if (e.get("outcome") != "applied" or e.get("item_id") != b.get("parent_id")
                        or b.get("parent_id") in res.goal_contracts or b.get("parent_id") in invalid_order or goal_authority is None
                        or not parent or parent.get("state") in ("done", "cancelled")
                        or (b.get("parent_id") in declared_refs and declared_refs[b["parent_id"]] != f"{goal.get('goalId')}@{goal.get('version')}")
                        or goal_authority(goal.get("goalId"), goal.get("version"), b.get("parent_id")) != (goal, b.get("mapping"))):
                    raise ValueError("untrusted contract")
                goal_ac_view(goal, b["parent_id"], res.items, b.get("mapping"))
            except (ValueError, TypeError, KeyError, AttributeError):
                res.mismatches.append({"event_id": e["event_id"], "reason": "goal_contract_untrusted"})
            else:
                res.goal_contracts[b["parent_id"]] = {"goal": goal, "mapping": b.get("mapping")}
            if pending_registration == e.get("item_id"):
                pending_registration = None
            continue
        if e["reason"].startswith("store:"):
            continue
        refs = set()
        if e.get("type") == "request_received" and e.get("outcome") == "applied":
            from .goal_reference import resolve_goal_contract
            refs, _, rejection = resolve_goal_contract(e["body"].get("payload") or {}, e["item_id"], goal_authority)
            if rejection:
                res.mismatches.append({"event_id": e["event_id"], "reason": rejection})
                goal_required.add(e["item_id"])
                invalid_order.add(e["item_id"])
                continue
        d = decide(res.items.get(e["item_id"]), e["body"])
        if d.outcome == "applied" and e.get("type") == "verification_concluded" and (e["body"].get("payload") or {}).get("verdict") == "pass":
            contract = res.goal_contracts.get(e["item_id"])
            if contract:
                from ops_core.adapters.goal_ac_view import goal_ac_view, GoalMappingError
                try:
                    good = goal_ac_view(contract["goal"], e["item_id"], res.items, contract["mapping"])["ready_for_review"]
                except (GoalMappingError, ValueError, TypeError, KeyError):
                    good = False
                if not good:
                    if not (e["outcome"] == "rejected" and e["reason"] == "goal:missing_or_stale_evidence"):
                        res.mismatches.append({"event_id": e["event_id"], "reason": "goal_evidence_missing_or_stale"})
                    continue
            elif e["item_id"] in goal_required:
                res.mismatches.append({"event_id": e["event_id"], "reason": "goal_contract_missing"})
                continue
        if d.outcome != e["outcome"] or (d.outcome != "applied" and d.reason != e["reason"]):
            res.mismatches.append({"event_id": e["event_id"], "recorded": (e["outcome"], e["reason"]),
                                   "replayed": (d.outcome, d.reason)})
            continue
        if d.outcome == "applied":
            res.items[e["item_id"]] = d.item
            if e.get("type") == "request_received":
                if refs:
                    goal_required.add(e["item_id"])
                    declared_refs[e["item_id"]] = next(iter(refs))
                    pending_registration = e["item_id"]
            res.issued_commands.extend(d.commands)
    if pending_registration is not None:
        res.mismatches.append({"item_id": pending_registration, "reason": "goal_contract_out_of_order"})
    for item_id in sorted(goal_required - res.goal_contracts.keys()):
        res.mismatches.append({"item_id": item_id, "reason": "goal_contract_missing_or_untrusted"})
    res.ledger = {i: {cid: l["status"] for cid, l in it["commands"].items()} for i, it in res.items.items()}
    return res
