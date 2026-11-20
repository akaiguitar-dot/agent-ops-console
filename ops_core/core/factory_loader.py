"""Factory-as-Code 最小載入器。只用標準庫,離線。

設定 = 版本化 JSON,放在 factory/ 底下的八種資料夾:
  workflows/ roles/ providers/ tools/ prompts/ routing/ benchmarks/ releases/
每個檔: {"schema":"ops-core.factory/1","kind":<種類>,"id":..,"version":<整數>, ...種類專屬欄位}

控制權限、路由、驗收的設定採嚴格驗證:任何一個錯都不載入;壞了就停新派工、沿用上一份有效版本,
  不能因為「讀不到」就放寬。

載入流程:load_tree(root) → 逐檔驗格式 → 跨檔驗證 → resolve_release(release_id) 產生「有效配置」+ hash。
有效配置的 hash = 所有被發布組合固定的設定內容(正規化 JSON)的 sha256,同一份設定在任何機器重建結果相同。
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from pathlib import Path

KINDS = {"workflow": "workflows", "role": "roles", "provider": "providers", "tool": "tools", "prompt": "prompts",
         "routing": "routing", "benchmark": "benchmarks", "release": "releases"}
DIR_TO_KIND = {v: k for k, v in KINDS.items()}
SCHEMA = "ops-core.factory/1"
CAPS = ("read", "write", "search", "network", "shell", "deploy")
FORBIDDEN_TOOL_KEYS = {"command", "shell", "exec", "script", "cmd", "run"}
WAIT_ACTIONS = {"remind_architect", "escalate"}      # 逾時只能提醒 / 升級,不能「自動同意」
ORDER_ALLOWED = ["capability", "quality", "budget", "cost"]

_COMMON = {"schema", "kind", "id", "version"}
FIELDS = {   # kind → (必填欄位, 選填欄位)
    "workflow": ({"initial", "terminal", "stages"}, {"description"}),
    "role": ({"task_types", "tools", "needs", "providers"}, {"prompt", "description"}),
    "provider": ({"family", "models", "harness", "capabilities"}, {"versions", "description"}),
    "tool": ({"validator_id", "needs"}, {"input_schema", "description"}),
    "prompt": ({"text_sha256"}, {"ref", "description"}),
    "routing": ({"quality_gate", "budget", "candidates", "order", "fallback"}, {"description"}),
    "benchmark": ({"cases_ref"}, {"description"}),
    "release": ({"approved_by", "selects", "pins"}, {"description"}),
}


class ConfigError(Exception):
    pass


def canon(o) -> str:
    return json.dumps(o, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha(o) -> str:
    return hashlib.sha256(canon(o).encode("utf-8")).hexdigest()


@dataclass
class Tree:
    configs: dict = field(default_factory=dict)       # (kind, id, version) → dict
    errors: list = field(default_factory=list)
    files: dict = field(default_factory=dict)         # (kind,id,version) → 相對路徑

    def get(self, kind, id_, version=None):
        if version is not None:
            return self.configs.get((kind, id_, version))
        vs = [v for (k, i, v) in self.configs if k == kind and i == id_]
        return self.configs[(kind, id_, max(vs))] if vs else None


@dataclass
class Effective:
    release: str
    release_version: int
    config: dict            # 解開後的完整內容(workflow / routing / roles / providers / tools / prompts)
    hash: str
    pins: dict              # "kind:id@version" → 內容 sha256
    approved_by: str = ""


# ============================================================ 讀檔 + 單檔驗證
def load_tree(root) -> Tree:
    root = Path(root)
    t = Tree()
    if not root.is_dir():
        t.errors.append(f"設定資料夾不存在: {root}")
        return t
    for d in sorted(p for p in root.iterdir() if p.is_dir()):
        if d.name not in DIR_TO_KIND:
            if d.name not in ("schema", "examples"):
                t.errors.append(f"{d.name}/: 不認得的資料夾(只允許 {sorted(DIR_TO_KIND)})")
            continue
        for f in sorted(d.glob("*.json")):
            rel = f"{d.name}/{f.name}"
            try:
                doc = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:
                t.errors.append(f"{rel}: 讀不了或不是 JSON ({e.__class__.__name__})")
                continue
            errs = check_one(doc, expect_kind=DIR_TO_KIND[d.name])
            if errs:
                t.errors += [f"{rel}: {e}" for e in errs]
                continue
            key = (doc["kind"], doc["id"], doc["version"])
            if key in t.configs:
                t.errors.append(f"{rel}: {doc['kind']} {doc['id']} v{doc['version']} 重複(另見 {t.files[key]})")
                continue
            t.configs[key] = doc
            t.files[key] = rel
    t.errors += cross_check(t)
    return t


def _is_str(v):
    return isinstance(v, str) and v.strip() != ""


def _str_list(v):
    return isinstance(v, list) and all(_is_str(x) for x in v)


def check_one(doc, expect_kind=None) -> list:
    if not isinstance(doc, dict):
        return ["不是物件"]
    errs = []
    if doc.get("schema") != SCHEMA:
        errs.append(f"schema 必須是 {SCHEMA}")
    kind = doc.get("kind")
    if kind not in KINDS:
        return errs + [f"kind {kind!r} 不認得"]
    if expect_kind and kind != expect_kind:
        errs.append(f"kind {kind} 放在 {KINDS[expect_kind]}/ 裡")
    if not _is_str(doc.get("id")):
        errs.append("id 不可空")
    if not isinstance(doc.get("version"), int) or isinstance(doc.get("version"), bool) or doc["version"] < 1:
        errs.append("version 必須是 ≥1 的整數")
    req, opt = FIELDS[kind]
    for k in sorted(req - doc.keys()):
        errs.append(f"缺必填欄位 {k}")
    for k in sorted(doc.keys() - req - opt - _COMMON):
        errs.append(f"不允許的欄位 {k}(控制設定不收未知欄位)")
    if errs:
        return errs
    return errs + _KIND_CHECK[kind](doc)


def _check_workflow(d):
    errs = []
    st = d["stages"]
    if not isinstance(st, list) or not st:
        return ["stages 要有至少一個階段"]
    ids = []
    for i, s in enumerate(st):
        if not isinstance(s, dict) or not _is_str(s.get("id")):
            errs.append(f"stages[{i}] 要有 id")
            continue
        ids.append(s["id"])
        extra = set(s) - {"id", "next", "gate", "waits_on", "timeout_s", "on_timeout", "role"}
        if extra:
            errs.append(f"stage {s['id']}: 不允許的欄位 {sorted(extra)}")
        if not _str_list(s.get("next", [])):
            errs.append(f"stage {s['id']}: next 要是 id 清單")
        if s.get("gate") not in (None, "acceptance", "approval"):
            errs.append(f"stage {s['id']}: gate 只能是 acceptance / approval")
        if s.get("waits_on") not in (None, "human", "external", "owner", "deploy"):
            errs.append(f"stage {s['id']}: waits_on 不合法")
        if s.get("on_timeout") is not None and s["on_timeout"] not in WAIT_ACTIONS:
            errs.append(f"stage {s['id']}: on_timeout 只能是 {sorted(WAIT_ACTIONS)}(不可自動同意)")
        if s.get("waits_on"):      # 等人 / 等外部必須有期限與逾時動作 = 無承接超時檢查
            if not isinstance(s.get("timeout_s"), int) or isinstance(s.get("timeout_s"), bool) or s["timeout_s"] < 1:
                errs.append(f"stage {s['id']}: 等待階段必須有 timeout_s(秒,≥1)")
            if s.get("on_timeout") not in WAIT_ACTIONS:
                errs.append(f"stage {s['id']}: 等待階段必須有 on_timeout")
    if len(set(ids)) != len(ids):
        errs.append("stage id 重複")
    return errs


def _check_role(d):
    errs = []
    for k in ("task_types", "tools", "providers"):
        if not _str_list(d[k]) or (k != "tools" and not d[k]):
            errs.append(f"{k} 要是非空字串清單" if k != "tools" else "tools 要是字串清單")
    errs += _caps(d["needs"], "needs")
    return errs


def _check_provider(d):
    errs = []
    for k in ("family", "harness"):
        if not _is_str(d[k]):
            errs.append(f"{k} 不可空")
    if not _str_list(d["models"]) or not d["models"]:
        errs.append("models 要是非空清單")
    errs += _caps(d["capabilities"], "capabilities")
    return errs


def _check_tool(d):
    errs = []
    if not _is_str(d["validator_id"]):
        errs.append("validator_id 不可空(工具要有驗證器 id)")
    errs += _caps(d["needs"], "needs")

    def walk(o, path):
        if isinstance(o, dict):
            for k, v in o.items():
                if k.lower() in FORBIDDEN_TOOL_KEYS:
                    errs.append(f"{path}.{k}: 工具設定不收可執行字串欄位")
                walk(v, f"{path}.{k}")
        elif isinstance(o, list):
            for i, v in enumerate(o):
                walk(v, f"{path}[{i}]")
    walk({k: v for k, v in d.items() if k not in _COMMON}, "$")
    return errs


def _check_prompt(d):
    h = d["text_sha256"]
    return [] if isinstance(h, str) and len(h) == 64 and all(c in "0123456789abcdef" for c in h) else ["text_sha256 要是 64 位小寫十六進位"]


def _check_routing(d):
    errs = []
    q = d["quality_gate"]
    if not isinstance(q, dict) or not isinstance(q.get("min_pass_rate"), (int, float)) or isinstance(q.get("min_pass_rate"), bool) \
            or not math.isfinite(q["min_pass_rate"]) or not 0 <= q["min_pass_rate"] <= 1:
        errs.append("quality_gate.min_pass_rate 要在 0..1")
    elif not isinstance(q.get("regression_required"), bool):
        errs.append("quality_gate.regression_required 要是布林")
    b = d["budget"]
    if not isinstance(b, dict) or not isinstance(b.get("max_seconds"), int) or b["max_seconds"] < 1:
        errs.append("budget.max_seconds 要是 ≥1 的整數")
    elif b.get("max_cost_usd") is not None and (not isinstance(b["max_cost_usd"], (int, float)) or isinstance(b["max_cost_usd"], bool)
                                                   or not math.isfinite(b["max_cost_usd"]) or b["max_cost_usd"] < 0):
        errs.append("budget.max_cost_usd 要是 ≥0 的數字或 null(成本未知寫 null,不寫 0)")
    if not _str_list(d["candidates"]):
        errs.append("candidates 要是 provider id 清單")
    if d["order"] != ORDER_ALLOWED:
        errs.append(f"order 目前只允許 {ORDER_ALLOWED}(可解釋規則,不做自動探索)")
    if d["fallback"] != "queue":
        errs.append("fallback 只能是 queue(無候選時明確排隊,不偷偷擴權)")
    return errs


def _check_benchmark(d):
    return [] if _is_str(d["cases_ref"]) else ["cases_ref 不可空"]


def _check_release(d):
    errs = []
    if not _is_str(d["approved_by"]):
        errs.append("approved_by 不可空(發布組合要有核准來源)")
    s = d["selects"]
    if not isinstance(s, dict) or set(s) != {"workflow", "routing"} or not all(_is_str(v) for v in s.values()):
        errs.append("selects 要剛好有 workflow 與 routing 兩個 id")
    p = d["pins"]
    if not isinstance(p, list) or not p:
        errs.append("pins 要是非空清單")
    else:
        for i, x in enumerate(p):
            if not (isinstance(x, dict) and set(x) == {"kind", "id", "version", "sha256"} and x["kind"] in KINDS
                    and _is_str(x["id"]) and isinstance(x["version"], int) and _is_str(x["sha256"])):
                errs.append(f"pins[{i}] 要有 kind/id/version/sha256")
    return errs


def _caps(v, name):
    if not isinstance(v, list) or not all(c in CAPS for c in v):
        return [f"{name} 只能包含 {list(CAPS)}"]
    return []


_KIND_CHECK = {"workflow": _check_workflow, "role": _check_role, "provider": _check_provider, "tool": _check_tool,
               "prompt": _check_prompt, "routing": _check_routing, "benchmark": _check_benchmark, "release": _check_release}


# ============================================================ 跨檔驗證
def cross_check(t: Tree) -> list:
    """逐檔自足的檢查 + 每份 release 針對**自己 pins 選定的版本**驗依賴。
    沒被任何 release 固定的設定(例如剛加進來的新版本)不會影響舊發布,也還沒生效(複審 ②)。"""
    errs = []
    for (kind, id_, v), d in sorted(t.configs.items()):
        if kind == "workflow":
            errs += [f"workflow {id_} v{v}: {e}" for e in check_workflow_graph(d)]
        elif kind == "release":
            errs += [f"release {id_} v{v}: {e}" for e in check_release(t, d)]
    return errs


def check_workflow_graph(d) -> list:
    errs = []
    st = {s["id"]: s for s in d["stages"]}
    term = d["terminal"]
    if not _str_list(term) or not term:
        return ["terminal 要是非空 id 清單"]
    if d["initial"] not in st:
        return [f"initial {d['initial']} 不在 stages 裡"]
    for t_ in term:
        if t_ not in st:
            errs.append(f"terminal {t_} 不在 stages 裡")
    for s in st.values():
        for n in s.get("next", []):
            if n not in st:
                errs.append(f"stage {s['id']} 的 next {n} 不存在")
        if s["id"] in term and s.get("next"):
            errs.append(f"終局階段 {s['id']} 不該有 next")
        if s["id"] not in term and not s.get("next"):
            errs.append(f"階段 {s['id']} 沒有出口(不是終局又沒有 next = 死路)")
    if errs:
        return errs
    # 可達
    seen, stack = set(), [d["initial"]]
    while stack:
        x = stack.pop()
        if x in seen:
            continue
        seen.add(x)
        stack += st[x].get("next", [])
    for s in st:
        if s not in seen:
            errs.append(f"階段 {s} 從 initial 到不了(不可達)")
    # 每個階段都到得了終局(否則是無出口的循環)
    rev = {s: [] for s in st}
    for s in st.values():
        for n in s.get("next", []):
            rev[n].append(s["id"])
    ok, stack = set(), list(term)
    while stack:
        x = stack.pop()
        if x in ok:
            continue
        ok.add(x)
        stack += rev[x]
    for s in st:
        if s not in ok:
            errs.append(f"階段 {s} 到不了任何終局(無出口循環)")
    # 缺驗收:任何一條 initial→終局的路都要經過 gate=acceptance
    if not errs:
        if _reaches_terminal_without(st, d["initial"], term, "acceptance"):
            errs.append("有路徑可以不經過驗收關卡(gate=acceptance)就到終局 = 缺驗收")
    return errs


def _reaches_terminal_without(st, start, term, gate) -> bool:
    seen, stack = set(), [start]
    while stack:
        x = stack.pop()
        if x in seen or st[x].get("gate") == gate:
            continue
        seen.add(x)
        if x in term:
            return True
        stack += st[x].get("next", [])
    return False


def resolve_pins(t: Tree, rel: dict):
    """release 固定的 (kind,id) → 設定內容。回傳 (字典, 錯誤清單)。pins 的版本與 sha256 都要對得上。"""
    errs, pinned = [], {}
    for p in rel["pins"]:
        key = (p["kind"], p["id"])
        if key in pinned:
            errs.append(f"pins 重複固定 {p['kind']}:{p['id']}")
            continue
        doc = t.configs.get((p["kind"], p["id"], p["version"]))
        if doc is None:
            errs.append(f"pins 指到不存在的 {p['kind']}:{p['id']}@{p['version']}")
        elif sha(doc) != p["sha256"]:
            errs.append(f"{p['kind']}:{p['id']}@{p['version']} 內容跟發布時固定的 sha256 不同(設定被改過,要重新發布)")
        else:
            pinned[key] = doc
    return pinned, errs


def check_release(t: Tree, rel: dict) -> list:
    """依賴閉包、工具需求、權限宣告,**全部用 pins 選定的版本**驗(不是最新版)。"""
    pinned, errs = resolve_pins(t, rel)
    pin_keys = {(p["kind"], p["id"]) for p in rel["pins"]}
    need = set()
    exists_any = {(k, i) for (k, i, _v) in t.configs}

    def get(kind, id_, who):
        need.add((kind, id_))
        doc = pinned.get((kind, id_))
        if doc is None and (kind, id_) not in pin_keys:
            errs.append(f"{who}: 依賴 {kind}:{id_} 沒有被固定(依賴不齊)" if (kind, id_) in exists_any else f"{who}: 找不到 {kind} {id_}")
        return doc

    sel = rel["selects"]
    wf = get("workflow", sel["workflow"], "selects")
    rt = get("routing", sel["routing"], "selects")
    roles = {}
    if wf:
        for st in wf["stages"]:
            if st.get("role"):
                r = get("role", st["role"], f"workflow {wf['id']} 階段 {st['id']}")
                if r:
                    roles[r["id"]] = r
    for r in roles.values():
        who = f"role {r['id']}"
        for tool in r["tools"]:
            td = get("tool", tool, who)
            if td:
                miss = set(td["needs"]) - set(r["needs"])
                if miss:
                    errs.append(f"{who}: 固定版本的 tool {tool}@{td['version']} 需要 {sorted(miss)},role 沒宣告(權限只能明講,不能偷帶)")
        for p in r["providers"]:
            get("provider", p, who)
        if r.get("prompt"):
            get("prompt", r["prompt"], who)
    if rt:
        for p in rt["candidates"]:
            get("provider", p, f"routing {rt['id']}")
    for k in sorted(set(pinned) - need):
        if k[0] != "benchmark":
            errs.append(f"pins 多固定了用不到的 {k[0]}:{k[1]}")
    return errs


# ============================================================ 有效配置
def resolve_release(t: Tree, release_id: str, version=None) -> Effective:
    if t.errors:
        raise ConfigError("設定有錯,不能產生有效配置: " + "; ".join(t.errors[:5]))
    rel = t.get("release", release_id, version)
    if rel is None:
        raise ConfigError(f"找不到 release {release_id}")
    pins, cfg = {}, {"workflow": None, "routing": None, "roles": {}, "providers": {}, "tools": {}, "prompts": {}}
    plural = {"role": "roles", "provider": "providers", "tool": "tools", "prompt": "prompts"}
    for p in sorted(rel["pins"], key=lambda x: (x["kind"], x["id"])):
        doc = t.configs[(p["kind"], p["id"], p["version"])]
        pins[f"{p['kind']}:{p['id']}@{p['version']}"] = p["sha256"]
        if p["kind"] in ("workflow", "routing"):
            cfg[p["kind"]] = doc
        elif p["kind"] in plural:
            cfg[plural[p["kind"]]][p["id"]] = doc
    body = {"release": {"id": rel["id"], "version": rel["version"], "approved_by": rel["approved_by"]}, "config": cfg, "pins": pins}
    return Effective(rel["id"], rel["version"], cfg, sha(body), pins, rel["approved_by"])


def snapshot(eff: Effective) -> dict:
    """可存進資料庫、日後重現的完整快照。"""
    return {"hash": eff.hash, "release": eff.release, "release_version": eff.release_version,
            "approved_by": eff.approved_by, "pins": eff.pins, "config": eff.config}


def snapshot_hash(snap: dict) -> str:
    """由快照內容重算 hash。跟 snapshot['hash'] 對得上 = 這份快照沒被動過、就是當時那份有效配置。"""
    return sha({"release": {"id": snap["release"], "version": snap["release_version"], "approved_by": snap["approved_by"]},
                "config": snap["config"], "pins": snap["pins"]})


# ============================================================ 權限
def effective_permissions(policy, grant, role_needs, executor_caps) -> set:
    """有效權限 = 既有政策允許 ∩ 本次授權 ∩ 班種需求 ∩ 執行器能力。設定檔只能在這個範圍內選,不能擴權。"""
    return set(policy) & set(grant) & set(role_needs) & set(executor_caps)


def check_dispatchable(eff: Effective, role_id: str, provider_id: str, policy, grant) -> list:
    """這個班種 + 這個執行器,在目前的政策與授權下能不能派?回傳錯誤清單(空 = 可以)。"""
    role = eff.config["roles"].get(role_id)
    prov = eff.config["providers"].get(provider_id)
    if role is None:
        return [f"配置裡沒有 role {role_id}"]
    if prov is None:
        return [f"配置裡沒有 provider {provider_id}"]
    errs = []
    if provider_id not in role["providers"]:
        errs.append(f"role {role_id} 沒有登記可用 provider {provider_id}")
    tool_needs = set()
    for tid in role["tools"]:
        td = eff.config["tools"].get(tid)
        if td is None:
            errs.append(f"配置裡沒有 role {role_id} 用的 tool {tid}")
        else:
            tool_needs |= set(td["needs"])
    if tool_needs - set(role["needs"]):
        errs.append(f"tool 需要 {sorted(tool_needs - set(role['needs']))},role 沒宣告:不派工")
    eff_perm = effective_permissions(policy, grant, role["needs"], prov["capabilities"])
    short = set(role["needs"]) - eff_perm
    if short:
        errs.append(f"權限不足,不派工:{sorted(short)} 不在 政策∩授權∩執行器能力 內(有效權限 {sorted(eff_perm)})")
    return errs


# ============================================================ 閘門:壞設定 → 停新派工、沿用上一份
class ConfigGate:
    """reload() 只在整份設定都合格時才換上新配置;否則保留上一份有效版本並停止新派工。"""

    def __init__(self, root, release_id):
        self.root, self.release_id = Path(root), release_id
        self.current: Effective | None = None
        self.errors: list = []
        self.halted = True
        self.reload()

    def reload(self) -> bool:
        try:
            t = load_tree(self.root)
            if t.errors:
                raise ConfigError("; ".join(t.errors))
            eff = resolve_release(t, self.release_id)
        except Exception as e:      # 任何讀取 / 解析意外都算壞,不放寬
            self.errors = [str(e)]
            self.halted = True
            return False
        self.current, self.errors, self.halted = eff, [], False
        return True

    def can_dispatch(self) -> bool:
        return not self.halted and self.current is not None

    def config_hash(self) -> str:
        if not self.can_dispatch():
            raise ConfigError("設定無效,停止新派工: " + "; ".join(self.errors[:3]))
        return self.current.hash
