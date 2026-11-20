"""工作狀態與事件種類的常數(設計:docs/ops/decisions/ops-core-full-architecture-1024.html 第四節)。

內部一律用英文代號,畫面再用 LABELS_ZH 轉中文。這裡只放資料,沒有邏輯。
"""
from __future__ import annotations

# 主流程:已接收 → 待判讀 → 待派工 → 待接收 → 執行中 → 待驗收 → 已完成
STATES = (
    "received", "to_interpret", "to_dispatch", "awaiting_ack", "running", "to_verify", "done",
    # 分支
    "needs_clarification", "needs_architect", "awaiting_owner", "awaiting_external",
    "needs_revision", "awaiting_deploy_approval", "awaiting_deploy_result",
    "delivery_unknown", "blocked", "needs_handoff", "paused", "cancelled",
)

LABELS_ZH = {
    "received": "已接收", "to_interpret": "待判讀", "to_dispatch": "待派工", "awaiting_ack": "待接收",
    "running": "執行中", "to_verify": "待驗收", "done": "已完成",
    "needs_clarification": "待釐清", "needs_architect": "待架構審理", "awaiting_owner": "等決策者",
    "awaiting_external": "等外部", "needs_revision": "待修改", "awaiting_deploy_approval": "待部署核准",
    "awaiting_deploy_result": "待部署結果", "delivery_unknown": "送達不明", "blocked": "受阻",
    "needs_handoff": "待交接", "paused": "暫停", "cancelled": "已取消",
}

TERMINAL = frozenset({"done", "cancelled"})
ACTIVE = tuple(s for s in STATES if s not in TERMINAL)

# 這些狀態下承辦班正在做事(原班續辦、原班關閉要換班的判斷用)
WORKING_STATES = frozenset({"running", "needs_revision"})

EVENT_TYPES = (
    "request_received", "intake_validated", "interpreted", "clarification_needed", "clarification_provided",
    "dispatched", "receipt", "delivery_unknown", "delivery_resolved",
    "work_delivered", "card_raised", "answer_received", "wait_timeout", "revision_requested",
    "verification_recorded", "verification_concluded",
    "external_step_registered", "external_verified",
    "deploy_ticket_linked", "deploy_approved", "deploy_rejected", "deploy_result",
    "blocker_reported", "blocker_cleared", "escalated", "architect_disposed",
    "handoff_requested", "handoff_packaged", "handoff_acked", "owner_closed",
    "pause_requested", "resume_requested", "cancel_requested",
    "routing_updated", "command_voided", "command_sending",
)

# 遲到的結果:狀態不對、又沒有可以暫存的有效脈絡時,不報錯,只留歷史(事件照存、工作不變)
LATE_TOLERANT = frozenset({
    "work_delivered", "answer_received", "deploy_approved", "deploy_rejected", "deploy_result",
    "external_verified", "verification_recorded",
})

# 「有效但現在套不上」的事件:工作被暫停 / 交接 / 受阻 / 架構審理蓋住時,如果它對應的等待還開著,
# 就**排進工作檔的 deferred 佇列**(事件算 applied),等回到那個等待狀態時自動續辦。
# 不能只記歷史:歷史事件的去重鍵已被消耗,AI 重送會被擋。
DEFERRABLE = {
    "answer_received": frozenset({"awaiting_owner"}),
    "external_verified": frozenset({"awaiting_external"}),
    "deploy_approved": frozenset({"awaiting_deploy_approval"}),
    "deploy_rejected": frozenset({"awaiting_deploy_approval"}),
    "deploy_result": frozenset({"awaiting_deploy_result"}),
}

# 會「蓋住」另一個狀態的狀態:進入時把原狀態推進 resume_stack,離開時彈回(審查 ③:單一欄位存不了多層)。
OVERLAY_STATES = frozenset({
    "paused", "blocked", "needs_architect", "awaiting_owner", "awaiting_external", "needs_handoff",
    "awaiting_deploy_approval", "awaiting_deploy_result",
})
# 承辦班必須在線才有意義的狀態
NEED_OWNER_STATES = frozenset({"running", "needs_revision", "awaiting_ack"})

# 誰能提交哪種事件。沒列的 = 任何來源都行。AI 班(session)不能自己核准、答卡、驗收、取消。
SOURCE_KINDS = ("entry", "architect", "session", "runtime", "system", "verifier")
AUTHORITY = {
    # 入口(決策者 的話 / 卡答案 / 本機頁)與架構班:需求、決定
    "request_received": {"entry", "architect", "system"},
    "intake_validated": {"entry", "architect", "system"},
    "clarification_provided": {"entry", "architect"},
    "revision_requested": {"entry", "architect"},
    "answer_received": {"entry"},
    "pause_requested": {"entry", "architect"},
    "resume_requested": {"entry", "architect"},
    "cancel_requested": {"entry", "architect"},
    "architect_disposed": {"architect"},
    "blocker_cleared": {"entry", "architect", "system"},
    # 判讀 / 派工 / 交接:AI 判讀、架構班或程式
    "interpreted": {"session", "architect", "system"},
    "clarification_needed": {"session", "architect", "system"},
    "dispatched": {"architect", "system"},
    "handoff_requested": {"session", "architect", "system", "runtime"},
    "handoff_packaged": {"architect", "system"},
    "handoff_acked": {"session"},
    # 承辦班(AI)只能交成果、提出卡 / 受阻 / 升級 / 外部步驟 / 部署票申請
    "work_delivered": {"session"},
    "card_raised": {"session", "architect"},
    "blocker_reported": {"session", "architect"},
    "escalated": {"session", "architect"},
    "external_step_registered": {"session"},
    "deploy_ticket_linked": {"session", "architect", "system"},
    # 驗收:獨立驗證者,不是產出者
    "verification_recorded": {"verifier", "system"},
    "verification_concluded": {"verifier", "system"},
    "external_verified": {"verifier", "system", "runtime"},
    # 部署票制(既有核准)與執行程式
    "deploy_approved": {"entry", "system"},
    "deploy_rejected": {"entry", "system"},
    "deploy_result": {"system", "runtime"},
    # 執行層 / 儲存層自己產生的事件
    "receipt": {"runtime", "system"},
    "delivery_unknown": {"runtime", "system"},
    "delivery_resolved": {"runtime", "system"},
    "command_voided": {"runtime", "system"},
    "owner_closed": {"runtime", "system"},
    "wait_timeout": {"runtime", "system"},
    "routing_updated": {"system", "architect", "runtime"},
    "command_sending": {"runtime", "system"},
}

COMMAND_KINDS = ("dispatch", "deliver_answer", "resume_owner", "prepare_handoff", "remind_architect")
# 命令生命週期(審查班 第四審:核心帳本與儲存層用同一套明確的狀態,核心看得到「送出中」)
#   pending 還沒送(儲存層還能撤銷)→ sending 送出中(已交給 sender,結果未回,不能撤銷、不能當未送)→
#   delivered 已送到並被收下 / failed 送出失敗或承辦關閉 / rejected 被拒 / unknown 送達不明(要查證)→
#   查證:delivered / failed / not_delivered(確認沒送到:可同命令 id 重排回 pending,或不重排而作廢)
#   voided 送出前就被撤銷;cancel_requested(僅帳本)= 要求撤銷,已送出的留著等結果核對
LEDGER = ("pending", "sending", "unknown", "delivered", "not_delivered", "failed", "rejected", "voided", "cancel_requested")
# 命令實體送出狀態(執行器管):和帳本同一組名字,沒有 not_delivered / cancel_requested
COMMAND_STATES = ("pending", "sending", "unknown", "delivered", "failed", "rejected", "voided")
LEDGER_IN_FLIGHT = ("sending", "unknown")           # 已送出、結果未回:保留原綁定,確認結果後才結算
LEDGER_FINAL = ("delivered", "not_delivered", "failed", "rejected", "voided")
RECEIPT_OUTCOMES = ("accepted", "rejected", "failed", "owner_closed")
