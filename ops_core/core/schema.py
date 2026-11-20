"""版本化 Schema 載入 + 跨欄位檢查。只用標準庫。

- load_schema(name):讀 factory/schema/<name>.v1.json
- validate(obj, schema):極小的 JSON Schema 子集(type/required/properties/additionalProperties/enum/const/
  pattern/minLength/minimum/items/minItems),回傳錯誤字串清單,空 = 合格。
- check_event / check_item / check_run / check_command / check_receipt:Schema + 跨欄位規則,回傳錯誤清單。
  跨欄位規則 = 單看每個欄位都合法、湊在一起卻不合法的情況(例:狀態「等決策者」卻沒有對應版本的卡)。
"""
from __future__ import annotations

import json
import math
import re
from functools import lru_cache
from pathlib import Path

from .bundle import bundle_hash
from .states import AUTHORITY, LEDGER, NEED_OWNER_STATES, OVERLAY_STATES, STATES

SCHEMA_DIR = Path(__file__).resolve().parent.parent / "factory" / "schema"

_TYPES = {
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v),      # NaN / Infinity 不是數值
    "boolean": lambda v: isinstance(v, bool),
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "null": lambda v: v is None,
}


@lru_cache(maxsize=None)
def load_schema(name: str) -> dict:
    return json.loads((SCHEMA_DIR / f"{name}.v1.json").read_text(encoding="utf-8"))


def validate(obj, schema: dict, path: str = "$") -> list[str]:
    errs: list[str] = []
    t = schema.get("type")
    if t is not None:
        ts = t if isinstance(t, list) else [t]
        if not any(_TYPES[x](obj) for x in ts):
            return [f"{path}: 型別應為 {'/'.join(ts)},實際 {type(obj).__name__}"]
    if "const" in schema and obj != schema["const"]:
        errs.append(f"{path}: 必須是 {schema['const']!r}")
    if "enum" in schema and obj not in schema["enum"]:
        errs.append(f"{path}: {obj!r} 不在允許值內")
    if isinstance(obj, str):
        if len(obj) < schema.get("minLength", 0):
            errs.append(f"{path}: 不可為空字串")
        if "pattern" in schema and not re.search(schema["pattern"], obj):
            errs.append(f"{path}: 格式不符")
    if isinstance(obj, (int, float)) and not isinstance(obj, bool):
        if isinstance(obj, float) and not math.isfinite(obj):
            errs.append(f"{path}: 不是有限數值(NaN / Infinity)")
        else:
            if "minimum" in schema and obj < schema["minimum"]:
                errs.append(f"{path}: 不可小於 {schema['minimum']}")
            if "maximum" in schema and obj > schema["maximum"]:
                errs.append(f"{path}: 不可大於 {schema['maximum']}")
    if isinstance(obj, dict):
        for k in schema.get("required", []):
            if k not in obj:
                errs.append(f"{path}.{k}: 缺必填欄位")
        props = schema.get("properties", {})
        for k, v in obj.items():
            if k in props:
                errs += validate(v, props[k], f"{path}.{k}")
            elif schema.get("additionalProperties") is False:
                errs.append(f"{path}.{k}: 不允許的欄位")
            elif isinstance(schema.get("additionalProperties"), dict):
                errs += validate(v, schema["additionalProperties"], f"{path}.{k}")
    if isinstance(obj, list):
        if len(obj) < schema.get("minItems", 0):
            errs.append(f"{path}: 至少要 {schema['minItems']} 筆")
        if "items" in schema:
            for i, v in enumerate(obj):
                errs += validate(v, schema["items"], f"{path}[{i}]")
    return errs


# ---------------- 事件 ----------------
def check_event(ev) -> list[str]:
    if not isinstance(ev, dict):
        return ["事件必須是物件"]
    errs = validate(ev, load_schema("event"))
    if errs:
        return errs
    spec = load_schema("event")["x-payloads"].get(ev["type"])
    errs += validate(ev["payload"], spec, "$.payload")
    allowed = AUTHORITY.get(ev["type"])
    if allowed is not None and ev["source"]["kind"] not in allowed:
        errs.append(f"$.source: {ev['source']['kind']} 不能提交 {ev['type']}(只有 {sorted(allowed)})")
    p = ev["payload"]
    t = ev["type"]
    if t == "verification_recorded" and not errs:
        e = p["evidence"]
        if e["source"] is None and not e["reason"]:
            errs.append("$.payload.evidence: 拿不到資料要寫 null + reason,不能留空")
        if p["status"] == "passed" and (e["source"] is None or e["observed_at"] is None):
            errs.append("$.payload.evidence: 通過必須有 source 與 observed_at")
    if t == "interpreted" and not errs:
        ids = [c["id"] for c in p.get("acceptance", [])]
        if len(ids) != len(set(ids)):
            errs.append("$.payload.acceptance: 條件 id 重複")
    if t == "work_delivered" and not errs:
        paths = [a["path"] for a in p["artifacts"]]
        if len(paths) != len(set(paths)):
            errs.append("$.payload.artifacts: 同一次交件裡路徑重複")
    if t in ("receipt",) and not errs:
        if p["outcome"] in ("rejected", "failed") and not p.get("detail"):
            errs.append("$.payload.detail: 拒絕 / 失敗的回執要寫原因")
    if ev.get("causation_id") == ev.get("event_id"):
        errs.append("$.causation_id: 不能指向自己")
    return errs


# ---------------- 回執 / 命令 / 執行 ----------------
def check_receipt(r) -> list[str]:
    errs = validate(r, load_schema("receipt"))
    if not errs and r["outcome"] in ("rejected", "failed") and not r.get("reason"):
        errs.append("$.reason: 拒絕 / 失敗的回執要寫原因")
    return errs


def check_command(c) -> list[str]:
    errs = validate(c, load_schema("command"))
    if errs:
        return errs
    st, n = c["state"], c["attempts"]
    if st in ("sending", "unknown", "delivered", "failed", "rejected") and n < 1:
        errs.append("$.attempts: 已送出 / 送達不明 / 已回執的命令至少送過 1 次")
    if st in ("delivered", "failed", "rejected") and not c.get("receipt_id"):
        errs.append("$.receipt_id: 已回執的命令要有回執 id")
    if st in ("pending", "sending", "unknown", "voided") and c.get("receipt_id"):
        errs.append("$.receipt_id: 還沒有結果的命令不該有回執 id")
    return errs


EXT_NS_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
EXT_ID_RE = re.compile(r"^ops-core\.run-ext\.([a-z][a-z0-9_-]*)/([1-9][0-9]*)$")


@lru_cache(maxsize=None)
def load_ext_schema(ns: str, version: int):
    """讀 factory/schema/extensions/<名稱空間>.v<版本>.json;沒登記回 None。"""
    p = SCHEMA_DIR / "extensions" / f"{ns}.v{version}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def registered_extensions() -> list:
    return sorted(p.name for p in (SCHEMA_DIR / "extensions").glob("*.json")) if (SCHEMA_DIR / "extensions").is_dir() else []


def _ext_opsval(x) -> list:
    errs = []
    u = x["usage"]
    if (u["input_tokens"] is None or u["output_tokens"] is None) and not (u["unknown_reason"] or u["cost_basis"]):
        errs.append("usage: token 未知要寫原因(unknown_reason 或 cost_basis),不能留空也不能當零")
    if u["cost_usd"] is None and not u["unknown_reason"]:
        errs.append("usage.cost_usd: 費用未知要寫 null + unknown_reason,不能當 0")
    m = x["model_and_harness"]
    if m["provider"] is None and not m["reason"]:
        errs.append("model_and_harness: 沒有 provider 要寫原因")
    if x["schema"].endswith("/2"):      # v2 的跨欄位規則:結果與失敗分類要一致、耗時不得是未知的 null(沒測到要寫 0 以外的原因 → 這版直接要求數值)
        o = x["outcome"]
        if o["passed"] != (o["outcome"] == "passed"):
            errs.append("outcome: passed 必須等於 outcome == passed")
        if o["outcome"] == "passed" and o["failure_class"] is not None:
            errs.append("outcome: 通過的執行不能有失敗分類")
        if o["outcome"] != "passed" and not o["failure_class"]:
            errs.append("outcome: 沒通過的執行必須有失敗分類(model_wrong / infra_error / guard_violation …)")
        if o["matches_expectation"] != (o["outcome"] == o["expected_outcome"]):
            errs.append("outcome: matches_expectation 必須等於 outcome == expected_outcome")
        t = x["timing"]
        if any(v is None for v in t.values()):
            errs.append("timing: 耗時欄位不可為 null")
        elif t["total_seconds"] + 1e-9 < max(t["executor_seconds"], t["grading_seconds"]):
            errs.append("timing: total_seconds 不可小於 executor / grading 任一段")
    if x["tool_events"]["value"] is None and not x["tool_events"]["reason"]:
        errs.append("tool_events: 沒資料要寫原因")
    r = x["repo_and_env"]
    if r["end_commit"] is None and not r["end_commit_reason"]:
        errs.append("repo_and_env: 沒有 end_commit 要寫原因")
    return errs


EXT_CHECKS = {"opsval": _ext_opsval}      # 名稱空間 → 跨欄位檢查(格式之外的規則)


def check_run_extensions(ext) -> list:
    errs = []
    for ns, body in ext.items():
        path = f"$.extensions.{ns}"
        if not EXT_NS_RE.match(ns):
            errs.append(f"{path}: 名稱空間要是小寫英數 / - / _")
            continue
        m = EXT_ID_RE.match(body["schema"]) if isinstance(body.get("schema"), str) else None
        if not m or m.group(1) != ns:
            errs.append(f"{path}.schema: 必須是 ops-core.run-ext.{ns}/<版本>")
            continue
        sch = load_ext_schema(ns, int(m.group(2)))
        if sch is None:
            errs.append(f"{path}: 沒有登記的擴充 {body['schema']}(未登記的名稱空間 / 版本一律拒絕)")
            continue
        sub = validate(body, sch, path)
        errs += sub
        if not sub and ns in EXT_CHECKS:
            errs += [f"{path}: {e}" for e in EXT_CHECKS[ns](body)]
    return errs


def check_run(r) -> list[str]:
    errs = validate(r, load_schema("run"))
    if errs:
        return errs
    if (r["ended_at"] is None) != (r["result"] is None):
        errs.append("$.ended_at/result: 要嘛都有(已結束)、要嘛都是 null(進行中)")
    if r.get("extensions"):
        errs += check_run_extensions(r["extensions"])
    return errs


# ---------------- 工作 ----------------
_OWNER_STATES = {"awaiting_ack", "running", "to_verify", "needs_revision", "delivery_unknown"}


def check_item(it) -> list:
    errs = validate(it, load_schema("work_item"))
    if errs:
        return errs
    s = it["state"]
    if it["requirements"][-1].get("version") != it["requirement_version"]:
        errs.append("requirement_version 必須等於最後一筆需求的版本")
    for i, r in enumerate(it["runs"]):
        errs += [f"runs[{i}] {e}" for e in check_run(r)]
    open_runs = [r for r in it["runs"] if r["ended_at"] is None]
    if len(open_runs) > 1:
        errs.append("同時只能有一個進行中的執行")
    if s in _OWNER_STATES and not it["owner"]:
        errs.append(f"狀態 {s} 必須有承辦")
    if it["owner"] and not any(r["run_id"] == it["owner"]["run_id"] for r in it["runs"]):
        errs.append("承辦的 run_id 在執行紀錄裡找不到")
    if it["owner"] and it["owner"]["closed"] and s in NEED_OWNER_STATES:
        errs.append(f"承辦已關閉,狀態不能是 {s}(要先交接 / 重派)")
    # 蓋住 / 彈回堆疊
    stack = it["resume_stack"]
    if s in OVERLAY_STATES and not stack:
        errs.append(f"狀態 {s} 必須記得蓋住了誰(resume_stack 不可空)")
    if s not in OVERLAY_STATES and stack:
        errs.append(f"狀態 {s} 不該有 resume_stack(殘留 {stack})")
    # 成果版本
    b = it["current_bundle"]
    if it["artifacts"] and not b:
        errs.append("有產物卻沒有 current_bundle")
    if b:
        if bundle_hash(b["artifacts"]) != b["hash"]:
            errs.append("current_bundle 的 hash 跟成果清單對不上")
        last = [a for a in it["artifacts"] if a["event_id"] == b["event_id"]]
        if sorted((a["path"], a["type"], a["hash"]) for a in last) != sorted((a["path"], a["type"], a["hash"]) for a in b["artifacts"]):
            errs.append("current_bundle 跟最後一次交件的產物不一致")
    if s == "awaiting_ack":
        c = it["commands"].get(it.get("awaiting_command") or "", {})
        if c.get("status") not in ("pending", "sending"):
            errs.append("待接收必須有一個狀態為 issued 的 awaiting_command")
    w = it.get("waiting")
    if s == "awaiting_owner":
        if not w or w.get("kind") != "owner" or not w.get("card_id"):
            errs.append("等決策者 必須有有效決定卡(waiting.card_id)")
        elif w.get("req_version") != it["requirement_version"]:
            errs.append("等決策者 的卡必須綁目前的需求版本")
    more = it.get("more_cards") or []
    ids = [w["card_id"]] if (w and w.get("kind") == "owner" and w.get("card_id")) else []
    if more:
        if not (w and w.get("kind") == "owner"):
            errs.append("有副卡(more_cards)就必須有主卡(waiting)")
        for k in more:
            if not k.get("card_id") or k["card_id"] in ids:
                errs.append("副卡缺 card_id 或跟別張卡重複")
            ids.append(k.get("card_id"))
            if k.get("req_version") != it["requirement_version"]:
                errs.append("副卡必須綁目前的需求版本")
    for k in it.get("side_cards") or []:
        if not k.get("card_id") or k["card_id"] in ids or k.get("blocking") is not False:
            errs.append("非阻擋卡缺 card_id、跟別張卡重複、或沒標 blocking=false")
        ids.append(k.get("card_id"))
        if k.get("req_version") != it["requirement_version"]:
            errs.append("非阻擋卡必須綁目前的需求版本")
    if s == "awaiting_external" and not (w and w.get("kind") == "external" and w.get("step") and w.get("verifier")):
        errs.append("等外部必須有外部步驟與驗證方式")
    if s == "blocked":
        b_ = it.get("blocker") or {}
        if not (b_.get("reason") and b_.get("blocker_owner") and b_.get("unblock_condition")):
            errs.append("受阻必須有原因、承接者與解除條件")
    if s == "needs_handoff" and not (it.get("handoff") or {}).get("handoff_id"):
        errs.append("待交接必須有交接 id")
    if s == "delivery_unknown":
        u = it.get("unknown") or {}
        if not (u.get("command_id") and u.get("from_state")):
            errs.append("送達不明必須記下是哪個命令、從哪個狀態來")
    if s in ("paused", "cancelled") and not it.get("decision_source"):
        errs.append(f"{s} 必須有明確決定來源")
    d = it.get("deploy")
    if s in ("awaiting_deploy_approval", "awaiting_deploy_result"):
        if not d or not d.get("ticket_id"):
            errs.append("待部署必須關聯部署票")
        if s == "awaiting_deploy_result" and not (d or {}).get("approved"):
            errs.append("待部署結果的票必須已核准")
    if d:
        if d["req_version"] != it["requirement_version"]:
            errs.append("部署紀錄必須綁目前的需求版本(舊版部署要作廢)")
        if not b or d["bundle_hash"] != b["hash"]:
            errs.append("部署紀錄必須綁目前的成果版本(成果換了,舊部署要作廢)")
    if s == "done":
        conds = it["acceptance"]["conditions"]
        req = [c for c in conds if c.get("required")]
        if not req:
            errs.append("已完成必須有至少一項必要驗收條件")
        if not b:
            errs.append("已完成必須有產物")
        for c in req:
            if (c.get("status") != "passed" or not c.get("evidence") or not b or c.get("bundle_hash") != b["hash"]
                    or c.get("req_version") != it["requirement_version"]):
                errs.append(f"已完成但必要條件 {c.get('id')} 沒有對應目前成果版本與需求版本的通過證據")
        if it.get("requires_deploy") and not (d and d.get("completed")):
            errs.append("要求部署的工作必須有已完成且綁目前成果的部署才能完成")
        if d and not d.get("completed"):
            errs.append("已完成但部署票還沒完成(部署≠結案,但關聯了票就必須走完)")
    return errs


def assert_valid_item(it):
    errs = check_item(it)
    if errs:
        raise ValueError("work item 不合法: " + "; ".join(errs))
