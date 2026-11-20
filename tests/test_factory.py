"""包 2:Factory-as-Code 最小載入器 —— 有效配置可重現;壞的控制設定停止派工、沿用上一份有效版本。"""
import copy
import json
from pathlib import Path

import pytest

from ops_core.core import factory_loader as fl
from ops_core.core.factory_loader import ConfigError, ConfigGate, check_dispatchable, effective_permissions, load_tree, resolve_release
from fakes import ScriptedSender
from ops_core.runtime.dispatcher import dispatch_once
from ops_core.runtime.store import OpsStore, StoreError
from test_store import Drv, clock

from ops_core.factory.examples import neutral_example as ex

COMMITTED = Path(ex.__file__).resolve().parent / "neutral"


def write(tmp_path, docs=None, name="cfg"):
    return ex.write_example(tmp_path / name, docs)


def docs_with(mutator):
    docs = copy.deepcopy(ex.build_docs())
    mutator({(d["kind"], d["id"]): d for d in docs}, docs)
    return docs


def repin(docs):
    """改完內容後重新發布(重算 pins),讓「內容改了但 pin 沒改」之外的錯誤單獨浮現。"""
    by = {(d["kind"], d["id"]): d for d in docs}
    rel = by[("release", "rel-neutral")]
    for p in rel["pins"]:
        p["sha256"] = fl.sha(by[(p["kind"], p["id"])])
    return docs


# ============================================================ 範例與可重現
class TestReproducible:
    def test_committed_neutral_example_loads_clean_and_matches_generator(self, tmp_path):
        t = load_tree(COMMITTED)
        assert t.errors == []
        fresh = load_tree(write(tmp_path))
        assert resolve_release(t, "rel-neutral").hash == resolve_release(fresh, "rel-neutral").hash

    def test_same_config_same_hash_every_time(self):
        hs = {resolve_release(load_tree(COMMITTED), "rel-neutral").hash for _ in range(5)}
        assert len(hs) == 1

    def test_formatting_and_file_order_do_not_change_the_hash(self, tmp_path):
        a = write(tmp_path, name="a")
        b = tmp_path / "b"
        for doc in reversed(ex.build_docs()):                 # 反序寫、縮排不同、鍵順序不同
            p = b / ex.DIRS[doc["kind"]] / f"{doc['id']}.v{doc['version']}.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(dict(reversed(list(doc.items()))), ensure_ascii=False, indent=4), encoding="utf-8")
        assert resolve_release(load_tree(a), "rel-neutral").hash == resolve_release(load_tree(b), "rel-neutral").hash

    def test_content_change_without_republishing_is_refused(self, tmp_path):
        docs = docs_with(lambda m, d: m[("workflow", "generic-work")]["stages"][4].update(timeout_s=7200))
        t = load_tree(write(tmp_path, docs))
        assert any("sha256 不同" in e for e in t.errors)
        with pytest.raises(ConfigError):
            resolve_release(t, "rel-neutral")

    def test_republished_change_gives_a_different_hash_and_old_hash_still_reproducible(self, tmp_path):
        h1 = resolve_release(load_tree(COMMITTED), "rel-neutral").hash
        docs = repin(docs_with(lambda m, d: m[("workflow", "generic-work")]["stages"][4].update(timeout_s=7200)))
        h2 = resolve_release(load_tree(write(tmp_path, docs)), "rel-neutral").hash
        assert h1 != h2
        assert resolve_release(load_tree(COMMITTED), "rel-neutral").hash == h1

    def test_snapshot_hash_roundtrip_and_tamper(self):
        eff = resolve_release(load_tree(COMMITTED), "rel-neutral")
        snap = fl.snapshot(eff)
        assert fl.snapshot_hash(snap) == snap["hash"] == eff.hash
        snap["config"]["routing"]["budget"]["max_seconds"] = 1
        assert fl.snapshot_hash(snap) != snap["hash"]

    def test_effective_config_contains_everything_the_release_pins(self):
        eff = resolve_release(load_tree(COMMITTED), "rel-neutral")
        assert set(eff.config["roles"]) == {"implementer"} and set(eff.config["providers"]) == {"fake-provider"}
        assert eff.config["workflow"]["id"] == "generic-work" and eff.config["routing"]["fallback"] == "queue"
        assert len(eff.pins) == 6

    def test_neutral_example_has_no_project_specific_names(self):
        from ops_core.release_check import scan_text
        text = "".join(p.read_text(encoding="utf-8") for p in COMMITTED.rglob("*.json")).lower()
        assert scan_text(text) == []


# ============================================================ 嚴格驗證
BAD = {
    "unknown_key": (lambda m, d: m[("provider", "fake-provider")].update(secret_flag=True), "不允許的欄位"),
    "missing_field": (lambda m, d: m[("provider", "fake-provider")].pop("harness"), "缺必填欄位"),
    "wrong_schema": (lambda m, d: m[("tool", "unit-test")].update(schema="x"), "schema"),
    "bad_version": (lambda m, d: m[("tool", "unit-test")].update(version=0), "version"),
    "unknown_cap": (lambda m, d: m[("role", "implementer")].update(needs=["read", "root"]), "needs"),
    "tool_command_key": (lambda m, d: m[("tool", "unit-test")].update(input_schema={"command": "rm -rf /"}), "可執行字串"),
    "tool_nested_shell": (lambda m, d: m[("tool", "unit-test")].update(input_schema={"a": [{"Shell": "x"}]}), "可執行字串"),
    "tool_no_validator": (lambda m, d: m[("tool", "unit-test")].update(validator_id=""), "validator_id"),
    "tool_needs_undeclared": (lambda m, d: m[("tool", "unit-test")].update(needs=["read", "network"]), "沒宣告"),
    "role_missing_tool": (lambda m, d: m[("role", "implementer")].update(tools=["ghost"]), "找不到 tool"),
    "role_missing_provider": (lambda m, d: m[("role", "implementer")].update(providers=["ghost"]), "找不到 provider"),
    "role_missing_prompt": (lambda m, d: m[("role", "implementer")].update(prompt="ghost"), "找不到 prompt"),
    "prompt_bad_hash": (lambda m, d: m[("prompt", "p-implementer")].update(text_sha256="abc"), "text_sha256"),
    "routing_fallback_not_queue": (lambda m, d: m[("routing", "default-routing")].update(fallback="any"), "queue"),
    "routing_unexplainable_order": (lambda m, d: m[("routing", "default-routing")].update(order=["cost", "quality"]), "order"),
    "routing_gate_range": (lambda m, d: m[("routing", "default-routing")]["quality_gate"].update(min_pass_rate=1.5), "min_pass_rate"),
    "routing_negative_cost": (lambda m, d: m[("routing", "default-routing")]["budget"].update(max_cost_usd=-1), "max_cost_usd"),
    "routing_unknown_candidate": (lambda m, d: m[("routing", "default-routing")].update(candidates=["ghost"]), "找不到 provider"),
    "wf_unreachable": (lambda m, d: m[("workflow", "generic-work")]["stages"].append({"id": "island", "next": ["done"]}), "不可達"),
    "wf_dead_end": (lambda m, d: m[("workflow", "generic-work")]["stages"][2].update(next=[]), "沒有出口"),
    "wf_loop_without_exit": (lambda m, d: m[("workflow", "generic-work")]["stages"].extend(
        [{"id": "l1", "next": ["l2"]}, {"id": "l2", "next": ["l1"]}]) or m[("workflow", "generic-work")]["stages"][2].update(next=["work", "l1"]), "到不了任何終局"),
    "wf_missing_acceptance": (lambda m, d: m[("workflow", "generic-work")]["stages"][5].pop("gate"), "缺驗收"),
    "wf_bypass_acceptance": (lambda m, d: m[("workflow", "generic-work")]["stages"][3].update(next=["verify", "ask_human", "done"]), "缺驗收"),
    "wf_wait_without_timeout": (lambda m, d: m[("workflow", "generic-work")]["stages"][4].pop("timeout_s"), "timeout_s"),
    "wf_wait_without_action": (lambda m, d: m[("workflow", "generic-work")]["stages"][4].pop("on_timeout"), "on_timeout"),
    "wf_timeout_auto_approve": (lambda m, d: m[("workflow", "generic-work")]["stages"][4].update(on_timeout="approve"), "不可自動同意"),
    "wf_next_missing": (lambda m, d: m[("workflow", "generic-work")]["stages"][0].update(next=["nowhere"]), "不存在"),
    "wf_terminal_has_next": (lambda m, d: m[("workflow", "generic-work")]["stages"][6].update(next=["intake"]), "不該有 next"),
    "wf_role_missing": (lambda m, d: m[("workflow", "generic-work")]["stages"][3].update(role="ghost"), "role ghost"),
    "release_no_approval": (lambda m, d: m[("release", "rel-neutral")].update(approved_by=""), "approved_by"),
    "release_dependency_not_pinned": (lambda m, d: m[("release", "rel-neutral")]["pins"].pop(3), "依賴不齊"),
    "release_extra_pin": (lambda m, d: m[("release", "rel-neutral")]["pins"].append(
        {"kind": "provider", "id": "other", "version": 1, "sha256": "x"}), "pins"),
    "release_pin_to_nothing": (lambda m, d: m[("release", "rel-neutral")]["pins"][0].update(version=9), "不存在"),
    "release_bad_selects": (lambda m, d: m[("release", "rel-neutral")].update(selects={"workflow": "generic-work"}), "selects"),
    "duplicate_id_version": (lambda m, d: d.append(copy.deepcopy(m[("tool", "unit-test")])), "重複"),
}


@pytest.mark.parametrize("name", sorted(BAD))
def test_bad_control_config_is_refused_and_halts_dispatch(tmp_path, name):
    mutate, fragment = BAD[name]
    docs = copy.deepcopy(ex.build_docs())
    by = {(d["kind"], d["id"]): d for d in docs}
    mutate(by, docs)
    if not name.startswith("release_"):
        repin(docs)                    # 內容改了就重新發布,讓這個錯誤單獨被抓到
    if name == "duplicate_id_version":
        # 重複 = 同 kind/id/version 兩份檔;寫成兩個檔名
        extra = docs.pop()
        write(tmp_path, docs)
        p = tmp_path / "cfg" / "tools" / "copy.json"
        p.write_text(json.dumps(extra), encoding="utf-8")
    else:
        write(tmp_path, docs)
    t = load_tree(tmp_path / "cfg")
    assert t.errors, name
    assert any(fragment in e for e in t.errors), (name, t.errors)
    g = ConfigGate(tmp_path / "cfg", "rel-neutral")
    assert not g.can_dispatch() and g.halted and g.errors
    with pytest.raises(ConfigError):
        g.config_hash()


def test_garbage_files_and_folders(tmp_path):
    root = write(tmp_path)
    (root / "tools" / "broken.json").write_text("{not json", encoding="utf-8")
    (root / "mystery").mkdir()
    (root / "roles" / "list.json").write_text("[]", encoding="utf-8")
    t = load_tree(root)
    joined = "\n".join(t.errors)
    assert "不是 JSON" in joined and "不認得的資料夾" in joined and "不是物件" in joined


def test_kind_in_wrong_folder(tmp_path):
    root = write(tmp_path)
    doc = json.loads((root / "tools" / "unit-test.v1.json").read_text(encoding="utf-8"))
    (root / "roles" / "oops.json").write_text(json.dumps(doc), encoding="utf-8")
    assert any("放在 roles/" in e for e in load_tree(root).errors)


def test_missing_root_is_an_error_not_an_empty_permissive_config(tmp_path):
    t = load_tree(tmp_path / "nope")
    assert t.errors and not t.configs
    g = ConfigGate(tmp_path / "nope", "rel-neutral")
    assert not g.can_dispatch()


def test_unknown_release_id_fails(tmp_path):
    g = ConfigGate(COMMITTED, "rel-ghost")
    assert not g.can_dispatch() and "rel-ghost" in g.errors[0]


# ============================================================ 閘門:停新派工、沿用上一份
class TestGate:
    def test_valid_config_allows_dispatch(self):
        g = ConfigGate(COMMITTED, "rel-neutral")
        assert g.can_dispatch() and g.config_hash() == resolve_release(load_tree(COMMITTED), "rel-neutral").hash

    def test_breaking_then_fixing_the_config(self, tmp_path):
        root = write(tmp_path)
        g = ConfigGate(root, "rel-neutral")
        good = g.config_hash()
        p = root / "routing" / "default-routing.v1.json"
        orig = p.read_text(encoding="utf-8")
        doc = json.loads(orig)
        doc["fallback"] = "any"                          # 弄壞
        p.write_text(json.dumps(doc), encoding="utf-8")
        assert g.reload() is False
        assert g.halted and not g.can_dispatch()
        assert g.current.hash == good                    # 上一份有效版本還留著(給查詢 / 在途工作用)
        with pytest.raises(ConfigError):
            g.config_hash()                              # 但不能再拿它派新工
        p.write_text(orig, encoding="utf-8")             # 修好
        assert g.reload() and g.can_dispatch() and g.config_hash() == good

    def test_deleting_a_file_halts_it_does_not_loosen(self, tmp_path):
        root = write(tmp_path)
        g = ConfigGate(root, "rel-neutral")
        (root / "tools" / "unit-test.v1.json").unlink()
        assert g.reload() is False and not g.can_dispatch()

    def test_unreadable_file_halts(self, tmp_path):
        root = write(tmp_path)
        g = ConfigGate(root, "rel-neutral")
        (root / "workflows" / "generic-work.v1.json").write_bytes(b"\xff\xfe\x00bad")
        assert g.reload() is False and not g.can_dispatch()

    def test_republish_gives_new_hash_after_reload(self, tmp_path):
        root = write(tmp_path)
        g = ConfigGate(root, "rel-neutral")
        h1 = g.config_hash()
        ex.write_example(root, repin(docs_with(lambda m, d: m[("workflow", "generic-work")]["stages"][4].update(timeout_s=999))))
        assert g.reload() and g.config_hash() != h1


class TestDispatcherHonoursGate:
    def test_halted_gate_holds_new_dispatch_but_not_answers_to_running_work(self, tmp_path, db):
        root = write(tmp_path)
        gate = ConfigGate(root, "rel-neutral")
        s = OpsStore(db, require_trusted_source=False)
        a, b = Drv(s, "A"), Drv(s, "B")
        a.to_dispatched(run="run-A")
        dispatch_once(s, ScriptedSender(), clock, gate=gate)                       # A 正常派出,進入 running
        assert a.state == "running"
        a.ok("card_raised", {"card_id": "c1", "req_version": 1})
        b.to_dispatched(run="run-B")                                                # B 的派工待送
        a.ok("answer_received", {"card_id": "c1", "req_version": 1, "answer_ref": "x", "verified": True})   # A 的答案待送
        (root / "routing" / "default-routing.v1.json").write_text("{}", encoding="utf-8")
        assert gate.reload() is False
        sender = ScriptedSender()
        res = dispatch_once(s, sender, clock, limit=10, gate=gate)
        kinds = [c[2] for c in sender.calls]
        assert kinds == ["deliver_answer"] and len(res) == 1                        # 只送答案,不送新派工
        assert b.state == "awaiting_ack" and s.commands(item_id="B")[0]["state"] == "pending"
        assert a.state == "running"
        # 修好 → 補送
        ex.write_example(root)
        assert gate.reload()
        dispatch_once(s, sender, clock, limit=10, gate=gate)
        assert [c[2] for c in sender.calls] == ["deliver_answer", "dispatch"] and b.state == "running"
        s.close()


# ============================================================ 權限
class TestPermissions:
    ALL3 = ["read", "write", "search"]

    def test_intersection(self):
        assert effective_permissions({"read", "write"}, {"read", "search"}, {"read", "write", "search"}, {"read"}) == {"read"}
        assert effective_permissions([], ["read"], ["read"], ["read"]) == set()

    def eff(self):
        return resolve_release(load_tree(COMMITTED), "rel-neutral")

    def test_dispatchable_when_everything_covers_the_role(self):
        assert check_dispatchable(self.eff(), "implementer", "fake-provider", self.ALL3, self.ALL3) == []

    @pytest.mark.parametrize("policy,grant", [(["read", "search"], ["read", "write", "search"]), (["read", "write", "search"], ["read"]), ([], [])])
    def test_policy_or_grant_short_blocks_dispatch(self, policy, grant):
        errs = check_dispatchable(self.eff(), "implementer", "fake-provider", policy, grant)
        assert errs and "權限不足" in errs[0]

    def test_executor_without_capability_blocks_dispatch(self, tmp_path):
        docs = repin(docs_with(lambda m, d: m[("provider", "fake-provider")].update(capabilities=["read"])))
        eff = resolve_release(load_tree(write(tmp_path, docs)), "rel-neutral")
        errs = check_dispatchable(eff, "implementer", "fake-provider", self.ALL3, self.ALL3)
        assert errs and "write" in errs[0]

    def test_config_cannot_widen_permissions_by_declaring_more_needs(self):
        eff = self.eff()
        assert check_dispatchable(eff, "implementer", "fake-provider", ["read"], ["read", "write", "search", "deploy"])      # 政策只給 read

    def test_unknown_role_or_provider(self):
        eff = self.eff()
        assert check_dispatchable(eff, "ghost", "fake-provider", self.ALL3, self.ALL3)
        assert check_dispatchable(eff, "implementer", "ghost", self.ALL3, self.ALL3)

    def test_provider_not_registered_for_role(self):
        eff = self.eff()
        eff.config["providers"]["p2"] = {"capabilities": ["read", "write", "search"]}      # 配置裡有,但 role 沒登記它
        errs = check_dispatchable(eff, "implementer", "p2", self.ALL3, self.ALL3)
        assert any("沒有登記可用 provider" in e for e in errs)


# ============================================================ 新配置只影響新嘗試
class TestNewConfigOnlyAffectsNewAttempts:
    def test_old_runs_keep_their_config_hash_and_snapshot(self, tmp_path, db):
        root = write(tmp_path)
        gate = ConfigGate(root, "rel-neutral")
        s = OpsStore(db, require_trusted_source=False)
        h1 = gate.config_hash()
        s.save_config(fl.snapshot(gate.current))
        a = Drv(s, "A")
        a.ok("request_received", {"goal": "g", "project": "p", "text_ref": "t"})
        a.ok("intake_validated", {"text_ref": "t"})
        a.ok("interpreted", {"plan": "p", "acceptance": [{"id": "c1", "required": True}]})
        a.ok("dispatched", {"owner_session": "S1", "run_id": "run-A", "config_hash": h1, "input_hash": "i"})
        ex.write_example(root, repin(docs_with(lambda m, d: m[("routing", "default-routing")]["budget"].update(max_seconds=60))))
        assert gate.reload()
        h2 = gate.config_hash()
        assert h2 != h1
        s.save_config(fl.snapshot(gate.current))
        b = Drv(s, "B")
        b.ok("request_received", {"goal": "g", "project": "p", "text_ref": "t"})
        b.ok("intake_validated", {"text_ref": "t"})
        b.ok("interpreted", {"plan": "p", "acceptance": [{"id": "c1", "required": True}]})
        b.ok("dispatched", {"owner_session": "S1", "run_id": "run-B", "config_hash": h2, "input_hash": "i"})
        assert s.get_item("A")["runs"][0]["config_hash"] == h1 and s.get_item("B")["runs"][0]["config_hash"] == h2
        ra, rb = s.task_record("A"), s.task_record("B")
        assert ra["attempts"][0]["config"]["snapshot"]["config"]["routing"]["budget"]["max_seconds"] == 3600
        assert rb["attempts"][0]["config"]["snapshot"]["config"]["routing"]["budget"]["max_seconds"] == 60
        s.close()

    def test_tampered_snapshot_is_not_stored(self, db):
        s = OpsStore(db, require_trusted_source=False)
        snap = fl.snapshot(resolve_release(load_tree(COMMITTED), "rel-neutral"))
        snap["config"]["routing"]["fallback"] = "any"
        with pytest.raises(StoreError):
            s.save_config(snap)
        snap = fl.snapshot(resolve_release(load_tree(COMMITTED), "rel-neutral"))
        assert s.save_config(snap) == snap["hash"] and s.save_config(snap) == snap["hash"]
        assert list(s.configs()) == [snap["hash"]]
        s.close()
