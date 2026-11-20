"""成果版本(bundle):一次交件的完整成果清單 → 一個 hash。

驗收、部署都綁這個 hash,不綁「陣列最後一個檔」。只改了清單中間某一個檔,hash 就會變,
舊的驗收證據 / 部署紀錄自動對不上。交件一律是「完整成果快照」(沒變的檔也要列),不是增量。
"""
from __future__ import annotations

import hashlib
import json


def bundle_hash(artifacts) -> str:
    items = sorted(({"path": a["path"], "type": a["type"], "hash": a["hash"]} for a in artifacts),
                   key=lambda x: (x["path"], x["type"], x["hash"]))
    return hashlib.sha256(json.dumps(items, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
