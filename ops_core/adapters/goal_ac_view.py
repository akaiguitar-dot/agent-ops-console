"""總目標 AC 對照的唯讀原型；不能改狀態，也不能作為正式結案閘。

由已核准目標列出必要 AC，明確映射至直接子工作的驗收條件。
只能判斷目前快照；正式結案需在同一交易內重驗並由核心狀態機執行。
"""
from __future__ import annotations


class GoalMappingError(ValueError):
    pass


def goal_ac_view(goal, parent_id, items, mapping):
    """回傳各必要 AC 的證據狀態；mapping 的鍵須與目標 AC 完全相同。"""
    if goal.get("status") != "approved" or not goal.get("goalId") or not goal.get("version"):
        raise GoalMappingError("目標未核准或缺版本")
    conditions = goal.get("card", {}).get("驗收條件")
    if not isinstance(conditions, list) or not conditions:
        raise GoalMappingError("目標缺必要 AC")
    acs = [c.get("編號") for c in conditions if isinstance(c, dict)]
    if len(acs) != len(conditions) or any(not isinstance(x, str) or not x for x in acs) or len(set(acs)) != len(acs):
        raise GoalMappingError("AC 編號缺失或重複")
    if parent_id not in items or not isinstance(mapping, dict) or set(mapping) != set(acs):
        raise GoalMappingError("總工作不存在或 AC 對照不完整")
    rows = []
    for ac in acs:
        refs = mapping[ac]
        if not isinstance(refs, list):
            raise GoalMappingError(f"{ac}:對照須為清單")
        seen, details = set(), []
        for ref in refs:
            if not isinstance(ref, dict) or set(ref) != {"item_id", "condition_id"}:
                raise GoalMappingError(f"{ac}:對照格式錯誤")
            key = (ref["item_id"], ref["condition_id"])
            if not all(isinstance(x, str) and x for x in key) or key in seen:
                raise GoalMappingError(f"{ac}:對照缺欄或重複")
            seen.add(key)
            child = items.get(key[0])
            reason = ""
            if not child or child.get("parent_id") != parent_id or child.get("item_id") != key[0]:
                reason = "子工作不存在或不屬此總工作"
            else:
                matches = [c for c in child.get("acceptance", {}).get("conditions", []) if c.get("id") == key[1]]
                bundle = child.get("current_bundle") or {}
                if len(matches) != 1:
                    reason = "驗收條件不存在或重複"
                else:
                    c = matches[0]
                    if child.get("state") != "done":
                        reason = "子工作尚未完成"
                    elif c.get("required") is not True or c.get("status") != "passed" or not c.get("evidence"):
                        reason = "必要證據尚未通過"
                    elif (not isinstance(child.get("requirement_version"), int) or isinstance(child.get("requirement_version"), bool)
                          or child["requirement_version"] < 1 or not bundle.get("hash")
                          or c.get("bundle_hash") != bundle.get("hash") or c.get("req_version") != child.get("requirement_version")):
                        reason = "證據不屬目前需求或成果版本"
            details.append({"item_id": key[0], "condition_id": key[1], "passed": not reason, "reason": reason})
        rows.append({"ac": ac, "passed": bool(details) and all(x["passed"] for x in details), "evidence": details})
    return {"goal_id": goal["goalId"], "goal_version": goal["version"], "parent_id": parent_id,
            "ready_for_review": all(row["passed"] for row in rows), "rows": rows}
