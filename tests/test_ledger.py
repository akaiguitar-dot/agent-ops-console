"""Neutral ledger parity tests, using isolated temporary databases."""
import contextlib
import io
import json
import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from ops_core import ledger as W

def _cli(db, *args):
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            code = W.main(["--db", str(db), *args])
        except SystemExit as error:
            code = error.code
    return code, json.loads(stdout.getvalue()) if stdout.getvalue().strip() else None, stderr.getvalue()

def _chain_ok(db):
    return W.SQLiteLedgerStore(db).verify_chain()


def test_injected_store_is_structural_and_used_for_all_operations(db, tmp_path):
    class CustomStore:
        def __init__(self):
            self.backend = W.SQLiteLedgerStore(db)
            self.ops = []
            self.reads = 0
        def write(self, op, actor, target, payload, fn):
            self.ops.append((op, actor, target, payload))
            return self.backend.write(op, actor, target, payload, fn)
        def read(self):
            self.reads += 1
            return self.backend.read()
        def meta_get(self, key):
            return self.backend.meta_get(key)
    store = CustomStore()
    assert isinstance(store, W.LedgerStore) and not isinstance(store, W.SQLiteLedgerStore)
    task = W.task_add("code", "custom adapter", by="worker-a", store=store)
    W.control_take(task["item_id"], by="human-a", scope=[str(tmp_path)], store=store)
    assert W.check_write(str(tmp_path / "a.py"), store=store)["allow"] is False
    W.meta_set("note", "value", by="worker-a", store=store)
    assert W.meta_get("note", store=store) == "value"
    assert W.task_show(task["item_id"], store=store)["control"]["holder"] == "human"
    assert [op[0] for op in store.ops] == ["task_add", "control_take", "meta_set"]
    assert store.reads == 2
    with pytest.raises(W.LedgerError, match="not both"):
        W.task_list(db=db, store=store)


def test_callback_failure_rolls_back_schema_and_event(tmp_path):
    store = W.SQLiteLedgerStore(tmp_path / "rollback.db")
    def fail(connection):
        connection.execute("INSERT INTO meta VALUES ('example', 'value')")
        raise RuntimeError("callback failed")
    with pytest.raises(RuntimeError, match="callback failed"):
        store.write("example", "worker-a", "meta", {}, fail)
    with sqlite3.connect(store.path) as connection:
        assert connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == []


def test_event_failure_rolls_back_domain_mutation(db, monkeypatch):
    task = W.task_add("code", "atomic receipt", by="worker-a", db=db)
    before = W.task_show(task["item_id"], db=db)["version"]
    original = W.SQLiteLedgerStore._append_event
    def fail(self, *args):
        raise RuntimeError("event failed")
    monkeypatch.setattr(W.SQLiteLedgerStore, "_append_event", fail)
    with pytest.raises(RuntimeError, match="event failed"):
        W.step_intent(task["item_id"], "write", by="worker-a", db=db)
    assert W.task_show(task["item_id"], db=db)["steps"] == []
    assert W.task_show(task["item_id"], db=db)["version"] == before
    monkeypatch.setattr(W.SQLiteLedgerStore, "_append_event", original)
    assert _chain_ok(db) == (True, "ok")


@pytest.mark.parametrize("operation", ["commit", "rollback", "executescript"])
def test_callback_cannot_end_the_owning_transaction(db, operation):
    store = W.SQLiteLedgerStore(db)
    W.task_add("code", "transaction owner", by="worker-a", store=store)
    def callback(connection):
        connection.execute("INSERT INTO meta VALUES ('partial', 'value')")
        if operation == "executescript":
            connection.executescript("INSERT INTO meta VALUES ('other', 'value');")
        else:
            getattr(connection, operation)()
    with pytest.raises(sqlite3.DatabaseError):
        store.write("unsafe_callback", "worker-a", "example", {}, callback)
    assert store.meta_get("partial") is None and store.meta_get("other") is None
    with store.read() as connection:
        assert connection.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0] == 1
    assert store.verify_chain() == (True, "ok")


def test_reference_validator_is_optional_and_rejection_is_atomic(db):
    assert W.task_add("code", "no application registry", by="worker-a", line="unknown", db=db)["line_id"] == "unknown"
    seen = []
    def validate(kind, value):
        seen.append((kind, value))
        return (kind, value) in {("line", "line-a"), ("decision", "decision-a")}
    good = W.task_add("research", "validated", by="worker-a", line="line-a", decision="decision-a", validator=validate, db=db)
    assert good["kind"] == "research" and seen == [("line", "line-a"), ("decision", "decision-a")]
    with sqlite3.connect(db) as connection:
        count = connection.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0]
    for args in ({"line": "missing"}, {"decision": "missing"}):
        with pytest.raises(W.LedgerError, match="沒有這個"):
            W.task_add("code", "rejected", by="worker-a", validator=validate, db=db, **args)
    with sqlite3.connect(db) as connection:
        assert connection.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0] == count
        assert connection.execute("SELECT COUNT(*) FROM work_tasks").fetchone()[0] == 2


def test_read_and_meta_reads_are_read_only_and_do_not_create_files(tmp_path):
    store = W.SQLiteLedgerStore(tmp_path / "nested" / "not-created.db")
    assert store.read() is None and store.meta_get("missing") is None
    assert not store.path.parent.exists()
    W.meta_set("example", "value", by="worker-a", store=store)
    connection = store.read()
    try:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        with pytest.raises(sqlite3.OperationalError):
            connection.execute("DELETE FROM meta")
    finally:
        connection.close()
    before = store.path.read_bytes()
    assert W.meta_get("example", store=store) == "value"
    assert store.path.read_bytes() == before


def test_event_history_is_append_only_and_tampering_is_detected(db):
    W.task_add("code", "audit", by="worker-a", db=db)
    assert _chain_ok(db) == (True, "ok")
    with sqlite3.connect(db) as connection:
        for statement in ("UPDATE ledger_events SET target='other'", "DELETE FROM ledger_events"):
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                connection.execute(statement)
        connection.execute("DROP TRIGGER ledger_events_no_update")
        connection.execute("UPDATE ledger_events SET target='tampered'")
    ok, reason = _chain_ok(db)
    assert not ok and "hash mismatch" in reason


def test_write_check_handles_unreadable_and_malformed_store(db, tmp_path):
    class Unreadable:
        def write(self, *args):
            pytest.fail("write check must never write")
        def read(self):
            raise PermissionError("unreadable")
        def meta_get(self, key):
            pytest.fail("write check reads metadata on its read-only connection")
    assert W.check_write(str(tmp_path), store=Unreadable())["allow"]
    assert W.check_write(str(tmp_path))["allow"]
    task = W.task_add("code", "malformed scope", by="worker-a", db=db)
    W.control_take(task["item_id"], by="human-a", scope=[str(tmp_path)], db=db)
    with sqlite3.connect(db) as connection:
        connection.execute("UPDATE work_control SET scope='invalid json'")
    assert W.check_write(str(tmp_path), db=db)["allow"]


def test_missing_meta_does_not_silently_disable_control(db, tmp_path):
    task = W.task_add("code", "metadata unavailable", by="worker-a", db=db)
    W.control_take(task["item_id"], by="human-a", scope=[str(tmp_path)], db=db)
    with sqlite3.connect(db) as connection:
        connection.execute("DROP TABLE meta")
    assert W.check_write(str(tmp_path), db=db)["allow"] is False


def test_database_location_is_explicit_and_state_is_neutral():
    with pytest.raises(W.LedgerError, match="caller-provided"):
        W.task_add("code", "no hidden default", by="worker-a")
    with pytest.raises(ValueError, match="requires a file"):
        W.SQLiteLedgerStore(":memory:")
    assert "awaiting_owner" in W.STATES

def test_task_lifecycle_and_events(db):
    t = W.task_add('code', '修本機頁錯字', by='測試', line='project-a', decision='decision-a', db=db)
    assert t['state'] == 'received' and t['version'] == 1 and (t['line_id'] == 'project-a')
    t2 = W.task_state(t['item_id'], 'running', by='測試', db=db)
    assert t2['state'] == 'running' and t2['version'] == 2
    W.task_link(t['item_id'], 'worker-a', by='測試', provider='provider-a', model='model-a', worktree=str(db.parent), db=db)
    s = W.step_intent(t['item_id'], 'edit ui/index.html', by='worker-a', layer='api_cli', db=db)
    W.step_done(s['step_id'], 'delivered', by='worker-a', evidence={'diff': 'x'}, cost=0.01, db=db)
    W.artifact_add(t['item_id'], 'commit', 'abc123', by='worker-a', step=s['step_id'], db=db)
    show = W.task_show(t['item_id'], db=db)
    assert [x['state'] for x in show['steps']] == ['delivered']
    assert show['steps'][0]['evidence'] == {'diff': 'x'}
    assert show['artifacts'][0]['ref'] == 'abc123' and show['shifts'][0]['provider'] == 'provider-a'
    ok, msg = _chain_ok(db)
    assert ok, msg
    con = sqlite3.connect(db)
    tools = [r[0] for r in con.execute('SELECT op FROM ledger_events ORDER BY seq')]
    con.close()
    assert tools == ['task_add', 'task_state', 'task_link', 'step_intent', 'step_done', 'artifact_add']

def test_three_kinds_same_table_ac8(db):
    ids = [W.task_add(k, f'任務 {k}', by='測試', db=db)['item_id'] for k in W.KINDS]
    kinds = {r['kind'] for r in W.task_list(db=db)}
    assert kinds == {'code', 'research', 'cross_app'} and len(set(ids)) == 3
    with pytest.raises(W.LedgerError):
        W.task_add('video', '不在清單', by='測試', db=db)

def test_version_conflict(db):
    t = W.task_add('code', 'x', by='測試', db=db)
    W.task_state(t['item_id'], 'running', by='A', expect_version=1, db=db)
    with pytest.raises(W.LedgerError, match='版本衝突'):
        W.task_state(t['item_id'], 'done', by='B', expect_version=1, db=db)

def test_idem_key_dedup_no_redo(db):
    t = W.task_add('code', '部署前合回', by='測試', db=db)
    s1 = W.step_intent(t['item_id'], 'shift_worktree land', by='班', irreversible=True, idem_key='land:shift/x:abc', db=db)
    assert s1['dedup'] is False and s1['state'] == 'sending'
    s2 = W.step_intent(t['item_id'], 'shift_worktree land', by='班', irreversible=True, idem_key='land:shift/x:abc', db=db)
    assert s2['dedup'] is True and s2['step_id'] == s1['step_id'] and (s2['state'] == 'sending')
    W.step_done(s1['step_id'], 'delivered', by='班', db=db)
    s3 = W.step_intent(t['item_id'], 'shift_worktree land', by='班', irreversible=True, idem_key='land:shift/x:abc', db=db)
    assert s3['dedup'] is True and s3['state'] == 'delivered'
    assert len(W.task_show(t['item_id'], db=db)['steps']) == 1
    other = W.task_add('code', '別的', by='測試', db=db)
    with pytest.raises(W.LedgerError, match='別的任務'):
        W.step_intent(other['item_id'], 'land', by='班', idem_key='land:shift/x:abc', db=db)

def test_recover_marks_unknown_and_blocks_done(db):
    t = W.task_add('code', 'x', by='測試', db=db)
    a = W.step_intent(t['item_id'], 'git push', by='班', irreversible=True, db=db)
    b = W.step_intent(t['item_id'], '跑測試', by='班', db=db)
    c = W.step_intent(t['item_id'], '已完成的', by='班', db=db)
    W.step_done(c['step_id'], 'delivered', by='班', db=db)
    r = W.recover(by='桌面程式重開', db=db)
    assert sorted(r['unknown']) == sorted([a['step_id'], b['step_id']]) and r['irreversible'] == [a['step_id']]
    summ = W.task_show(t['item_id'], db=db)['summary']
    assert summ['unknown'] == 2 and summ['unknown_irreversible'] == 1 and (summ['delivered'] == 1)
    with pytest.raises(W.LedgerError, match='只有 sending'):
        W.step_done(a['step_id'], 'delivered', by='班', db=db)
    with pytest.raises(W.LedgerError, match='理由'):
        W.step_resolve(a['step_id'], 'delivered', by='human_user', why=' ', db=db)
    done = W.step_resolve(a['step_id'], 'delivered', by='human_user', why='查過 github 上已有這個 commit', db=db)
    assert done['state'] == 'delivered' and '查過' in done['note']
    assert W.recover(by='再重開', db=db) == {'unknown': [], 'irreversible': []}

def test_control_take_give_and_check_write(db, tmp_path):
    wt = tmp_path / 'wt' / 'task1'
    (wt / 'src').mkdir(parents=True)
    t = W.task_add('code', 'x', by='測試', db=db)
    W.task_state(t['item_id'], 'running', by='測試', db=db)
    assert W.check_write(str(wt / 'src' / 'a.py'), db=db)['allow'] is True
    c = W.control_take(t['item_id'], by='human_user', scope=[str(wt)], base_head='deadbeef', db=db)
    assert c['holder'] == 'human' and c['version'] == 2 and (c['base_head'] == 'deadbeef')
    assert W.task_show(t['item_id'], db=db)['state'] == 'paused'
    v = W.check_write(str(wt / 'src' / 'a.py'), db=db)
    assert v['allow'] is False and v['item_id'] == t['item_id'] and ('human_user' in v['reason'])
    assert W.check_write(str(wt).upper() if os.name == 'nt' else str(wt), db=db)['allow'] is False
    assert W.check_write(str(tmp_path / 'wt' / 'task10' / 'a.py'), db=db)['allow'] is True
    assert W.check_write(str(tmp_path / 'other.py'), db=db)['allow'] is True
    with pytest.raises(W.LedgerError, match='已經是人持有'):
        W.control_take(t['item_id'], by='human_user', scope=[str(wt)], db=db)
    g = W.control_give(t['item_id'], by='human_user', changed=['src/a.py'], db=db)
    assert g['holder'] == 'ai' and g['scope'] == [] and (g['doc']['last_handback']['changed'] == ['src/a.py'])
    assert W.check_write(str(wt / 'src' / 'a.py'), db=db)['allow'] is True
    show = W.task_show(t['item_id'], db=db)
    assert show['state'] == 'running' and [x['to_'] for x in show['control_log']] == ['human', 'ai']
    with pytest.raises(W.LedgerError, match='不是人持有'):
        W.control_give(t['item_id'], by='human_user', db=db)
    with pytest.raises(W.LedgerError, match='版本衝突'):
        W.control_take(t['item_id'], by='human_user', scope=[str(wt)], expect_version=1, db=db)

def test_check_write_fails_open_when_ledger_missing_or_broken(tmp_path):
    assert W.check_write('x.py', db=tmp_path / 'nope.db')['allow'] is True
    empty = tmp_path / 'empty.db'
    sqlite3.connect(empty).close()
    assert W.check_write('x.py', db=empty)['allow'] is True
    bad = tmp_path / 'bad.db'
    bad.write_bytes(b'not a sqlite file at all' * 100)
    assert W.check_write('x.py', db=bad)['allow'] is True

def test_check_write_does_not_create_db(tmp_path):
    p = tmp_path / 'none.db'
    W.check_write('x.py', db=p)
    assert not p.exists()

def _worker(args):
    db, item_id, n, tag = args
    out = []
    for i in range(n):
        s = W.step_intent(item_id, f'{tag}-{i}', by=tag, idem_key=f'{tag}-{i}', db=db)
        W.step_done(s['step_id'], 'delivered', by=tag, db=db)
        out.append(s['step_id'])
    return out

def test_concurrent_writers(db):
    t = W.task_add('code', '並行', by='測試', db=db)
    with ThreadPoolExecutor(6) as ex:
        res = list(ex.map(_worker, [(db, t['item_id'], 6, f'p{k}') for k in range(6)]))
    steps = W.task_show(t['item_id'], db=db)['steps']
    assert len(steps) == 36 and len({s['seq'] for s in steps}) == 36
    assert all((s['state'] == 'delivered' for s in steps))
    assert sorted((x for r in res for x in r)) == sorted((s['step_id'] for s in steps))
    ok, msg = _chain_ok(db)
    assert ok, msg

def test_cli_roundtrip_and_check_write_exit_code(db, tmp_path):
    code, t, _ = _cli(db, 'task', 'add', '--kind', 'research', '--title', '蒐集 UIA 文件', '--line', 'project-a', '--by', 'CLI')
    assert code == 0 and t['kind'] == 'research'
    code, c, _ = _cli(db, 'control', 'take', t['item_id'], '--scope', str(tmp_path / 'w'), '--by', 'human_user')
    assert code == 0 and c['holder'] == 'human'
    code, v, _ = _cli(db, 'check-write', str(tmp_path / 'w' / 'a.md'))
    assert code == 3 and v['allow'] is False
    code, err, _ = _cli(db, 'task', 'state', t['item_id'], '飛走')
    assert code != 0
    code, err, _ = _cli(db, 'step', 'done', 't-none.s1', '--outcome', 'delivered', '--by', 'x')
    assert code == 2 and err['ok'] is False

def test_recover_owner_scoped_p2_1(db):
    t = W.task_add('code', 'x', by='測試', db=db)
    old = W.step_intent(t['item_id'], 'land', by='橋', irreversible=True, owner='bridge:111:1', db=db)
    now = W.step_intent(t['item_id'], 'fanout.provider-a', by='橋', owner='bridge:222:2', db=db)
    ai = W.step_intent(t['item_id'], 'git push', by='s-ai', irreversible=True, owner='s-ai', db=db)
    legacy = W.step_intent(t['item_id'], '舊步(沒 owner)', by='x', db=db)
    r = W.recover(by='橋重開', owner_prefix='bridge:', alive_owner='bridge:222:2', db=db)
    assert r['unknown'] == [old['step_id']]
    st = {s['step_id']: s['state'] for s in W.task_show(t['item_id'], db=db)['steps']}
    assert st[now['step_id']] == st[ai['step_id']] == st[legacy['step_id']] == 'sending'
    W.step_done(ai['step_id'], 'delivered', by='s-ai', db=db)
    assert W.recover(by='橋_bridge%', owner_prefix='bridge_%', db=db)['unknown'] == []

def test_retry_after_failed_p2_2(db):
    t = W.task_add('code', 'x', by='測試', db=db)
    s1 = W.step_intent(t['item_id'], 'land', by='橋', irreversible=True, idem_key='land:k', db=db)
    W.step_done(s1['step_id'], 'failed', by='橋', db=db)
    s2 = W.step_intent(t['item_id'], 'land', by='橋', irreversible=True, idem_key='land:k', db=db)
    assert s2['dedup'] is False and s2['step_id'] != s1['step_id'] and ('重試' in s2['note'])
    old = [s for s in W.task_show(t['item_id'], db=db)['steps'] if s['step_id'] == s1['step_id']][0]
    assert old['idem_key'].startswith('land:k#failed@') and old['state'] == 'failed'
    s3 = W.step_intent(t['item_id'], 'land', by='橋', irreversible=True, idem_key='land:k', db=db)
    assert s3['dedup'] is True and s3['step_id'] == s2['step_id']

def test_control_set_base_p2_3(db, tmp_path):
    t = W.task_add('code', 'x', by='測試', db=db)
    W.control_take(t['item_id'], by='human_user', scope=[str(tmp_path)], base_dirty={'files': {'a': '1'}}, db=db)
    c = W.control_set_base(t['item_id'], by='human_user', base_dirty={'files': {'a': '2'}}, db=db)
    assert c['doc']['base_dirty'] == {'files': {'a': '2'}} and 'base_reset_at' in c['doc']
    with pytest.raises(W.LedgerError, match='正在接手的那個人'):
        W.control_set_base(t['item_id'], by='別人', base_dirty={}, db=db)

def test_switch_p2_6(db, tmp_path):
    t = W.task_add('code', 'x', by='測試', db=db)
    W.control_take(t['item_id'], by='human_user', scope=[str(tmp_path)], db=db)
    assert W.check_write(str(tmp_path / 'a.py'), db=db)['allow'] is False
    with pytest.raises(W.LedgerError, match='理由'):
        W.switch(False, by='架構班', why='', db=db)
    W.switch(False, by='架構班', why='掛鉤出事,先關', db=db)
    v = W.check_write(str(tmp_path / 'a.py'), db=db)
    assert v['allow'] is True and '總開關' in v['reason']
    W.switch(True, by='架構班', why='修好了', db=db)
    assert W.check_write(str(tmp_path / 'a.py'), db=db)['allow'] is False

def test_migrate_adds_owner_column(tmp_path):
    db = tmp_path / 'old.db'
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE work_steps (step_id TEXT PRIMARY KEY, item_id TEXT NOT NULL, seq INTEGER NOT NULL, layer TEXT NOT NULL, action TEXT NOT NULL, target TEXT, irreversible INTEGER NOT NULL DEFAULT 0, idem_key TEXT UNIQUE, state TEXT NOT NULL, actor TEXT, model TEXT, cost_usd REAL, evidence TEXT NOT NULL DEFAULT '{}', receipt_id TEXT, created_at TEXT NOT NULL, ended_at TEXT, note TEXT, UNIQUE (item_id, seq))")
    con.close()
    t = W.task_add('code', 'x', by='測試', db=db)
    s = W.step_intent(t['item_id'], 'a', by='x', owner='bridge:1:1', db=db)
    assert s['owner'] == 'bridge:1:1'

def test_check_write_is_fast(db, tmp_path):
    for i in range(50):
        t = W.task_add('code', f't{i}', by='測試', db=db)
        W.control_take(t['item_id'], by='human_user', scope=[str(tmp_path / f'w{i}')], db=db)
    t0 = time.perf_counter()
    for _ in range(20):
        W.check_write(str(tmp_path / 'elsewhere' / 'a.py'), db=db)
    assert (time.perf_counter() - t0) / 20 < 0.05
