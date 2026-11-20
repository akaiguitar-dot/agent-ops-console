"""假送出器(測試專用)。第一階段沒有真的 sender。"""
from ops_core.runtime.dispatcher import SendUncertain


class ScriptedSender:
    """按劇本回應。劇本每一項: ('accepted'|'rejected'|'failed'|'owner_closed', reason) 或 'uncertain' 或 'boom'。
    劇本用完後預設 accepted。calls 記每次被送的命令(含 attempts)。"""

    def __init__(self, script=()):
        self.script = list(script)
        self.calls = []

    def send(self, command):
        self.calls.append((command["command_id"], command["attempts"], command["kind"], command["target"]))
        step = self.script.pop(0) if self.script else ("accepted", None)
        if step == "uncertain":
            raise SendUncertain("斷線,不知道對方有沒有收到")
        if step == "boom":
            raise RuntimeError("sender 內部錯誤")
        return step

    @property
    def ids(self):
        return [c[0] for c in self.calls]


class SpySender(ScriptedSender):
    """送出當下核對「現在的工作」:這是**獨立於儲存層 _claim_verdict** 的業務斷言(審查建議:暫停零新送出等)。
    違規只記在 violations(sender 裡丟 AssertionError 會被送出器當成送達不明吞掉)。"""

    OWNER_KINDS = ("dispatch", "deliver_answer", "resume_owner")

    def __init__(self, store, script=()):
        super().__init__(script)
        self.store = store
        self.violations = []

    def send(self, command):
        it = self.store.get_item(command["item_id"])
        cid = command["command_id"]
        if it is None:
            self.violations.append((cid, "工作不存在"))
        else:
            if it["state"] == "paused":
                self.violations.append((cid, "暫停中仍被送出"))
            if it["state"] in ("done", "cancelled"):
                self.violations.append((cid, "終局(完成 / 取消)後仍被送出"))
            if it["commands"].get(cid, {}).get("status") != "sending":
                self.violations.append((cid, f"帳本已是 {it['commands'].get(cid, {}).get('status')} 仍被送出"))
            if command["kind"] in self.OWNER_KINDS:
                rv = command["payload"].get("req_version")
                if rv is not None and rv != it["requirement_version"]:
                    self.violations.append((cid, f"過期版本 v{rv}(現在 v{it['requirement_version']})仍被送出"))
                o = it["owner"]
                if not o or o["session"] != command["target"]:
                    self.violations.append((cid, "承辦已換,仍送給舊班"))
                elif o["closed"]:
                    self.violations.append((cid, "承辦已關閉仍被送出"))
        return super().send(command)
