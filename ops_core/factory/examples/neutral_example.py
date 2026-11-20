"""中性範例設定。python -m ops_core.factory.examples.neutral_example 會重建相鄰範例。

測試與驗收頁用 build_docs() 取得字典、write_example(dir) 寫成檔案;pins 的 sha256 由內容算出,不手填。
"""
import copy
import hashlib
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
from ops_core.core.factory_loader import SCHEMA, sha  # noqa: E402

PROMPT_TEXT = "你是實作班。照要求做,交件時附產物與驗證方式。"
CASE = {"id": "case-001", "task_type": "fix", "input": {"target": "tests/test_example.py"},
        "expect": {"verdict": "pass", "evidence": ["unit-test"]}}


def build_docs(release_version=1, extra_stage_timeout=3600):
    def d(kind, id_, version=1, **kw):
        return {"schema": SCHEMA, "kind": kind, "id": id_, "version": version, **kw}
    docs = [
        d("workflow", "generic-work", initial="intake", terminal=["done"], description="中性範例流程", stages=[
            {"id": "intake", "next": ["interpret"]},
            {"id": "interpret", "next": ["dispatch"]},
            {"id": "dispatch", "next": ["work"]},
            {"id": "work", "next": ["verify", "ask_human"], "role": "implementer"},
            {"id": "ask_human", "next": ["work"], "waits_on": "human", "timeout_s": extra_stage_timeout,
             "on_timeout": "remind_architect"},
            {"id": "verify", "next": ["done"], "gate": "acceptance"},
            {"id": "done", "next": []},
        ]),
        d("role", "implementer", task_types=["fix", "research"], tools=["unit-test"], needs=["read", "write", "search"],
          providers=["fake-provider"], prompt="p-implementer"),
        d("provider", "fake-provider", family="fake", models=["fake-1"], harness="in-memory",
          capabilities=["read", "write", "search"]),
        d("tool", "unit-test", validator_id="validator.unit-test.v1", needs=["read"],
          input_schema={"type": "object", "properties": {"target": {"type": "string"}}}),
        d("prompt", "p-implementer", text_sha256=hashlib.sha256(PROMPT_TEXT.encode("utf-8")).hexdigest(), ref="prompts/implementer.md"),
        d("routing", "default-routing", quality_gate={"min_pass_rate": 0.8, "regression_required": True},
          budget={"max_cost_usd": None, "max_seconds": 3600}, candidates=["fake-provider"],
          order=["capability", "quality", "budget", "cost"], fallback="queue"),
        d("benchmark", "starter-set", cases_ref="evaluation/cases"),
    ]
    by = {(x["kind"], x["id"]): x for x in docs}
    need = [("workflow", "generic-work"), ("role", "implementer"), ("provider", "fake-provider"), ("tool", "unit-test"),
            ("prompt", "p-implementer"), ("routing", "default-routing")]
    pins = [{"kind": k, "id": i, "version": by[(k, i)]["version"], "sha256": sha(by[(k, i)])} for k, i in need]
    docs.append(d("release", "rel-neutral", release_version, approved_by="decision:example-1",
                  selects={"workflow": "generic-work", "routing": "default-routing"}, pins=pins))
    return docs


DIRS = {"workflow": "workflows", "role": "roles", "provider": "providers", "tool": "tools", "prompt": "prompts",
        "routing": "routing", "benchmark": "benchmarks", "release": "releases"}


def write_example(root, docs=None):
    root = Path(root)
    for doc in (docs or build_docs()):
        p = root / DIRS[doc["kind"]] / f"{doc['id']}.v{doc['version']}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    # 範例引用的實體資源(prompt 文字、評測案例):放在設定樹旁邊的 <root>-resources/(設定樹內不准有 .md / 其他資料夾),內容由本檔常數產生
    res = root.parent / (root.name + "-resources")
    (res / "prompts").mkdir(parents=True, exist_ok=True)
    (res / "prompts" / "implementer.md").write_bytes(PROMPT_TEXT.encode("utf-8"))
    cases = res / "evaluation" / "cases"
    cases.mkdir(parents=True, exist_ok=True)
    (cases / "case-001.json").write_text(json.dumps(CASE, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return root


if __name__ == "__main__":
    write_example(HERE / "neutral")
    print("wrote", HERE / "neutral")
