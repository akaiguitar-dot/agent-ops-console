"""命令送出器:把待送命令交給「注入進來的 sender」,把結果寫回庫。

第一階段完全離線:
  - 預設的 ForbiddenSender 一被呼叫就丟錯(沒有人注入假 sender 就不可能送出任何東西);
  - 測試用的假 sender 在 tests/fakes.py;
  - 任何碰到真出口的程式碼,在 ops_core.runtime.guard.forbid_externals() 底下會直接失敗。

流程:claim(先持久化「送出中」)→ send(交易外)→ 記回執或標送達不明。
中途當機 → 命令停在「送出中」→ 重開時 recover() 一律轉「送達不明」,不盲重送。
"""
from __future__ import annotations

import datetime as dt

from ops_core.core.states import RECEIPT_OUTCOMES

from .guard import ExternalCallBlocked


class SendUncertain(Exception):
    """sender 送出後無法確認對方有沒有收到(斷線、逾時)。"""


class ForbiddenSender:
    """預設 sender。丟的是 BaseException 系的 ExternalCallBlocked,dispatch_once 的 `except Exception` 吞不掉。"""

    def send(self, command):
        raise ExternalCallBlocked("沒有注入 sender:離線核心不會自己對外送任何東西")


def default_clock():
    return dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def dispatch_once(store, sender, clock=default_clock, limit=1, gate=None):
    """送一批待送命令。回傳 [(command_id, 'acked'|'queued'|'failed'|'unknown')]。
    sender 回 ("queued", _) = 收方只排進佇列、這一輪還沒開始:命令標 queued(非終局),之後靠 resolve_unknowns 查證。
    gate(ops_core.core.factory_loader.ConfigGate):設定壞了 → 只擋「新派工」(kind=dispatch),進行中的工作照常收送答案 / 續辦。"""
    results = []
    exclude = ("dispatch",) if (gate is not None and not gate.can_dispatch()) else ()
    for _ in range(max(0, limit)):
        batch = store.claim_pending(1, exclude_kinds=exclude)      # 逐筆 claim、逐筆送:每一筆送出前都重新核對「現在的工作」(中途取消 / 暫停 / 改需求,後面的就不會送)
        if not batch:
            break
        c = batch[0]
        try:
            outcome, reason = sender.send(c)
        except Exception:            # SendUncertain 或任何不明例外:保守當作送達不明
            store.mark_unknown(c["command_id"], c["attempts"], clock())
            results.append((c["command_id"], "unknown"))
            continue
        if outcome == "queued" and hasattr(store, "mark_queued"):
            store.mark_queued(c["command_id"], c["attempts"], clock())
            results.append((c["command_id"], "queued"))
            continue
        if outcome not in RECEIPT_OUTCOMES:
            store.mark_unknown(c["command_id"], c["attempts"], clock())
            results.append((c["command_id"], "unknown"))
            continue
        store.finish_command(c["command_id"], c["attempts"], outcome, reason, clock())
        results.append((c["command_id"], "acked" if outcome == "accepted" else "failed"))
    return results


def resolve_unknowns(store, lookup, clock=default_clock):
    """查證所有送達不明(unknown)與已入列未開始(queued,第 15 段二)的命令。
    lookup(command)→'delivered'|'not_delivered'|'failed'|None(還是不知道,保持原狀)。"""
    out = []
    for c in store.commands(state="unknown"):
        ans = lookup(c)
        if ans in ("delivered", "not_delivered", "failed"):
            store.resolve_unknown(c["command_id"], ans, clock(), reason="lookup")
            out.append((c["command_id"], ans))
    if hasattr(store, "resolve_queued"):
        for c in store.commands(state="queued"):
            ans = lookup(c)
            if ans in ("delivered", "not_delivered", "failed"):
                store.resolve_queued(c["command_id"], ans, clock(), reason="lookup")
                out.append((c["command_id"], ans))
    return out
