"""開卡門檻(決策者 10-25 05:20–05:24):不是想問就能問。

開「要 決策者 決定」的卡,只准有六種理由;班對架構班喊「卡住」(blocker_reported / escalated)再多兩種(沒權限、缺資料)。
理由 + 證據由程式驗;驗不過 → 不開卡、事件記成 rejected(reason = `card_gate:<代碼>`),由入口層把 `return_notice()` 退回給提案的人
(= 「自己做到底再交件」)。

兩段驗證,核心保持純函式(核心不碰外面的世界):
  1. 形狀檢查 `check_shape`(不需要外部資料):欄位型別、金額 > 0、收款方非空、附件至少 2 張不同的圖、…… 核心(engine)自己也會再檢查一次;
  2. 世界檢查 `check_world`(需要外部事實):對外出口清單、部署對象清單、被推翻的卡號 / 規矩條目存不存在、路徑存不存在、是否在 git。
     由儲存層 / 入口層帶著 `World` 呼叫(`OpsStore(world=…)`);**沒有 World 就當驗不過(fail closed)**,不是放行。

工作可以不開這道門(`policy.card_gate` 預設 False,舊資料與影子匯入照舊);入口層建新工作時要設成 True。
"""
from __future__ import annotations

import math
import posixpath
import re
from datetime import date
from dataclasses import dataclass, field
from typing import Callable

# ---------------------------------------------------------------- 理由
CARD_REASONS = ("spend", "publish", "deploy", "reverse_direction", "pick_look_or_hands_on", "irreversible", "new_large_work")
BLOCK_REASONS = ("no_permission", "missing_data") + CARD_REASONS
REASON_ZH = {
    "spend": "花錢(金額 > 0、收款方)", "publish": "對外發布(目標在對外出口清單)", "deploy": "部署(對象在 deploy-targets.json)",
    "reverse_direction": "改方向(指得出被推翻的卡號 / 規矩條目,而且存在)", "pick_look_or_hands_on": "挑長相 / 親手試(附件至少 2 張圖)",
    "irreversible": "不可逆(路徑存在而且不在 git)", "no_permission": "沒權限", "missing_data": "缺資料(已經找過哪裡)",
    "new_large_work": "開新大件(超過半天或跨專案；附提案卡號或 決策者 原話與日期)",
}
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif")
GATED_EVENTS = {"card_raised": CARD_REASONS, "blocker_reported": BLOCK_REASONS, "escalated": BLOCK_REASONS}
ASK_VERDICTS = ("should", "should_not")           # 決策者 答卡時記的『這題該不該問』:該 / 不該


@dataclass
class World:
    """外部事實的唯讀檢視。入口層建;核心與測試用 data-driven 版本。每個 callable 都不准有副作用。"""
    publish_targets: frozenset = frozenset()
    deploy_targets: frozenset = frozenset()
    ref_exists: Callable[[str], bool] = field(default=lambda ref: False)
    path_exists: Callable[[str], bool] = field(default=lambda p: False)
    # 三態:True = 確定在 git 裡;False = 確定沒追蹤;None = 查詢失敗 / 不知道(不是『不在 git』,不放行)
    path_in_git: Callable[[str], "bool | None"] = field(default=lambda p: True)       # 預設保守:不知道就當在 git 裡(= 可還原 = 不算不可逆)
    # 解析後的檔案身分(realpath / inode):別名、`./`、`..`、符號連結、硬連結、junction 指到同一個檔就回同一個值;不存在回 None
    path_identity: "Callable[[str], str | None] | None" = None
    # 對外出口設定檔損毀 / 格式不對時填原因:此時 publish 一律拒絕(設定錯誤),**不退回預設清單**
    outlets_error: "str | None" = None
    proposal_exists: Callable[[str], bool] = field(default=lambda ref: False)

    def identity(self, p: str):
        if self.path_identity is not None:
            return self.path_identity(p)
        return _norm_path(p) if self.path_exists(p) else None                  # 沒給身分函式:退回詞面正規化(測試 / 靜態世界)


# ---------------------------------------------------------------- 形狀
def _nonempty_str(x) -> bool:
    return isinstance(x, str) and bool(x.strip())


def _number(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


QUOTE_MIN_CHARS = 8          # 決策者 原話至少幾個字(審 P2-3:太短 = 隨便寫一句就過)
QUOTE_MAX_AGE_DAYS = 14      # 原話日期最多多久以前


def _owner_quote(ev: dict, today: date | None = None) -> bool:
    q = ev.get("owner_quote")
    if not _nonempty_str(q) or len(q.strip()) < QUOTE_MIN_CHARS:
        return False
    try:
        value = ev.get("owner_quote_date")
        if not (isinstance(value, str) and date.fromisoformat(value).isoformat() == value):
            return False
        d, t = date.fromisoformat(value), (today or date.today())
        return (t - d).days <= QUOTE_MAX_AGE_DAYS and d <= t
    except ValueError:
        return False


def _norm_path(p: str) -> str:
    """詞面正規化:反斜線 → 斜線、合併重複斜線、去掉 `./` 與中間的 `x/../`、不分大小寫。(符號連結等『身分』別名由 World.identity 處理)"""
    return posixpath.normpath(re.sub(r"/+", "/", p.strip().replace("\\", "/"))).casefold()


def image_attachments(att) -> list:
    """附件清單 → 不同的圖片路徑(正規化後去重;只認圖片副檔名)。"""
    if not isinstance(att, list):
        return []
    seen, out = set(), []
    for a in att:
        if _nonempty_str(a) and _norm_path(a).endswith(IMAGE_EXTS):
            k = _norm_path(a)
            if k not in seen:
                seen.add(k)
                out.append(a.strip())
    return out


def check_shape(gate, allowed: tuple) -> str | None:
    """形狀檢查。合格回 None;否則回代碼(`no_gate` / `bad_gate` / `unknown_reason` / `bad_evidence:<欄位>`)。"""
    if gate is None:
        return "no_gate"
    if not isinstance(gate, dict):
        return "bad_gate"
    reason = gate.get("reason")
    if not isinstance(reason, str) or reason not in allowed:
        return "unknown_reason"
    ev = gate.get("evidence")
    if not isinstance(ev, dict):
        return "bad_evidence:evidence"
    if reason == "spend":
        if not _number(ev.get("amount")) or ev["amount"] <= 0:
            return "bad_evidence:amount"
        if not _nonempty_str(ev.get("payee")):
            return "bad_evidence:payee"
    elif reason in ("publish", "deploy"):
        if not _nonempty_str(ev.get("target")):
            return "bad_evidence:target"
    elif reason == "reverse_direction":
        if not _nonempty_str(ev.get("supersedes")):
            return "bad_evidence:supersedes"
    elif reason == "pick_look_or_hands_on":
        if len(image_attachments(ev.get("attachments"))) < 2:
            return "bad_evidence:attachments"
    elif reason == "irreversible":
        if not _nonempty_str(ev.get("path")):
            return "bad_evidence:path"
    elif reason == "new_large_work":
        proposal = ev.get("proposal")
        if not (isinstance(proposal, str) and re.fullmatch(r"d-\d{8}-\d+", proposal.strip())) and not _owner_quote(ev):
            return "bad_evidence:proposal_or_owner_quote"
    elif reason == "no_permission":
        if not _nonempty_str(ev.get("what")):
            return "bad_evidence:what"
        if not _nonempty_str(ev.get("blocked_by")):
            return "bad_evidence:blocked_by"
    elif reason == "missing_data":
        if not _nonempty_str(ev.get("what")):
            return "bad_evidence:what"
        tried = ev.get("tried")
        if not (isinstance(tried, list) and any(_nonempty_str(t) for t in tried)):
            return "bad_evidence:tried"
    return None


# ---------------------------------------------------------------- 世界
def check_world(gate: dict, world: World | None) -> str | None:
    """外部事實檢查(gate 已通過 check_shape)。沒有 World 且這個理由需要外部事實 → `no_world`(fail closed)。"""
    reason, ev = gate["reason"], gate["evidence"]
    if reason in ("spend", "no_permission", "missing_data"):
        return None                                   # 純形狀:沒有外部事實可核對
    if reason == "new_large_work":
        if _owner_quote(ev):
            return None
        return None if world and world.proposal_exists(ev["proposal"].strip()) else "proposal_missing"
    if world is None:
        return "no_world"
    if reason == "publish":
        if world.outlets_error:
            return "outlets_config_invalid"
        return None if ev["target"].strip() in world.publish_targets else "publish_target_not_listed"
    if reason == "deploy":
        return None if ev["target"].strip() in world.deploy_targets else "deploy_target_not_registered"
    if reason == "reverse_direction":
        return None if world.ref_exists(ev["supersedes"].strip()) else "ref_missing"
    if reason == "pick_look_or_hands_on":
        ids = []
        for p in image_attachments(ev["attachments"]):
            i = world.identity(p) if world.path_exists(p) else None
            if i is None:
                return "attachment_missing"
            ids.append(i)
        return None if len(set(ids)) >= 2 else "attachments_same_file"          # 按解析後的檔案身分去重,不是看字面路徑
    if reason == "irreversible":
        if not world.path_exists(ev["path"].strip()):
            return "path_missing"
        tracked = world.path_in_git(ev["path"].strip())
        if tracked is None:
            return "git_query_failed"                                          # 查不到 ≠ 不在 git
        return "path_tracked_in_git" if tracked else None
    return "unknown_reason"


def check_event(event: dict, world: World | None) -> str | None:
    """儲存層 / 入口層用:一個要被門檻管的事件(card_raised / blocker_reported / escalated)→ None(放行)或代碼。其他事件不管。"""
    allowed = GATED_EVENTS.get((event or {}).get("type"))
    if allowed is None:
        return None
    gate = (event.get("payload") or {}).get("gate")
    bad = check_shape(gate, allowed)
    return bad or check_world(gate, world)


# ---------------------------------------------------------------- 退回的話
CODE_ZH = {
    "no_gate": "沒有寫理由", "bad_gate": "理由格式不對", "unknown_reason": "理由不在允許的清單內",
    "no_world": "查不到外部事實(沒有可核對的清單),先當作驗不過",
    "publish_target_not_listed": "發布目標不在對外出口清單", "outlets_config_invalid": "對外出口設定檔損毀或格式不對(設定錯誤;不會退回預設清單,先修好設定檔)", "deploy_target_not_registered": "部署對象不在 deploy-targets.json",
    "ref_missing": "指的卡號 / 規矩條目不存在(或不在核定範圍內)", "attachment_missing": "附件圖片不存在",
    "proposal_missing": "找不到這張提案卡(一般決定題不算提案)",
    "attachments_same_file": "兩張圖其實是同一個檔案(別名 / 連結),要兩張不同的圖", "path_missing": "路徑不存在",
    "path_tracked_in_git": "路徑在 git 裡(可還原,不算不可逆)", "git_query_failed": "查不到這個路徑在不在 git(查詢失敗),先當作驗不過",
}


def return_notice(code: str) -> str:
    """退回給提案的人(班或架構班)的標準話。"""
    why = CODE_ZH.get(code)
    if why is None and code.startswith("bad_evidence:"):
        why = f"證據欄位不合格:{code.split(':', 1)[1]}"
    allowed = "、".join(REASON_ZH[r] for r in CARD_REASONS)
    return (f"這張卡沒有開:{why or code}。請自己做到底再交件。只有這七種才能開卡:{allowed}。"
            f"卡住要回報給架構班時,另外只有「沒權限」「缺資料(要寫已經找過哪裡)」可以。"
            f"退回不代表你可以自己花錢、對外發布、部署或做不可逆的事 —— 這些一律還是要先開卡。")
