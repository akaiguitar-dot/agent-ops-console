"""辨識結構化 goal_ref 及需求文字裡的目標編號；缺版本不靜默略過。"""
import re

PATTERN = re.compile(r"(?<![A-Za-z0-9])G-[1-9][0-9]*(?:@[1-9][0-9]*)?(?![A-Za-z0-9])")


def _check_other(value):
    """Unknown fields must not silently carry a goal association."""
    if isinstance(value, dict):
        for key, child in value.items():
            normalized = re.sub(r"[^a-z0-9]", "", str(key).lower())
            if normalized.startswith(("goal", "targetgoal")) or normalized == "targetlatestversion" or PATTERN.search(str(key)):
                raise ValueError("unsupported_goal_reference_field")
            _check_other(child)
    elif isinstance(value, list):
        for child in value:
            _check_other(child)
    elif isinstance(value, str) and PATTERN.search(value):
        raise ValueError("unsupported_goal_reference_field")


def goal_refs(payload):
    for key, value in payload.items():
        if key not in {"goal", "text_ref", "goal_ref"}:
            _check_other({key: value})
    values = set(PATTERN.findall(str(payload.get("goal", "")) + " " + str(payload.get("text_ref", ""))))
    # 不接受未定義的別名，避免呼叫端掛了 goalId 卻繞過唯一的 goal_ref 欄位。
    if any(k in payload for k in ("goal_id", "goalId", "goalVersion", "goal_version", "goal_number")):
        raise ValueError("unsupported_goal_reference_field")
    explicit = payload.get("goal_ref")
    if explicit is not None:
        if not isinstance(explicit, str) or not PATTERN.fullmatch(explicit):
            raise ValueError("invalid_goal_ref")
        values.add(explicit)
    if len(values) > 1 or any("@" not in x for x in values):
        raise ValueError("ambiguous_or_unversioned_goal")
    return values


def resolve_goal_contract(payload, item_id, authority):
    """建立事件共用同一套引用、可信契約及工作線檢查。"""
    try:
        tokens = goal_refs(payload)
    except ValueError:
        return set(), None, "store:invalid_goal_ref"
    if not tokens:
        return tokens, None, None
    gid, version = next(iter(tokens)).split("@")
    trusted = authority(gid, int(version), item_id) if authority else None
    if not trusted or not isinstance(trusted, tuple) or len(trusted) != 2:
        return tokens, None, "store:goal_contract_missing"
    goal, mapping = trusted
    if goal.get("goalId") != gid or goal.get("version") != int(version) or goal.get("status") != "approved" or goal.get("line") != payload.get("line"):
        return tokens, None, "store:goal_contract_untrusted"
    return tokens, (goal, mapping), None
