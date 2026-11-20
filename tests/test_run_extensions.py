"""執行紀錄(ops-core.run/1)的正式擴充點 extensions:名稱空間 → 帶 schema 的物件,各自有版本化 schema。

起因:的評測欄位(模型與 harness、起訖 commit、用量、驗收條件…)放不進 run/1 本體,原本旁掛。
規矩:本體維持精簡且不收多餘欄位;擴充必須登記(factory/schema/extensions/<名稱空間>.v<版本>.json),沒登記一律拒絕。
"""
import copy
import json
import shutil

import pytest

from ops_core.core import schema
from ops_core.core.schema import check_item, check_run
from ops_core.core.record import build_record
from helpers import World, build, stamp

OPSVAL = {
    "schema": "ops-core.run-ext.opsval/1",
    "model_and_harness": {"provider": None, "requested_model": None, "reported_model": None, "harness": "opsval-fake/1", "reason": "假執行器,沒有模型"},
    "repo_and_env": {"repo": "example-repo", "start_commit": "0461aa9", "end_commit": None, "end_commit_reason": "假執行器不 commit",
                     "patch_hash": "abc", "environment": {"os": "Windows", "python": "3.14"}},
    "usage": {"input_tokens": None, "output_tokens": None, "cost_usd": 0.0, "cost_basis": "假執行器:沒有費用", "unknown_reason": None},
    "acceptance": [{"condition_id": "H1", "ok": True, "evidence": "全部通過", "validator_version": "1"}],
    "violations": [],
    "human_intervention": {"count": 0, "kinds": []},
    "tool_events": {"value": None, "reason": "假執行器不產生工具事件"},
    "evidence_meta": {"source": "opsval.pipeline", "measurement_version": "1", "estimate": False},
}


def run(**kw):
    r = {"schema": "ops-core.run/1", "run_id": "r1", "owner_session": "S", "generation": 1, "requirement_version": 1,
         "input_hash": "i", "config_hash": "c", "started_at": stamp(1), "ended_at": stamp(2), "result": "delivered"}
    r.update(kw)
    return r


def with_ext(**changes):
    x = copy.deepcopy(OPSVAL)
    for k, v in changes.items():
        x[k] = v
    return run(extensions={"opsval": x})


def test_run_without_extensions_is_still_valid_and_empty_extensions_too():
    assert check_run(run()) == [] and check_run(run(extensions={})) == []


def test_registered_extension_passes():
    assert check_run(run(extensions={"opsval": OPSVAL})) == []


def test_top_level_still_rejects_unknown_fields():
    assert check_run(run(patch_hash="x"))                    # 本體維持精簡:評測欄位要走擴充,不能直接塞


def test_extensions_must_be_an_object_of_objects():
    assert check_run(run(extensions=[]))
    assert check_run(run(extensions={"opsval": "x"}))
    assert check_run(run(extensions={"opsval": {}}))        # 沒有 schema 欄位


@pytest.mark.parametrize("ns,body,fragment", [
    ("mystery", {"schema": "ops-core.run-ext.mystery/1"}, "沒有登記"),
    ("opsval", {**OPSVAL, "schema": "ops-core.run-ext.opsval/3"}, "沒有登記"),          # 沒登記的版本
    ("opsval", {**OPSVAL, "schema": "ops-core.run-ext.opsval/0"}, "必須是"),
    ("opsval2", OPSVAL, "必須是"),                                                       # 名稱空間與 schema 宣告不符
    ("opsval", {**OPSVAL, "schema": "other/1"}, "必須是"),
    ("Bad Name", {"schema": "x"}, "名稱空間"),
    ("1abc", {"schema": "x"}, "名稱空間"),
])
def test_unregistered_or_mismatched_extensions_are_refused(ns, body, fragment):
    errs = check_run(run(extensions={ns: body}))
    assert errs and any(fragment in e for e in errs), errs


@pytest.mark.parametrize("name,mutate", [
    ("缺欄位", lambda x: x.pop("usage")),
    ("多餘欄位", lambda x: x.update(surprise=1)),
    ("型別錯", lambda x: x["usage"].update(input_tokens="many")),
    ("負數 token", lambda x: x["usage"].update(input_tokens=-1)),
    ("費用是字串", lambda x: x["usage"].update(cost_usd="free")),
    ("驗收項缺欄位", lambda x: x["acceptance"].append({"condition_id": "x"})),
    ("人工介入次數負的", lambda x: x["human_intervention"].update(count=-1)),
    ("estimate 非布林", lambda x: x["evidence_meta"].update(estimate="no")),
    ("repo 空字串", lambda x: x["repo_and_env"].update(repo="")),
])
def test_extension_content_is_validated(name, mutate):
    r = with_ext()
    mutate(r["extensions"]["opsval"])
    assert check_run(r), name


@pytest.mark.parametrize("name,mutate,fragment", [
    ("費用未知卻沒原因", lambda x: x["usage"].update(cost_usd=None, unknown_reason=None), "cost_usd"),
    ("token 未知卻沒原因", lambda x: x["usage"].update(input_tokens=None, cost_basis=None, unknown_reason=None), "token"),
    ("沒 provider 沒原因", lambda x: x["model_and_harness"].update(provider=None, reason=None), "provider"),
    ("沒工具事件沒原因", lambda x: x["tool_events"].update(value=None, reason=None), "tool_events"),
    ("沒 end_commit 沒原因", lambda x: x["repo_and_env"].update(end_commit=None, end_commit_reason=None), "end_commit"),
])
def test_unknown_values_must_say_why_never_zero(name, mutate, fragment):
    r = with_ext()
    mutate(r["extensions"]["opsval"])
    errs = check_run(r)
    assert errs and any(fragment in e for e in errs), (name, errs)


def test_unknown_with_a_reason_is_fine():
    r = with_ext()
    r["extensions"]["opsval"]["usage"].update(cost_usd=None, unknown_reason="訂閱帳號無逐任務帳單")
    assert check_run(r) == []


def test_extensions_are_part_of_the_work_item_contract():
    w = build("done")
    it = copy.deepcopy(w.item)
    it["runs"][0]["extensions"] = {"opsval": copy.deepcopy(OPSVAL)}
    assert check_item(it) == []
    it["runs"][0]["extensions"]["opsval"]["usage"]["input_tokens"] = "x"
    assert check_item(it)
    it["runs"][0]["extensions"] = {"nope": {"schema": "ops-core.run-ext.nope/1"}}
    assert check_item(it)


def test_a_continued_run_starts_with_empty_extensions_and_the_record_shows_them():
    w = build("to_verify")
    w.item["runs"][-1]["extensions"] = {"opsval": copy.deepcopy(OPSVAL)}
    w.ok("verification_concluded", {"verdict": "fail", "reason": "紅燈"})
    runs = w.item["runs"]
    assert runs[0]["extensions"]["opsval"]["schema"] == "ops-core.run-ext.opsval/1"
    assert runs[-1]["extensions"] == {}                       # 新的一筆執行(退修)不繼承上一次的評測資料
    evs = [{"seq": i, "event_id": e["event_id"], "item_id": e["item_id"], "type": e["type"], "outcome": d.outcome,
            "reason": d.reason, "body": e} for i, (e, d) in enumerate(w.log, 1)]
    rec = build_record(w.item, evs, [], [], {})
    assert rec["attempts"][0]["extensions"]["opsval"]["usage"]["cost_basis"] and rec["attempts"][-1]["extensions"] == {}


# ---------- 版本化:同一名稱空間 v1 / v2 並存,各管各的 ----------
def test_versions_of_the_same_namespace_coexist(tmp_path, monkeypatch):
    d = tmp_path / "schema"
    shutil.copytree(schema.SCHEMA_DIR, d)
    v1 = json.loads((d / "extensions" / "opsval.v1.json").read_text(encoding="utf-8"))
    v2 = copy.deepcopy(v1)
    v2["$id"] = "ops-core.run-ext.opsval/3"
    v2["properties"]["schema"] = {"const": "ops-core.run-ext.opsval/3"}
    v2["required"] = v1["required"] + ["new_field"]
    v2["properties"]["new_field"] = {"type": "string", "minLength": 1}
    (d / "extensions" / "opsval.v3.json").write_text(json.dumps(v2), encoding="utf-8")
    monkeypatch.setattr(schema, "SCHEMA_DIR", d)
    schema.load_ext_schema.cache_clear()
    schema.load_schema.cache_clear()
    try:
        assert check_run(run(extensions={"opsval": OPSVAL})) == []                                  # v1 照舊
        body2 = {**OPSVAL, "schema": "ops-core.run-ext.opsval/3"}
        assert check_run(run(extensions={"opsval": body2}))                                          # v2 要有 new_field
        body2["new_field"] = "x"
        assert check_run(run(extensions={"opsval": body2})) == []
        assert schema.registered_extensions() == ["opsval.v1.json", "opsval.v2.json", "opsval.v3.json"]
    finally:
        monkeypatch.undo()
        schema.load_ext_schema.cache_clear()
        schema.load_schema.cache_clear()


def test_registry_lists_the_committed_extension_and_its_id_matches_the_file_name():
    assert "opsval.v1.json" in schema.registered_extensions()
    for name in schema.registered_extensions():
        ns, v = name.split(".v")[0], int(name.split(".v")[1].split(".")[0])
        sch = schema.load_ext_schema(ns, v)
        assert sch["$id"] == f"ops-core.run-ext.{ns}/{v}" and sch["properties"]["schema"]["const"] == sch["$id"]


# ---------- opsval/2:評測身分、結果與失敗分類、耗時(複審建議)----------
OPSVAL2 = {
    **OPSVAL, "schema": "ops-core.run-ext.opsval/2",
    "identity": {"case_id": "c01-sweep-false-alarms", "eval_version": "1", "split": "tuning", "type": "logic-fix", "executor": "oracle",
                 "case_sha256": "a" * 64, "fingerprint": "b" * 64},
    "outcome": {"outcome": "passed", "failure_class": None, "expected_outcome": "passed", "matches_expectation": True, "passed": True},
    "timing": {"executor_seconds": 1.5, "grading_seconds": 3.25, "total_seconds": 5.0, "queue_seconds": 0, "human_wait_seconds": 0},
}


def with_v2(**changes):
    x = copy.deepcopy(OPSVAL2)
    for k, v in changes.items():
        x[k] = v
    return run(extensions={"opsval": x})


def test_v1_and_v2_are_both_accepted():
    assert check_run(run(extensions={"opsval": OPSVAL})) == [] and check_run(with_v2()) == []


@pytest.mark.parametrize("name,mutate", [
    ("缺 identity", lambda x: x.pop("identity")),
    ("缺 timing", lambda x: x.pop("timing")),
    ("缺 outcome", lambda x: x.pop("outcome")),
    ("split 不合法", lambda x: x["identity"].update(split="dev")),
    ("耗時是負的", lambda x: x["timing"].update(executor_seconds=-1)),
    ("耗時是 NaN", lambda x: x["timing"].update(total_seconds=float("nan"))),
    ("耗時是 null", lambda x: x["timing"].update(queue_seconds=None)),
    ("total 小於分段", lambda x: x["timing"].update(total_seconds=1.0)),
    ("通過卻有失敗分類", lambda x: x["outcome"].update(failure_class="model_wrong")),
    ("沒通過卻沒失敗分類", lambda x: x["outcome"].update(outcome="failed", passed=False, matches_expectation=False)),
    ("passed 旗標與 outcome 不符", lambda x: x["outcome"].update(passed=False)),
    ("matches_expectation 與事實不符", lambda x: x["outcome"].update(matches_expectation=False)),
    ("多餘欄位", lambda x: x["identity"].update(extra=1)),
])
def test_v2_content_and_cross_field_rules(name, mutate):
    r = with_v2()
    mutate(r["extensions"]["opsval"])
    assert check_run(r), name


def test_v2_failed_run_with_class_is_fine():
    r = with_v2(outcome={"outcome": "failed", "failure_class": "model_wrong", "expected_outcome": "failed", "matches_expectation": True, "passed": False})
    assert check_run(r) == []
