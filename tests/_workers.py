"""多程序測試的工作函式(spawn 要求放在可 import 的模組裡)。"""
import os

from ops_core.runtime.store import OpsStore


def open_fresh(db):
    s = OpsStore(db, require_trusted_source=False)
    s.close()
    return True


def apply_events(args):
    db, events = args
    s = OpsStore(db, require_trusted_source=False)
    try:
        return [(e["event_id"], s.apply(e).outcome) for e in events]
    finally:
        s.close()


def claim_all(args):
    db, per_call = args
    s = OpsStore(db, require_trusted_source=False)
    got = []
    try:
        while True:
            batch = s.claim_pending(per_call)
            if not batch:
                return got
            got += [(c["command_id"], c["attempts"]) for c in batch]
    finally:
        s.close()


def crash_before_commit(args):
    db, event = args
    s = OpsStore(db, require_trusted_source=False)

    def boom(point):
        if point == "before_commit":
            os._exit(3)
    s.fault = boom
    s.apply(event)
    os._exit(0)          # 不該走到


def crash_after_claim(db):
    s = OpsStore(db, require_trusted_source=False)
    s.claim_pending(10)
    os._exit(5)          # 送出前 / 送出中當機:命令已標「送出中」,沒有回執
