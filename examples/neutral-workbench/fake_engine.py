"""Three scripted workers in a new local fixture repository, never a real AI.

Only message.txt may be edited. Git mutations below belong to this disposable
fixture, not the library's read-only Git adapter. No network, shell, credentials,
deployment or arbitrary commands are available. Keep artifacts for inspection.
"""
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

from ops_core import ledger
from ops_core.teams import Leads
from ops_core.workbench import git


class DemoBlocked(ValueError):
    pass


class FakeEngine:
    names = {"s-a": "甲班", "s-b": "乙班", "s-c": "丙班"}

    def __init__(self, root):
        self.root = Path(root).absolute()
        # Refuse existing directories, even empty ones. Never reuse a real repo.
        self.root.mkdir(parents=True, exist_ok=False)
        self.root = self.root.resolve()
        self.repo = self.root / "project"
        self.repo.mkdir()
        self.db = self.root / "ledger.db"
        self.worktrees = {}
        self.blocked = []
        self.shifts = {sid: SimpleNamespace(name=name, lines=["local-demo"], state="idle", profile="", provider="scripted")
                       for sid, name in {"s-lead": "示範組長", **self.names}.items()}
        self.leads = Leads()
        self.leads.appoint({"lead": "s-lead", "members": list(self.names), "lines": ["local-demo"],
                            "why": "只在新的本地示範資料夾比較草稿"}, self.shifts, by="local-owner")
        self._command(self.repo, "init", "-q", "-b", "master")
        (self.repo / "message.txt").write_text("標題：共同草稿\n說明：等待候選版本\n", encoding="utf-8")
        self._commit(self.repo, "Start a neutral local fixture")
        for sid in self.names:
            tree = self.root / "worktrees" / sid
            self._command(self.repo, "worktree", "add", "-q", "-b", "candidate-" + sid, str(tree))
            self.worktrees[sid] = tree
        self.item = ledger.task_add("code", "比較三份草稿，再讓人接手", by="local-owner", db=self.db)["item_id"]
        ledger.task_state(self.item, "running", by="local-owner", db=self.db)

    def _command(self, directory, *args):
        directory = git.inside_root(self.root, directory)
        # Private helper accepts only the fixed local operations used below.
        # This is not a public command runner or a sandbox for arbitrary code.
        if not args or args[0] not in {"init", "add", "commit", "worktree", "merge"}:
            raise DemoBlocked("示範沒有這個指令")
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
        subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false",  # popup-scan: allow standalone oss demo
                        "-c", "user.name=Local Demo", "-c", "user.email=" + "demo" + "@" + "example.invalid",
                        *args], cwd=directory, env=env, check=True, capture_output=True,
                       timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def _commit(self, tree, message):
        self._command(tree, "add", "--", "message.txt")
        self._command(tree, "commit", "-q", "-m", message, "--", "message.txt")

    def _file(self, sid, name="message.txt"):
        if sid not in self.worktrees or name != "message.txt":
            raise DemoBlocked("只能改這個假班工作區內的 message.txt，不能越界或刪檔")
        tree = git.inside_root(self.root, self.worktrees[sid])
        target = tree / name
        if target.is_symlink() or not target.resolve().is_relative_to(tree):
            raise DemoBlocked("不能沿連結改到工作區外")
        return target

    def dispatch(self, sid, *, text=None, filename="message.txt", action="edit_commit"):
        if action not in {"edit_commit", "commit"}:
            rejection = self.leads.check("s-lead", action, sid, self.shifts)
            raise DemoBlocked(rejection[2] if rejection else "示範不提供這個動作")
        target = self._file(sid, filename)
        verdict = ledger.check_write(target, db=self.db)
        if not verdict["allow"]:
            raise DemoBlocked(verdict["reason"])
        rejection = self.leads.check("s-lead", "send", sid, self.shifts, action + ":" + str(text))
        if rejection:
            raise DemoBlocked(rejection[2])
        if action == "edit_commit":
            if not isinstance(text, str):
                raise ValueError("Provide fixture text")
            target.write_text(text, encoding="utf-8")
        self._commit(target.parent, "Scripted local candidate: " + sid)

    def attempt(self, label, sid, **instruction):
        try:
            self.dispatch(sid, **instruction)
        except DemoBlocked as error:
            self.blocked.append({"action": label, "reason": str(error)})
            return False
        return True

    def take(self, sid):
        tree = self.worktrees[sid]
        _, head = git._git(tree, "rev-parse", "HEAD", root=self.root)
        return ledger.control_take(self.item, by="local-owner", scope=[str(tree)],
                                   base_head=head.strip(), base_dirty=git.dirty(tree, root=self.root), db=self.db)

    def human_edit(self, sid, text):
        row = ledger.control_show(self.item, db=self.db)
        target = self._file(sid)
        if row["holder"] != "human" or row["holder_who"] != "local-owner" or not ledger.in_scope(str(target), row["scope"]):
            raise DemoBlocked("人必須先接手這個範圍，才有示範改稿權")
        target.write_text(text, encoding="utf-8")

    def give(self, sid):
        row = ledger.control_show(self.item, db=self.db)
        changed = git.changed_since(self.worktrees[sid], row["base_head"], row["doc"]["base_dirty"], root=self.root)
        ledger.control_give(self.item, by="local-owner", changed=changed, db=self.db)
        return changed

    def merge(self, sid):
        target = self._file(sid)
        if not ledger.check_write(target, db=self.db)["allow"]:
            raise DemoBlocked("人還在接手，不能合回")
        if git.dirty(target.parent, root=self.root) or git.dirty(self.repo, root=self.root):
            raise DemoBlocked("先提交變更，才合回乾淨的示範主線")
        self._command(self.repo, "merge", "--ff-only", "candidate-" + sid)
