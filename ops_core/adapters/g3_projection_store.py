"""隔離投影快照：以核心資料庫封存來源及可驗的截止點，未接正式入口。"""
from __future__ import annotations

import hashlib
import json

VALID_STATUS = frozenset(("running", "waiting_owner", "blocked", "waiting_external", "parked", "done"))
DOC_TOP_FIELDS = ("schema", "updatedAt", "progress", "today")
LINE_FIELDS = ("id", "name", "goal", "status", "owner", "next", "nextOwner", "due", "updatedAt", "live", "reports", "sessions")
CARD_FIELDS = ("id", "line", "status", "question", "options", "recommend", "why", "askedAt", "level", "deployBy", "origin", "noRemote", "by", "kind", "where", "steps", "stepRun", "multi", "attachments", "links", "gate", "askVerdict", "answer", "answeredAt")


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(body):
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def save_snapshot(store, snap):
    """僅隔離匯入末尾呼叫，儲存完整輸入；輸入本身是否涵蓋完整歷史仍屬未知。"""
    with store.txn() as con:
        if con.execute("SELECT 1 FROM projection_snapshot").fetchone():
            raise ValueError("projection snapshot already exists")
        body = encoded({"taken_at": snap.taken_at, "lines": snap.lines, "decisions": snap.decisions,
                        "shifts": snap.shifts, "fingerprints": snap.fingerprints, "missing": snap.missing,
                        "invalid": snap.invalid, "doc_extras": getattr(snap, "doc_extras", {}), "items_sha256": digest(encoded(store.items()))})
        event_body = encoded({"sha256": digest(body), "snapshot": json.loads(body)})
        cur = con.execute("INSERT INTO events(event_id,dedupe_key,item_id,type,outcome,reason,body) VALUES (?,?,?,?,?,?,?)",
                          ("projection-snapshot:1", "projection-snapshot:1", "projection-snapshot:1", "projection_snapshot_saved", "applied", "store:projection_snapshot", event_body))
        seq = cur.lastrowid
        con.execute("INSERT INTO projection_snapshot VALUES (1,?,?,?)", (body, digest(body), seq))


def project(store):
    """只讀封存；事件增加、內容損壞或缺快照一律拒絕。"""
    store.con.execute("BEGIN")
    try:
        row = store.con.execute("SELECT body,sha256,event_seq FROM projection_snapshot WHERE id=1").fetchone()
        seq = store.con.execute("SELECT COALESCE(MAX(seq),0) FROM events").fetchone()[0]
        if not row or digest(row[0]) != row[1] or seq != row[2]:
            raise ValueError("projection snapshot missing, corrupt or stale")
        source = json.loads(row[0])
        if source.get("items_sha256") != digest(encoded(store.items())):
            raise ValueError("projection items changed")
    finally:
        store.con.execute("ROLLBACK")
    if not isinstance(source.get("lines"), list) or not isinstance(source.get("decisions"), list):
        raise ValueError("invalid snapshot collections")
    unknown = []
    lines = []
    for index, line in enumerate(source["lines"]):
        if not isinstance(line, dict):
            raise ValueError("invalid line")
        out = dict(line)
        fields = [field for field in LINE_FIELDS if field not in line or line[field] is None]
        if out.get("status") not in VALID_STATUS:
            out["status"] = "unknown"
            if "status" not in fields: fields.append("status")
        if fields:
            unknown.append({"kind": "line", "index": index, "id": line.get("id"), "fields": fields})
        lines.append(out)
    for index, card in enumerate(source["decisions"]):
        if not isinstance(card, dict):
            raise ValueError("invalid card")
        fields = [field for field in CARD_FIELDS if field not in card or card[field] is None]
        if fields:
            unknown.append({"kind": "card", "index": index, "id": card.get("id"), "fields": fields})
    extras = source.get("doc_extras") or {}
    top_missing = [k for k in DOC_TOP_FIELDS if k not in extras]
    if top_missing:
        unknown.append({"kind": "document", "id": "top-level", "fields": top_missing})
    return {"document": {**extras, "lines": lines, "decisions": source["decisions"]}, "shifts": source["shifts"],
            "unknown_fields": unknown, "source_coverage": "snapshot_only_history_unknown",
            "source_missing": source["missing"], "source_invalid": source["invalid"],
            "snapshot_sha256": row[1], "event_seq": row[2], "reader_compatible": False}


def reader_document(projected):
    # 既有手機讀者會把 unknown 改為 running；未證明完整來源前禁止供正式讀者。
    raise ValueError("projection not certified for readers")
