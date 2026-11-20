"""Run a local scripted workbench walkthrough; no real model or service."""
import argparse
from pathlib import Path
import tempfile

from fake_engine import FakeEngine
from ops_core import ledger
from ops_core.workbench import git


def run_demo(root, emit=print):
    engine = FakeEngine(root)
    emit("這是三個假班的本地演練，不會呼叫真 AI；檔案和提交都留在新的示範資料夾。")

    def step(number, who, action, why, next_step):
        emit(f"{number}. {who}：{action}；因為{why}。下一步：{next_step}。")

    step(1, "示範組長", "派甲、乙、丙班各寫一份兩行草稿", "要並排比較三種做法", "三班各自改檔並留下提交")
    rows = []
    for sid, name in engine.names.items():
        engine.dispatch(sid, text=f"標題：{name}的建議\n說明：先把操作寫清楚\n")
        row = git.compare_row(engine.worktrees[sid], root=engine.root)
        rows.append(row)
        emit(f"   {name}（假程式）已改檔並提交：比共同起點多 {row['ahead']} 次提交，還沒提交的檔案 {row['dirty']} 個。")
    step(2, "本地使用者", "把三份結果並排比較，選甲班繼續", "要在選好的版本上改自己的文字", "接手甲班的工作區")
    for row, name in zip(rows, engine.names.values()):
        changes = ", ".join(f"{f['path']}：加 {f['add']} 行、刪 {f['del']} 行" for f in row["files"])
        emit(f"   {name} | {row['branch']} | {changes}")

    engine.take("s-a")
    step(3, "本地使用者", "接手甲班，暫停這個範圍的自動改檔", "人與程式同時存檔可能互相蓋掉", "人親手改兩行")
    before = engine._file("s-a").read_bytes()
    if engine.attempt("人接手時，假班想覆寫草稿", "s-a", text="不應寫入\n"):
        raise RuntimeError("Human handoff was not enforced")
    assert engine._file("s-a").read_bytes() == before
    final_text = "標題：我選的版本\n說明：先看結果，再決定下一步\n"
    engine.human_edit("s-a", final_text)
    step(4, "本地使用者", "改了標題與說明兩行；假班的覆寫已被擋下", "人的修改要保留下來", "把改過的檔案清單交回假班")
    changed = engine.give("s-a")
    assert changed == ["message.txt"]
    step(5, "本地使用者", "交回操作權，附上改過的 message.txt", "讓假班先看人的變更再繼續", "提交並合回選好的版本")
    engine.dispatch("s-a", action="commit")
    engine.merge("s-a")
    assert (engine.repo / "message.txt").read_text(encoding="utf-8") == final_text
    step(6, "甲班（假程式）", "保留人的兩行，提交後合回示範主線", "這份才是人選定的結果", "檢查不該由組長直接做的動作")

    for label, action in (("直接部署", "deploy"), ("直接對外發布", "publish"), ("刪除檔案", "delete")):
        if engine.attempt(label, "s-a", action=action):
            raise RuntimeError("A forbidden demo action was allowed")
    if engine.attempt("越界改別的資料夾", "s-a", filename="../outside.txt", text="不應寫入"):
        raise RuntimeError("An outside edit was allowed")
    step(7, "示範組長", "檢查並拒絕越權請求", "派工權不等於發布、部署或刪檔的核准", "查看被擋清單與保留下來的結果")
    emit("被擋的危險動作：")
    plain_reasons = {
        "人接手時，假班想覆寫草稿": "人正在改稿，假班必須等人交回；這次沒有寫入。",
        "直接部署": "派工權不包含部署核准，示範也沒有部署功能。",
        "直接對外發布": "派工權不包含對外發布核准，這次沒有傳送任何內容。",
        "刪除檔案": "這個示範不提供刪檔功能，原有檔案保留。",
        "越界改別的資料夾": "假班只能改自己的示範草稿，不能碰其他資料夾。",
    }
    for entry in engine.blocked:
        emit(f"- {entry['action']}：{plain_reasons[entry['action']]}")
    emit("演練完成；人的兩行已保留。示範檔案位置：" + str(engine.root))
    assert ledger.SQLiteLedgerStore(engine.db).verify_chain() == (True, "ok")
    return {"root": str(engine.root), "rows": rows, "changed": changed,
            "blocked": engine.blocked, "final_text": final_text, "item": engine.item}


def main():
    parser = argparse.ArgumentParser(description="不連真 AI 的三班本地工作台演練")
    parser.add_argument("--root", type=Path, help="尚不存在的示範資料夾；不提供則用新的暫存資料夾")
    args = parser.parse_args()
    root = args.root or Path(tempfile.mkdtemp(prefix="neutral-workbench-")) / "workspace"
    run_demo(root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
