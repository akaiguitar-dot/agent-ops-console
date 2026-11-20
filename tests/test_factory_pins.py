"""複審 ②:Factory 的依賴閉包、工具需求、權限都要照 release pins 選定的版本驗,不是最新版。
(舊發布不能被新加的版本弄壞;新加的壞版本也不能偷渡進舊發布。)"""
import copy
import json
import math

import pytest

from ops_core.core import factory_loader as fl
from ops_core.core.factory_loader import ConfigGate, check_dispatchable, load_tree, resolve_release
from test_factory import COMMITTED, repin, write
from ops_core.factory.examples import neutral_example as ex

A3 = ["read", "write", "search"]


def docs():
    return copy.deepcopy(ex.build_docs())


def by(ds):
    return {(d["kind"], d["id"]): d for d in ds}


def new_version(base, **changes):
    d = copy.deepcopy(base)
    d["version"] += 1
    d.update(changes)
    return d


def test_adding_a_valid_new_workflow_version_does_not_break_the_old_release(tmp_path):
    ds = docs()
    wf2 = new_version(by(ds)[("workflow", "generic-work")])
    wf2["stages"][4]["timeout_s"] = 7200
    root = write(tmp_path, ds + [wf2])
    t = load_tree(root)
    assert t.errors == []                                     # 原本:舊 release 被判「多固定了用不到的依賴」
    old = resolve_release(t, "rel-neutral", 1)
    assert old.hash == resolve_release(load_tree(COMMITTED), "rel-neutral").hash
    assert old.config["workflow"]["version"] == 1


def test_a_new_release_can_pin_the_new_version_while_the_old_one_stays_valid(tmp_path):
    ds = docs()
    b = by(ds)
    wf2 = new_version(b[("workflow", "generic-work")])
    wf2["stages"][4]["timeout_s"] = 7200
    rel1 = b[("release", "rel-neutral")]
    rel2 = new_version(rel1)
    rel2["pins"] = [({"kind": "workflow", "id": "generic-work", "version": 2, "sha256": fl.sha(wf2)} if p["kind"] == "workflow" else dict(p)) for p in rel1["pins"]]
    t = load_tree(write(tmp_path, ds + [wf2, rel2]))
    assert t.errors == []
    e1, e2 = resolve_release(t, "rel-neutral", 1), resolve_release(t, "rel-neutral", 2)
    assert e1.hash != e2.hash and e1.config["workflow"]["version"] == 1 and e2.config["workflow"]["version"] == 2


def test_pinned_tool_that_needs_shell_is_refused_even_if_the_latest_tool_needs_only_read(tmp_path):
    """審查反例:固定的 tool v1 要 shell、最新 v2 只要 read,角色沒宣告 shell —— 整組不能通過,也不能派工。"""
    ds = docs()
    b = by(ds)
    tool1 = b[("tool", "unit-test")]
    tool1["needs"] = ["read", "shell"]
    repin(ds)
    tool2 = new_version(tool1, needs=["read"])                 # 最新版看起來沒問題,但沒被 release 固定
    t = load_tree(write(tmp_path, ds + [tool2]))
    assert any("需要 ['shell']" in e and "role 沒宣告" in e for e in t.errors), t.errors
    g = ConfigGate(tmp_path / "cfg", "rel-neutral")
    assert not g.can_dispatch()
    with pytest.raises(fl.ConfigError):
        resolve_release(t, "rel-neutral")


def test_dispatch_check_also_looks_at_the_pinned_tools(tmp_path):
    eff = resolve_release(load_tree(COMMITTED), "rel-neutral")
    assert check_dispatchable(eff, "implementer", "fake-provider", A3, A3) == []
    bad = copy.deepcopy(eff)
    bad.config["tools"]["unit-test"]["needs"] = ["read", "shell"]       # 即使有人繞過載入器直接組出有效配置,派工這關也擋
    errs = check_dispatchable(bad, "implementer", "fake-provider", A3 + ["shell"], A3 + ["shell"])
    assert errs and any("tool 需要" in e for e in errs)


def test_newer_unpinned_tool_with_shell_does_not_leak_into_the_old_release(tmp_path):
    ds = docs()
    tool2 = new_version(by(ds)[("tool", "unit-test")], needs=["read", "shell"])
    t = load_tree(write(tmp_path, ds + [tool2]))
    assert t.errors == []                                      # 沒被固定 = 還沒生效
    eff = resolve_release(t, "rel-neutral")
    assert eff.config["tools"]["unit-test"]["needs"] == ["read"]
    assert check_dispatchable(eff, "implementer", "fake-provider", A3, A3) == []


def test_pinned_role_tools_providers_prompts_and_routing_candidates_use_pinned_versions(tmp_path):
    ds = docs()
    b = by(ds)
    role2 = new_version(b[("role", "implementer")], needs=["read"], tools=["ghost-tool"])        # 最新版壞,但沒被固定
    prov2 = new_version(b[("provider", "fake-provider")], capabilities=["read"])
    prompt2 = new_version(b[("prompt", "p-implementer")], text_sha256="0" * 64)
    routing2 = new_version(b[("routing", "default-routing")], candidates=["ghost-provider"])
    t = load_tree(write(tmp_path, ds + [role2, prov2, prompt2, routing2]))
    assert t.errors == []
    eff = resolve_release(t, "rel-neutral")
    assert eff.config["roles"]["implementer"]["version"] == 1 and eff.config["providers"]["fake-provider"]["capabilities"] == A3
    assert check_dispatchable(eff, "implementer", "fake-provider", A3, A3) == []


def test_pin_to_an_old_bad_version_is_caught_even_when_latest_is_good(tmp_path):
    ds = docs()
    b = by(ds)
    b[("role", "implementer")]["tools"] = ["ghost-tool"]       # 固定的 v1 指向不存在的工具
    repin(ds)
    role2 = new_version(b[("role", "implementer")], tools=["unit-test"])
    t = load_tree(write(tmp_path, ds + [role2]))
    assert any("找不到 tool ghost-tool" in e for e in t.errors), t.errors


def test_dependency_that_exists_but_is_not_pinned_is_reported_as_unpinned(tmp_path):
    ds = docs()
    b = by(ds)
    rel = b[("release", "rel-neutral")]
    rel["pins"] = [p for p in rel["pins"] if p["kind"] != "tool"]
    t = load_tree(write(tmp_path, ds))
    assert any("tool:unit-test 沒有被固定" in e for e in t.errors), t.errors


def test_two_versions_of_the_same_id_cannot_both_be_pinned(tmp_path):
    ds = docs()
    b = by(ds)
    tool2 = new_version(b[("tool", "unit-test")])
    rel = b[("release", "rel-neutral")]
    rel["pins"].append({"kind": "tool", "id": "unit-test", "version": 2, "sha256": fl.sha(tool2)})
    t = load_tree(write(tmp_path, ds + [tool2]))
    assert any("重複固定" in e for e in t.errors)


def test_unpinned_garbage_config_files_do_not_block_other_releases(tmp_path):
    """沒被任何 release 固定的設定,只要自己格式合法就不影響別人(格式壞的檔仍是整份不載入)。"""
    ds = docs()
    root = write(tmp_path, ds + [new_version(by(ds)[("role", "implementer")], providers=["nobody"])])
    assert load_tree(root).errors == []


def test_nan_and_infinity_in_routing_budget_are_refused(tmp_path):
    for bad in (float("nan"), float("inf"), float("-inf"), -0.5):
        ds = docs()
        by(ds)[("routing", "default-routing")]["budget"]["max_cost_usd"] = bad
        repin(ds)
        root = tmp_path / f"r{abs(hash(str(bad)))}"
        fl_root = root / "cfg"
        for d in ds:
            p = fl_root / ex.DIRS[d["kind"]] / f"{d['id']}.v{d['version']}.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(d, allow_nan=True), encoding="utf-8")
        assert any("max_cost_usd" in e for e in load_tree(fl_root).errors), bad
    ds = docs()
    by(ds)[("routing", "default-routing")]["budget"]["max_cost_usd"] = 0.25
    repin(ds)
    assert load_tree(write(tmp_path, ds, name="ok")).errors == []
    ds = docs()
    by(ds)[("routing", "default-routing")]["quality_gate"]["min_pass_rate"] = float("nan")
    repin(ds)
    p = tmp_path / "nanrate"
    for d in ds:
        q = p / ex.DIRS[d["kind"]] / f"{d['id']}.v{d['version']}.json"
        q.parent.mkdir(parents=True, exist_ok=True)
        q.write_text(json.dumps(d, allow_nan=True), encoding="utf-8")
    assert any("min_pass_rate" in e for e in load_tree(p).errors)
