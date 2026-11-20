"""共用 ID 契約:工作、需求版、成果版、命令與回執。只用標準庫。

工作 id 由 make_work_id() 產生;需求版為正整數;成果版為 bundle_hash 的 SHA-256。
命令 id 為 cmd:<event_id>:<n>;回執 id 由命令、收方及序號決定。
SHIFT_ID 提供可選的 s-<8 hex> 執行者識別格式,不依賴特定引擎或排程設定。
"""
from __future__ import annotations

import hashlib
import re
import secrets
import time

SHIFT_ID = re.compile(r"^s-[0-9a-f]{8}$")
WORK_ID = re.compile(r"^W-[a-z0-9][a-z0-9-]{0,40}-\d{8}-[0-9a-f]{6}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
COMMAND_ID = re.compile(r"^cmd:(?P<event>[^:\s]{1,200}):(?P<n>[1-9]\d{0,3})$")
# 外部引用(收工詞、審查紀錄、部署票):W-…@r3 = 某需求版;W-…@r3#<64hex> = 某需求版下的某成果版
WORK_REF = re.compile(r"^(?P<work>[^@#\s]{1,120})@r(?P<rv>[1-9]\d{0,5})(?:#(?P<bundle>[0-9a-f]{64}))?$")


class IdError(ValueError):
    pass


def make_work_id(line: str, day: str | None = None) -> str:
    """新工作:W-<工作線>-<YYYYMMDD>-<6 hex 隨機>。既有 ops-core item_id 保留原樣、不改名。"""
    day = day or time.strftime("%Y%m%d")
    wid = f"W-{line}-{day}-{secrets.token_hex(3)}"
    if not WORK_ID.match(wid):
        raise IdError(f"工作線 id 不合格:{line!r}")
    return wid


def work_ref(work_id: str, req_version: int, bundle: str | None = None) -> str:
    if not work_id or "@" in work_id or "#" in work_id or not isinstance(req_version, int) or req_version < 1:
        raise IdError("work_ref 需要工作 id 與 ≥1 的需求版")
    if bundle is not None and not HEX64.match(bundle):
        raise IdError("成果版必須是 64 位小寫 hex(ops_core.core.bundle.bundle_hash)")
    return f"{work_id}@r{req_version}" + (f"#{bundle}" if bundle else "")


def parse_work_ref(ref: str) -> dict:
    m = WORK_REF.match(ref or "")
    if not m:
        raise IdError(f"不是工作引用:{(ref or '')[:60]!r}")
    return {"work_id": m["work"], "req_version": int(m["rv"]), "bundle": m["bundle"]}


def command_id(event_id: str, n: int) -> str:
    """跟 core/engine.py new_command 同一個格式;只有正本(ops-core store)在套用事件時產生。"""
    cid = f"cmd:{event_id}:{n}"
    if not COMMAND_ID.match(cid):
        raise IdError("命令 id 不合格")
    return cid


def receipt_id(command_id_: str, receiver: str, receiver_seq: int | str) -> str:
    """回執 id 由「命令 + 收方 + 收方自己的序號」決定:同一份回執重送 = 同 id(receipts 表主鍵擋重複)。"""
    if not COMMAND_ID.match(command_id_ or ""):
        raise IdError("回執要指向合格的命令 id")
    h = hashlib.sha256(f"{command_id_}|{receiver}|{receiver_seq}".encode("utf-8")).hexdigest()[:24]
    return f"rcpt:{h}"


def binding_ok(record: dict, current: dict) -> tuple[bool, str]:
    """審查 / 測試 / 核准紀錄是否綁在「目前」那一版。
    record / current 都要有 work_id、req_version、bundle。任何一項不同 = 舊版證據,不能拿來結案或發布。"""
    for k in ("work_id", "req_version", "bundle"):
        if record.get(k) in (None, ""):
            return False, f"missing_{k}"
        if record.get(k) != current.get(k):
            return False, f"stale_{k}"
    return True, "ok"
