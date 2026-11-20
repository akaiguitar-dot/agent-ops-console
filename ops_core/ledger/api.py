"""Task ledger APIs with an injectable transactional store.

Every API accepts either db=caller_path or store=LedgerStore. No implicit
database location or application state is consulted.
"""
from __future__ import annotations
import datetime as dt
import json
import os
import sqlite3
from pathlib import Path
from .store import LedgerStore, SQLiteLedgerStore
from ops_core.control import check_write as check_snapshot_write

def _store(db=None, store=None):
    if store is not None and db is not None:
        raise LedgerError("Choose db or store, not both")
    selected = store if store is not None else db
    if isinstance(selected, LedgerStore):
        return selected
    if isinstance(selected, (str, os.PathLike)):
        return SQLiteLedgerStore(selected)
    raise LedgerError("A caller-provided db path or LedgerStore is required")

def _write(fn, *, db, actor, op, target, payload):
    return _store(db).write(op, actor or "unspecified", target, payload, fn)

def _ro(db):
    return _store(db).read()

def meta_get(key, *, db=None, store=None):
    return _store(db, store).meta_get(key)

def meta_set(key, value, *, by, db=None, store=None):
    def update(connection):
        connection.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))
        return value
    return _store(db, store).write("meta_set", by, key, {"value": value}, update)

KINDS = ('code', 'research', 'cross_app')
STATES = ('received', 'running', 'paused', 'needs_handoff', 'to_verify', 'awaiting_owner', 'blocked', 'done', 'cancelled')
STEP_STATES = ('sending', 'delivered', 'failed', 'unknown', 'voided')
LAYERS = ('api_cli', 'browser', 'uia', 'visual', 'human', 'system')
ART_KINDS = ('file', 'commit', 'worktree', 'branch', 'screenshot', 'url', 'doc', 'test')
HOLDERS = ('ai', 'human')

class LedgerError(Exception):
    pass

def _now() -> str:
    return dt.datetime.now().isoformat(timespec='seconds')

def _j(o) -> str:
    return json.dumps(o, ensure_ascii=False, separators=(',', ':'))

def norm_path(p: str) -> str:
    s = os.path.abspath(str(p)).replace('\\', '/')
    s = s.rstrip('/') if len(s) > 3 else s
    return s.lower() if os.name == 'nt' else s

def in_scope(path: str, scope: list[str]) -> bool:
    n = norm_path(path)
    for pre in scope:
        pn = norm_path(pre)
        if n == pn or n.startswith(pn.rstrip('/') + '/'):
            return True
    return False
SWITCH_KEY = 'work_control_off'

def switch(on: bool, *, by, why, db=None, store=None) -> dict:
    db = _store(db, store)
    if not (why or '').strip():
        raise LedgerError('開關要寫理由(--why)')

    def fn(con):
        con.execute('INSERT OR REPLACE INTO meta VALUES (?, ?)', (SWITCH_KEY, '0' if on else '1'))
        return {'control_check': 'on' if on else 'off'}
    return _write(fn, db=db, actor=by, op='switch', target=SWITCH_KEY, payload={'on': on, 'why': why})

def _has_tables(con) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='work_control'").fetchone() is not None

def _cur(con):
    cur = con.cursor()
    cur.row_factory = sqlite3.Row
    return cur

def _row(con, sql, args=()):
    r = _cur(con).execute(sql, args).fetchone()
    return dict(r) if r else None

def _rows(con, sql, args=()):
    return [dict(r) for r in _cur(con).execute(sql, args).fetchall()]

def _need(v, allowed, what):
    if v not in allowed:
        raise LedgerError(f"{what} 只能是 {'/'.join(allowed)},收到 {v!r}")

def _task(con, item_id):
    t = _row(con, 'SELECT * FROM work_tasks WHERE item_id=?', (item_id,))
    if not t:
        raise LedgerError(f'沒有這個任務:{item_id}')
    return t

def _bump(con, item_id, expect_version=None):
    t = _task(con, item_id)
    if expect_version is not None and int(expect_version) != t['version']:
        raise LedgerError(f"版本衝突:{item_id} 現在是第 {t['version']} 版,你以為是第 {expect_version} 版(別人剛改過,重讀再做)")
    con.execute('UPDATE work_tasks SET version=version+1, updated_at=? WHERE item_id=?', (_now(), item_id))
    return t['version'] + 1

def task_add(kind, title, *, by, line=None, decision=None, goal=None, parent=None, doc=None, db=None, store=None, validator=None) -> dict:
    db = _store(db, store)
    _need(kind, KINDS, 'kind')
    if not (title or '').strip():
        raise LedgerError('title 不能空')
    import secrets
    item_id = f't-{dt.datetime.now():%Y%m%d}-{secrets.token_hex(3)}'

    def fn(con):
        if parent:
            _task(con, parent)
        for reference_kind, value, label in (('line', line, '線'), ('decision', decision, '決定卡')):
            if value and validator is not None and (not validator(reference_kind, value)):
                raise LedgerError(f'沒有這個{label}:{value}')
        at = _now()
        con.execute('INSERT INTO work_tasks (item_id, kind, title, line_id, decision_id, goal_id, parent_id, state, version, created_at, updated_at, created_by, doc) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)', (item_id, kind, title.strip(), line, decision, goal, parent, 'received', 1, at, at, by, _j(doc or {})))
        con.execute('INSERT INTO work_control (item_id, holder, holder_who, scope, version, since) VALUES (?,?,?,?,?,?)', (item_id, 'ai', None, '[]', 1, at))
        return _task(con, item_id)
    return _write(fn, db=db, actor=by, op='task_add', target=item_id, payload={'kind': kind, 'title': title, 'line': line, 'decision': decision, 'goal': goal, 'parent': parent})

def task_state(item_id, state, *, by, expect_version=None, db=None, store=None) -> dict:
    db = _store(db, store)
    _need(state, STATES, 'state')

    def fn(con):
        v = _bump(con, item_id, expect_version)
        con.execute('UPDATE work_tasks SET state=? WHERE item_id=?', (state, item_id))
        return {**_task(con, item_id), 'version': v}
    return _write(fn, db=db, actor=by, op='task_state', target=item_id, payload={'state': state})

def task_link(item_id, shift, *, by, session=None, provider=None, model=None, worktree=None, role=None, db=None, store=None) -> dict:
    db = _store(db, store)

    def fn(con):
        _bump(con, item_id)
        con.execute('INSERT OR REPLACE INTO work_task_shifts (item_id, shift, session_id, provider, model, worktree, role, linked_at) VALUES (?,?,?,?,?,?,?,?)', (item_id, shift, session, provider, model, worktree, role, _now()))
        return _rows(con, 'SELECT * FROM work_task_shifts WHERE item_id=?', (item_id,))
    return _write(fn, db=db, actor=by, op='task_link', target=item_id, payload={'shift': shift, 'session': session, 'provider': provider, 'model': model, 'worktree': worktree})

def task_show(item_id, *, db=None, store=None) -> dict:
    db = _store(db, store)
    con = _ro(db)
    if con is None:
        raise LedgerError('任務帳還沒建(還沒有人建過任務)')
    if not _has_tables(con):
        con.close()
        raise LedgerError('任務帳還沒建(還沒有人建過任務)')
    try:
        t = _task(con, item_id)
        t['doc'] = json.loads(t['doc'] or '{}')
        t['shifts'] = _rows(con, 'SELECT * FROM work_task_shifts WHERE item_id=? ORDER BY linked_at', (item_id,))
        t['steps'] = _rows(con, 'SELECT * FROM work_steps WHERE item_id=? ORDER BY seq', (item_id,))
        for s in t['steps']:
            s['evidence'] = json.loads(s['evidence'] or '{}')
        t['artifacts'] = _rows(con, 'SELECT * FROM work_artifacts WHERE item_id=? ORDER BY seq', (item_id,))
        t['control'] = _control(con, item_id)
        t['control_log'] = _rows(con, 'SELECT * FROM work_control_log WHERE item_id=? ORDER BY seq', (item_id,))
        t['summary'] = _summary(t['steps'])
        return t
    finally:
        con.close()

def _summary(steps) -> dict:
    c = {s: 0 for s in STEP_STATES}
    for s in steps:
        c[s['state']] = c.get(s['state'], 0) + 1
    c['unknown_irreversible'] = sum((1 for s in steps if s['state'] == 'unknown' and s['irreversible']))
    return c

def task_list(*, line=None, state=None, limit=50, db=None, store=None) -> list[dict]:
    db = _store(db, store)
    con = _ro(db)
    if con is None:
        return []
    if not _has_tables(con):
        con.close()
        return []
    try:
        sql, args = ('SELECT t.*, c.holder, c.holder_who FROM work_tasks t LEFT JOIN work_control c USING(item_id) WHERE 1=1', [])
        if line:
            sql += ' AND t.line_id=?'
            args.append(line)
        if state:
            sql += ' AND t.state=?'
            args.append(state)
        sql += ' ORDER BY t.updated_at DESC LIMIT ?'
        args.append(int(limit))
        return _rows(con, sql, args)
    finally:
        con.close()

def step_intent(item_id, action, *, by, layer='system', target=None, irreversible=False, idem_key=None, model=None, note=None, owner=None, db=None, store=None) -> dict:
    db = _store(db, store)
    _need(layer, LAYERS, 'layer')
    if not (action or '').strip():
        raise LedgerError('action 不能空')

    def fn(con):
        _task(con, item_id)
        memo = note
        if idem_key:
            old = _row(con, 'SELECT * FROM work_steps WHERE idem_key=?', (idem_key,))
            if old:
                if old['item_id'] != item_id:
                    raise LedgerError(f"idem_key {idem_key} 已被別的任務用過({old['item_id']})")
                if old['state'] != 'failed':
                    return {**old, 'dedup': True}
                con.execute('UPDATE work_steps SET idem_key=? WHERE step_id=?', (f"{idem_key}#failed@{old['step_id']}", old['step_id']))
                memo = (memo + ' | ' if memo else '') + f"重試 {old['step_id']}"
        seq = con.execute('SELECT COALESCE(MAX(seq),0) FROM work_steps WHERE item_id=?', (item_id,)).fetchone()[0] + 1
        step_id = f'{item_id}.s{seq}'
        con.execute('INSERT INTO work_steps (step_id, item_id, seq, layer, action, target, irreversible, idem_key, state, actor, model, created_at, note, owner) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)', (step_id, item_id, seq, layer, action.strip(), target, 1 if irreversible else 0, idem_key, 'sending', by, model, _now(), memo, owner))
        _bump(con, item_id)
        return {**_row(con, 'SELECT * FROM work_steps WHERE step_id=?', (step_id,)), 'dedup': False}
    return _write(fn, db=db, actor=by, op='step_intent', target=item_id, payload={'action': action, 'layer': layer, 'target': target, 'irreversible': bool(irreversible), 'idem_key': idem_key})

def step_done(step_id, outcome, *, by, receipt=None, evidence=None, cost=None, db=None, store=None) -> dict:
    db = _store(db, store)
    _need(outcome, ('delivered', 'failed'), 'outcome')

    def fn(con):
        s = _row(con, 'SELECT * FROM work_steps WHERE step_id=?', (step_id,))
        if not s:
            raise LedgerError(f'沒有這一步:{step_id}')
        if s['state'] != 'sending':
            raise LedgerError(f"{step_id} 現在是 {s['state']},只有 sending 能寫回執(unknown 要用 step resolve 並寫理由)")
        con.execute('UPDATE work_steps SET state=?, receipt_id=?, evidence=?, cost_usd=?, ended_at=? WHERE step_id=?', (outcome, receipt, _j(evidence or {}), cost, _now(), step_id))
        _bump(con, s['item_id'])
        return _row(con, 'SELECT * FROM work_steps WHERE step_id=?', (step_id,))
    return _write(fn, db=db, actor=by, op='step_done', target=step_id, payload={'outcome': outcome, 'receipt': receipt, 'cost': cost})

def step_resolve(step_id, outcome, *, by, why, db=None, store=None) -> dict:
    db = _store(db, store)
    _need(outcome, ('delivered', 'failed', 'voided'), 'outcome')
    if not (why or '').strip():
        raise LedgerError('resolve 要寫理由(--why)')

    def fn(con):
        s = _row(con, 'SELECT * FROM work_steps WHERE step_id=?', (step_id,))
        if not s:
            raise LedgerError(f'沒有這一步:{step_id}')
        if s['state'] != 'unknown':
            raise LedgerError(f"{step_id} 現在是 {s['state']},只有 unknown 需要 resolve")
        con.execute("UPDATE work_steps SET state=?, ended_at=?, note=COALESCE(note || ' | ', '') || ? WHERE step_id=?", (outcome, _now(), f'resolve by {by}: {why.strip()}', step_id))
        _bump(con, s['item_id'])
        return _row(con, 'SELECT * FROM work_steps WHERE step_id=?', (step_id,))
    return _write(fn, db=db, actor=by, op='step_resolve', target=step_id, payload={'outcome': outcome, 'why': why})

def recover(item_id=None, *, by, owner_prefix=None, alive_owner=None, db=None, store=None) -> dict:
    db = _store(db, store)

    def fn(con):
        sql, args = ("SELECT step_id, item_id, irreversible FROM work_steps WHERE state='sending'", [])
        if item_id:
            sql += ' AND item_id=?'
            args.append(item_id)
        if owner_prefix:
            sql += " AND owner LIKE ? ESCAPE '\\'"
            args.append(owner_prefix.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%')
        if alive_owner:
            sql += ' AND owner IS NOT ?'
            args.append(alive_owner)
        hit = _rows(con, sql, args)
        for s in hit:
            con.execute("UPDATE work_steps SET state='unknown', note=COALESCE(note || ' | ', '') || ? WHERE step_id=?", (f'recover {_now()}: 重開時還沒回執', s['step_id']))
        for it in sorted({s['item_id'] for s in hit}):
            _bump(con, it)
        return {'unknown': [s['step_id'] for s in hit], 'irreversible': [s['step_id'] for s in hit if s['irreversible']]}
    return _write(fn, db=db, actor=by, op='recover', target=item_id or '*', payload={'item': item_id, 'owner_prefix': owner_prefix, 'alive_owner': alive_owner})

def artifact_add(item_id, kind, ref, *, by, sha=None, step=None, note=None, db=None, store=None) -> dict:
    db = _store(db, store)
    _need(kind, ART_KINDS, 'kind')
    if not (ref or '').strip():
        raise LedgerError('ref 不能空')

    def fn(con):
        _task(con, item_id)
        if step and (not _row(con, 'SELECT 1 AS x FROM work_steps WHERE step_id=? AND item_id=?', (step, item_id))):
            raise LedgerError(f'步驟 {step} 不屬於任務 {item_id}')
        cur = con.execute('INSERT INTO work_artifacts (item_id, kind, ref, sha, step_id, note, created_at, created_by) VALUES (?,?,?,?,?,?,?,?)', (item_id, kind, ref.strip(), sha, step, note, _now(), by))
        _bump(con, item_id)
        return _row(con, 'SELECT * FROM work_artifacts WHERE seq=?', (cur.lastrowid,))
    return _write(fn, db=db, actor=by, op='artifact_add', target=item_id, payload={'kind': kind, 'ref': ref, 'sha': sha})

def _control(con, item_id) -> dict:
    c = _row(con, 'SELECT * FROM work_control WHERE item_id=?', (item_id,))
    if not c:
        raise LedgerError(f'任務 {item_id} 沒有操作權紀錄')
    c['scope'] = json.loads(c['scope'] or '[]')
    c['doc'] = json.loads(c['doc'] or '{}')
    return c

def control_take(item_id, *, by, scope, base_head=None, base_dirty=None, expect_version=None, note=None, db=None, store=None) -> dict:
    db = _store(db, store)
    scope = [str(s) for s in scope or [] if str(s).strip()]
    if not scope:
        raise LedgerError('接手要給 scope(至少一個路徑)')

    def fn(con):
        c = _control(con, item_id)
        if expect_version is not None and int(expect_version) != c['version']:
            raise LedgerError(f"操作權版本衝突:現在第 {c['version']} 版,你以為第 {expect_version} 版")
        if c['holder'] == 'human':
            raise LedgerError(f"{item_id} 已經是人持有中({c['holder_who']},{c['since']} 起)")
        v = c['version'] + 1
        at = _now()
        con.execute("UPDATE work_control SET holder='human', holder_who=?, scope=?, version=?, since=?, base_head=?, doc=? WHERE item_id=?", (by, _j([norm_path(s) for s in scope]), v, at, base_head, _j({'base_dirty': base_dirty or {}}), item_id))
        con.execute('INSERT INTO work_control_log (item_id, at, frm, to_, who, version, note) VALUES (?,?,?,?,?,?,?)', (item_id, at, c['holder'], 'human', by, v, note))
        _bump(con, item_id)
        if _task(con, item_id)['state'] == 'running':
            con.execute("UPDATE work_tasks SET state='paused' WHERE item_id=?", (item_id,))
        return _control(con, item_id)
    return _write(fn, db=db, actor=by, op='control_take', target=item_id, payload={'scope': scope, 'base_head': base_head})

def control_set_base(item_id, *, by, base_dirty, db=None, store=None) -> dict:
    db = _store(db, store)

    def fn(con):
        c = _control(con, item_id)
        if c['holder'] != 'human' or c['holder_who'] != by:
            raise LedgerError('只有正在接手的那個人能重拍起點')
        doc = {**c['doc'], 'base_dirty': base_dirty or {}, 'base_reset_at': _now()}
        con.execute('UPDATE work_control SET doc=? WHERE item_id=?', (_j(doc), item_id))
        return _control(con, item_id)
    return _write(fn, db=db, actor=by, op='control_set_base', target=item_id, payload={})

def control_give(item_id, *, by, expect_version=None, note=None, changed=None, db=None, store=None) -> dict:
    db = _store(db, store)

    def fn(con):
        c = _control(con, item_id)
        if expect_version is not None and int(expect_version) != c['version']:
            raise LedgerError(f"操作權版本衝突:現在第 {c['version']} 版,你以為第 {expect_version} 版")
        if c['holder'] != 'human':
            raise LedgerError(f'{item_id} 現在不是人持有,沒有東西可交回')
        v = c['version'] + 1
        at = _now()
        doc = {**c['doc'], 'last_handback': {'at': at, 'by': by, 'changed': changed or []}}
        con.execute("UPDATE work_control SET holder='ai', holder_who=NULL, scope='[]', version=?, since=?, doc=? WHERE item_id=?", (v, at, _j(doc), item_id))
        con.execute('INSERT INTO work_control_log (item_id, at, frm, to_, who, version, note) VALUES (?,?,?,?,?,?,?)', (item_id, at, 'human', 'ai', by, v, _j({'note': note, 'changed': changed or []})))
        _bump(con, item_id)
        if _task(con, item_id)['state'] == 'paused':
            con.execute("UPDATE work_tasks SET state='running' WHERE item_id=?", (item_id,))
        return _control(con, item_id)
    return _write(fn, db=db, actor=by, op='control_give', target=item_id, payload={'changed': changed or [], 'note': note})

def control_show(item_id, *, db=None, store=None) -> dict:
    db = _store(db, store)
    con = _ro(db)
    if con is None:
        raise LedgerError('任務帳還沒建')
    if not _has_tables(con):
        con.close()
        raise LedgerError('任務帳還沒建')
    try:
        return _control(con, item_id)
    finally:
        con.close()

def check_write(path, *, session=None, db=None, store=None) -> dict:
    try:
        con = _store(db, store).read()
    except (sqlite3.Error, OSError, ValueError, TypeError, LedgerError) as e:
        return {'allow': True, 'reason': f'任務帳打不開({type(e).__name__}),放行'}
    if con is None:
        return {'allow': True, 'reason': '沒有狀態庫,放行'}
    try:
        if not _has_tables(con):
            return {'allow': True, 'reason': '任務帳還沒建,放行'}
        try:
            off = con.execute('SELECT value FROM meta WHERE key=?', (SWITCH_KEY,)).fetchone()
        except (sqlite3.Error, OSError, ValueError, TypeError, LedgerError):
            off = None
        if off and off[0] == '1':
            return check_snapshot_write(None, (), enabled=False)
        controls = _rows(con, "SELECT item_id, holder, holder_who, since, scope FROM work_control WHERE holder='human'")
        for control in controls:
            control['scope'] = json.loads(control['scope'] or '[]')
        return check_snapshot_write(norm_path(path), controls)
    except (sqlite3.Error, OSError, ValueError, TypeError, LedgerError) as e:
        return {'allow': True, 'reason': f'任務帳讀取失敗({type(e).__name__}),放行'}
    finally:
        con.close()

def _parser():
    import argparse
    p = argparse.ArgumentParser(description='任務帳(AI 工作台 1A)')
    p.add_argument('--db', required=True)
    sub = p.add_subparsers(dest='cmd', required=True)
    t = sub.add_parser('task').add_subparsers(dest='sub', required=True)
    a = t.add_parser('add')
    a.add_argument('--kind', required=True)
    a.add_argument('--title', required=True)
    for k in ('line', 'decision', 'goal', 'parent'):
        a.add_argument(f'--{k}')
    a.add_argument('--by', required=True)
    a = t.add_parser('show')
    a.add_argument('item_id')
    a = t.add_parser('list')
    a.add_argument('--line')
    a.add_argument('--state')
    a.add_argument('--limit', type=int, default=50)
    a = t.add_parser('state')
    a.add_argument('item_id')
    a.add_argument('state')
    a.add_argument('--by', required=True)
    a.add_argument('--expect-version', type=int)
    a = t.add_parser('link')
    a.add_argument('item_id')
    a.add_argument('--shift', required=True)
    for k in ('session', 'provider', 'model', 'worktree', 'role'):
        a.add_argument(f'--{k}')
    a.add_argument('--by', required=True)
    s = sub.add_parser('step').add_subparsers(dest='sub', required=True)
    a = s.add_parser('intent')
    a.add_argument('item_id')
    a.add_argument('--action', required=True)
    a.add_argument('--layer', default='system')
    a.add_argument('--target')
    a.add_argument('--irreversible', action='store_true')
    a.add_argument('--idem-key')
    a.add_argument('--model')
    a.add_argument('--note')
    a.add_argument('--by', required=True)
    a = s.add_parser('done')
    a.add_argument('step_id')
    a.add_argument('--outcome', required=True)
    a.add_argument('--receipt')
    a.add_argument('--evidence')
    a.add_argument('--cost', type=float)
    a.add_argument('--by', required=True)
    a = s.add_parser('resolve')
    a.add_argument('step_id')
    a.add_argument('--outcome', required=True)
    a.add_argument('--why', required=True)
    a.add_argument('--by', required=True)
    a = sub.add_parser('recover')
    a.add_argument('item_id', nargs='?')
    a.add_argument('--owner-prefix')
    a.add_argument('--by', required=True)
    a = sub.add_parser('switch')
    a.add_argument('state', choices=('on', 'off'))
    a.add_argument('--why', required=True)
    a.add_argument('--by', required=True)
    r = sub.add_parser('artifact').add_subparsers(dest='sub', required=True)
    a = r.add_parser('add')
    a.add_argument('item_id')
    a.add_argument('--kind', required=True)
    a.add_argument('--ref', required=True)
    a.add_argument('--sha')
    a.add_argument('--step')
    a.add_argument('--note')
    a.add_argument('--by', required=True)
    c = sub.add_parser('control').add_subparsers(dest='sub', required=True)
    a = c.add_parser('take')
    a.add_argument('item_id')
    a.add_argument('--scope', action='append', required=True)
    a.add_argument('--base-head')
    a.add_argument('--expect-version', type=int)
    a.add_argument('--note')
    a.add_argument('--by', required=True)
    a = c.add_parser('give')
    a.add_argument('item_id')
    a.add_argument('--expect-version', type=int)
    a.add_argument('--note')
    a.add_argument('--by', required=True)
    a = c.add_parser('show')
    a.add_argument('item_id')
    a = sub.add_parser('check-write')
    a.add_argument('path')
    a.add_argument('--session')
    return p

def main(argv=None) -> int:
    a = _parser().parse_args(argv)
    db = a.db
    try:
        if a.cmd == 'task':
            if a.sub == 'add':
                out = task_add(a.kind, a.title, by=a.by, line=a.line, decision=a.decision, goal=a.goal, parent=a.parent, db=db)
            elif a.sub == 'show':
                out = task_show(a.item_id, db=db)
            elif a.sub == 'list':
                out = task_list(line=a.line, state=a.state, limit=a.limit, db=db)
            elif a.sub == 'state':
                out = task_state(a.item_id, a.state, by=a.by, expect_version=a.expect_version, db=db)
            else:
                out = task_link(a.item_id, a.shift, by=a.by, session=a.session, provider=a.provider, model=a.model, worktree=a.worktree, role=a.role, db=db)
        elif a.cmd == 'step':
            if a.sub == 'intent':
                out = step_intent(a.item_id, a.action, by=a.by, layer=a.layer, target=a.target, irreversible=a.irreversible, idem_key=a.idem_key, model=a.model, note=a.note, db=db)
            elif a.sub == 'done':
                ev = json.loads(a.evidence) if a.evidence else None
                out = step_done(a.step_id, a.outcome, by=a.by, receipt=a.receipt, evidence=ev, cost=a.cost, db=db)
            else:
                out = step_resolve(a.step_id, a.outcome, by=a.by, why=a.why, db=db)
        elif a.cmd == 'recover':
            out = recover(a.item_id, by=a.by, owner_prefix=a.owner_prefix, db=db)
        elif a.cmd == 'switch':
            out = switch(a.state == 'on', by=a.by, why=a.why, db=db)
        elif a.cmd == 'artifact':
            out = artifact_add(a.item_id, a.kind, a.ref, by=a.by, sha=a.sha, step=a.step, note=a.note, db=db)
        elif a.cmd == 'control':
            if a.sub == 'take':
                out = control_take(a.item_id, by=a.by, scope=a.scope, base_head=a.base_head, expect_version=a.expect_version, note=a.note, db=db)
            elif a.sub == 'give':
                out = control_give(a.item_id, by=a.by, expect_version=a.expect_version, note=a.note, db=db)
            else:
                out = control_show(a.item_id, db=db)
        else:
            out = check_write(a.path, session=a.session, db=db)
            print(json.dumps(out, ensure_ascii=False))
            return 0 if out['allow'] else 3
    except (LedgerError, json.JSONDecodeError) as e:
        print(json.dumps({'ok': False, 'error': str(e)}, ensure_ascii=False))
        return 2
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0
