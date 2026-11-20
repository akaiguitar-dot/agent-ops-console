"""持久狀態與待送命令(SQLite)。

儲存與交易策略:
  - WAL;自己管交易(isolation_level=None);寫入一律 BEGIN IMMEDIATE,多程式同時寫會排隊;
  - 第一次建庫 / 切 WAL 撞「database is locked」不走 busy_timeout → 迴圈重試(抓到的坑)。

核心保證:同一個交易裡保存「事件 + 新工作狀態 + 待送命令」。
  - 同事件重送 → 唯一鍵擋下,不重複產生邏輯效果(回 duplicate);
  - 兩班同時回報 → expected_version 在交易內檢查,衝突方拿到 conflict 要重讀;
  - 事件亂序 → causation_id 指的事件還沒到就先停車(parked),原因事件一到就接著處理;
  - 交易中斷 → 全部 ROLLBACK,沒有半套;重開後從庫接續,待送命令還在。

這個檔不送任何東西、不連網、不開班、不呼叫 AI。送命令在 dispatcher.py,而且只吃注入進來的 sender。
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import time
from pathlib import Path

from ops_core.core import card_gate
from ops_core.core.engine import decide
from ops_core.core.g3_ids import IdError, receipt_id
from ops_core.core.schema import check_command, check_event, check_receipt

DDL = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS items(
  item_id TEXT PRIMARY KEY, version INTEGER NOT NULL, state TEXT NOT NULL, doc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events(
  seq INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL UNIQUE, dedupe_key TEXT NOT NULL UNIQUE,
  item_id TEXT NOT NULL, type TEXT NOT NULL, outcome TEXT NOT NULL, reason TEXT NOT NULL, body TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_events_item ON events(item_id, seq);
CREATE TABLE IF NOT EXISTS parked(
  event_id TEXT PRIMARY KEY, dedupe_key TEXT NOT NULL UNIQUE, causation_id TEXT NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS commands(
  seq INTEGER PRIMARY KEY AUTOINCREMENT, command_id TEXT NOT NULL UNIQUE, item_id TEXT NOT NULL,
  event_id TEXT NOT NULL, kind TEXT NOT NULL, state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
  receipt_id TEXT, body TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_commands_state ON commands(state, seq);
CREATE TABLE IF NOT EXISTS receipts(
  receipt_id TEXT PRIMARY KEY, command_id TEXT NOT NULL, outcome TEXT NOT NULL, at TEXT NOT NULL, reason TEXT);
CREATE TABLE IF NOT EXISTS configs(config_hash TEXT PRIMARY KEY, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS conflicts(
  id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL, item_id TEXT NOT NULL, reason TEXT NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS goal_contracts(parent_id TEXT PRIMARY KEY, goal TEXT NOT NULL, mapping TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS projection_snapshot(id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL, sha256 TEXT NOT NULL, event_seq INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS command_sent(command_id TEXT PRIMARY KEY, first_claimed_at REAL NOT NULL);
"""
SCHEMA_VERSION = "1"
HOME_DIR_NAME = ".ops-core"                      # 預設受保護的「正式資料夾」名稱
PROTECTED_DIRS_ENV = "OPS_CORE_PROTECTED_DIRS"   # 逗號分隔,可追加其他要保護的資料夾名稱(例:你的正式狀態庫所在資料夾)
# 共用連線以表名前綴隔離,免得跟呼叫端的 meta / events 撞名。
# 前綴 "" = 原本的離線庫,行為完全不變。
TABLES = ("command_sent", "projection_snapshot", "goal_contracts", "conflicts", "configs", "receipts", "commands", "parked", "events",
          "items", "meta", "ix_events_item", "ix_commands_state")
# 單引號字串常值整段跳過(SQL 的 '' 是跳脫);只有第 2 組(表名)會加前綴。
_TABLE_RE = re.compile(r"('(?:[^']|'')*')|(?<![\w.])(" + "|".join(TABLES) + r")(?!\w)")

# 審查 P1:SQLite 也接受 'meta'、main.meta 這種表名,上面的改寫會漏掉。
# 所以執行當下再掛 SQLite authorizer:這一句實際碰到的每個表 / 索引名都要是前綴開頭(或 SQLite 內部表),
# 否則 SQLite 直接拒絕(sqlite3.DatabaseError: not authorized)。不在下表的動作(ATTACH、PRAGMA、暫存表、
# 觸發器、檢視表…)一律拒絕;store 自己只用得到下表這些。
_AUTH_NAMED = {   # 動作 → 哪幾個參數是表 / 索引名(0 = arg1、1 = arg2)
    sqlite3.SQLITE_READ: (0,), sqlite3.SQLITE_UPDATE: (0,), sqlite3.SQLITE_INSERT: (0,), sqlite3.SQLITE_DELETE: (0,),
    sqlite3.SQLITE_CREATE_TABLE: (0,), sqlite3.SQLITE_DROP_TABLE: (0,),
    sqlite3.SQLITE_CREATE_INDEX: (0, 1), sqlite3.SQLITE_DROP_INDEX: (0, 1), sqlite3.SQLITE_REINDEX: (0,),
}
_AUTH_FREE = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_SAVEPOINT}
_SCHEMA_TABLES = frozenset({"sqlite_master", "sqlite_schema"})


def _auth_check(prefix, action, arg1, arg2, db):
    """SQLite authorizer 的判斷:這一句實際碰到的每個表 / 索引名都要是前綴開頭。"""
    if action in _AUTH_FREE:
        return sqlite3.SQLITE_OK
    idx = _AUTH_NAMED.get(action)
    if idx is None or db not in (None, "main"):
        return sqlite3.SQLITE_DENY
    names = (arg1, arg2)
    # SQLite 內部表:都可讀;sqlite_master / sqlite_schema 的寫入是建表 / 建索引時 SQLite 自己記的(直接改它會被
    # SQLite 本身拒絕),放行;sqlite_sequence 等其他內部表不准寫(直接改會動到正式表的自動編號),
    # 只准空庫第一次建 AUTOINCREMENT 表時由 SQLite 自己建出 sqlite_sequence
    ok = all(names[i] and (names[i].startswith((prefix, "sqlite_autoindex_" + prefix)) or names[i] in _SCHEMA_TABLES
                           or (action == sqlite3.SQLITE_READ and names[i].startswith("sqlite_"))
                           or (action == sqlite3.SQLITE_CREATE_TABLE and names[i] == "sqlite_sequence")) for i in idx)
    return sqlite3.SQLITE_OK if ok else sqlite3.SQLITE_DENY


class _NoCopy:
    """不准 copy / deepcopy / pickle(B 類 P2:copy.copy 會讓兩個包裝共用同一個原生物件)。"""
    __slots__ = ()

    def __copy__(self):
        raise TypeError(f"{type(self).__name__} 不能複製")

    def __deepcopy__(self, memo):
        raise TypeError(f"{type(self).__name__} 不能複製")

    def __reduce_ex__(self, protocol):
        raise TypeError(f"{type(self).__name__} 不能序列化")


class _PrefixedCon(_NoCopy):
    """把 SQL 裡的表名換成加前綴的版本。只換整個字(receipt_id 這種欄位不會被換)、不換字串常值('parked' 照原樣)。
    只放行白名單上的連線功能(commit / rollback / total_changes / in_transaction / close);
    其他(cursor、backup、iterdump…)會繞過改寫、直接打到正式 state.db 自己的 meta / events 表 → 一律 AttributeError。
    審查 P1:改寫是盡力而為,真正的保證是執行時的 SQLite authorizer(_auth_check):碰到沒加前綴的表就拒絕。
    複審 P1:execute 系列回傳受控的 _GuardedCursor(不是原生 cursor),cursor 上再下 SQL 一樣經過改寫與 authorizer。
    outer_authorizer:呼叫端在這條連線上原本掛的 authorizer。Python 讀不到連線上已掛的回呼,所以有掛的呼叫端**必須**
    傳進來;執行期間兩邊都放行才放行,執行完恢復成它(沒傳 = 原本沒掛,恢復成 None)。
    B 類 P2(審查班):原生連線只關在 __init__ 的閉包裡,不是屬性(沒有 _con、沒有 __dict__、不能加屬性、不能複製)。
    限制:同一個程序裡的程式仍能用 __closure__ / gc 這類內省硬挖出來;這層擋的是「順手拿到原生物件」,不是惡意程式碼。"""

    __slots__ = ("_ops",)

    def __init__(self, con, prefix, outer_authorizer=None):
        cache = {}

        def sql_of(sql):
            out = cache.get(sql)
            if out is None:
                out = cache[sql] = _TABLE_RE.sub(lambda m: m.group(1) or prefix + m.group(2), sql)
            return out

        def both(action, arg1, arg2, db, source):
            r = _auth_check(prefix, action, arg1, arg2, db)
            if r != sqlite3.SQLITE_OK or outer_authorizer is None:
                return r
            return outer_authorizer(action, arg1, arg2, db, source)

        def run(fn, sql, *a):
            """執行期間掛 authorizer(只在這一句準備時檢查);執行完恢復呼叫端原本那個,呼叫端自己的寫入不受影響。"""
            con.set_authorizer(both)
            try:
                return fn(sql_of(sql), *a)
            finally:
                con.set_authorizer(outer_authorizer)

        def ops(name, *a):
            if name in ("execute", "executemany", "executescript"):
                return _GuardedCursor(self, run, run(getattr(con, name), *a))
            if name in ("commit", "rollback", "close"):
                return getattr(con, name)()
            if name in ("in_transaction", "total_changes"):
                return getattr(con, name)
            raise AttributeError(name)

        self._ops = ops

    def execute(self, sql, *a):
        return self._ops("execute", sql, *a)

    def executemany(self, sql, *a):
        return self._ops("executemany", sql, *a)

    def executescript(self, sql):
        return self._ops("executescript", sql)

    def commit(self):
        return self._ops("commit")

    def rollback(self):
        return self._ops("rollback")

    def close(self):
        return self._ops("close")

    @property
    def in_transaction(self):
        return self._ops("in_transaction")

    @property
    def total_changes(self):
        return self._ops("total_changes")

    def __getattr__(self, name):
        raise AttributeError(f"_PrefixedCon 不放行 {name}(會繞過表名前綴)")


class _GuardedCursor(_NoCopy):
    """_PrefixedCon 回傳的 cursor:讀結果照原生 cursor;再下 SQL 一樣經過改寫與 authorizer;
    .connection 給回受控的 _PrefixedCon。B 類 P2:每個功能都是明確的方法(不轉交原生 bound method,
    __self__ 拿不到原生 cursor)、__iter__ 回傳自己、原生 cursor 只關在閉包裡、不能複製。其他屬性一律 AttributeError。"""

    __slots__ = ("_ops",)

    def __init__(self, owner, run, cur):
        def ops(name, *a):
            if name in ("execute", "executemany", "executescript"):
                run(getattr(cur, name), *a)
                return None
            if name in ("fetchone", "fetchall", "fetchmany", "close"):
                return getattr(cur, name)(*a)
            if name in ("rowcount", "lastrowid", "description", "arraysize"):
                return getattr(cur, name)
            if name == "next":
                return next(cur)
            if name == "set_arraysize":
                cur.arraysize = a[0]
                return None
            if name == "connection":
                return owner
            raise AttributeError(name)

        self._ops = ops

    def execute(self, sql, *a):
        self._ops("execute", sql, *a)
        return self

    def executemany(self, sql, *a):
        self._ops("executemany", sql, *a)
        return self

    def executescript(self, sql):
        self._ops("executescript", sql)
        return self

    def fetchone(self):
        return self._ops("fetchone")

    def fetchall(self):
        return self._ops("fetchall")

    def fetchmany(self, size=None):
        """簽章跟 sqlite3.Cursor.fetchmany 一樣:不給 = 照 arraysize(第 4 段 B 類)。"""
        return self._ops("fetchmany") if size is None else self._ops("fetchmany", size)

    def close(self):
        return self._ops("close")

    @property
    def rowcount(self):
        return self._ops("rowcount")

    @property
    def lastrowid(self):
        return self._ops("lastrowid")

    @property
    def description(self):
        return self._ops("description")

    @property
    def arraysize(self):
        return self._ops("arraysize")

    @arraysize.setter
    def arraysize(self, value):
        self._ops("set_arraysize", value)

    @property
    def connection(self):
        return self._ops("connection")

    def __iter__(self):
        return self

    def __next__(self):
        return self._ops("next")

    def __getattr__(self, name):
        raise AttributeError(f"_GuardedCursor 不放行 {name}(會繞過表名前綴)")


class StoreError(Exception):
    pass


def _ddl_statements():
    return [x.strip() for x in DDL.split(";") if x.strip()]


class ApplyResult:
    __slots__ = ("outcome", "reason", "item", "command_ids", "seq")

    def __init__(self, outcome, reason="", item=None, command_ids=(), seq=None):
        self.outcome, self.reason, self.item, self.command_ids, self.seq = outcome, reason, item, list(command_ids), seq

    def __repr__(self):
        return f"ApplyResult({self.outcome!r}, {self.reason!r}, cmds={self.command_ids})"


def _j(o):
    return json.dumps(o, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def protected_dir_names() -> set:
    import os
    extra = {x.strip().lower() for x in os.environ.get(PROTECTED_DIRS_ENV, "").split(",") if x.strip()}
    return {HOME_DIR_NAME.lower()} | extra


def refuse_official_path(db: Path):
    """離線核心不接正式資料:任何在受保護資料夾(預設 .ops-core,可用 OPS_CORE_PROTECTED_DIRS 追加)底下的庫一律拒開。"""
    parts = {p.lower() for p in Path(db).resolve().parts}
    hit = parts & protected_dir_names()
    if hit:
        raise StoreError(f"離線核心不能開受保護資料夾 {sorted(hit)[0]} 底下的庫(那是正式資料):{db}")


class OpsStore:
    def __init__(self, db_path, busy_s: float = 30, require_trusted_source: bool = True, world=None, goal_authority=None,
                 verification_gate=None):
        if str(db_path) != ":memory:":
            refuse_official_path(Path(db_path))
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.path = str(db_path)
        self.busy_s = busy_s
        self.require_trusted_source = require_trusted_source
        self.world = world        # 開卡門檻要核對的外部事實(ops_core.core.card_gate.World);沒給 = 需要外部事實的理由一律驗不過(fail closed)
        self.goal_authority = goal_authority
        self.verification_gate = verification_gate  # 可信稽核回呼;None 時須用 audit_gate=block 才會因缺接頭拒絕結案
        self.fault = None          # 測試用:fault(point) 丟例外 / 結束程序,模擬交易中斷
        self.attached = False
        self.con = self._connect()

    @classmethod
    def attach(cls, con, *, prefix: str = "g3_", require_trusted_source: bool = True, world=None, goal_authority=None,
               verification_gate=None, busy_s: float = 60, outer_authorizer=None):
        """掛在呼叫端開好的連線上。
        - 表名加前綴;建表在呼叫端的交易裡做(SQLite 的 DDL 也是交易的一部分,回滾就一起不見)。
        - 預設強制可信來源(入口層要給 trusted_source);正式路徑不准用不驗來源的模式。
        - 不關這條連線(呼叫端的)。"""
        self = cls.__new__(cls)
        self.path, self.busy_s = None, busy_s
        self.require_trusted_source = require_trusted_source
        self.world, self.goal_authority, self.verification_gate = world, goal_authority, verification_gate
        self.fault, self.attached = None, True
        self.con = _PrefixedCon(con, prefix, outer_authorizer) if prefix else con   # 連線原本有掛 authorizer 就要傳進來
        for stmt in _ddl_statements():   # 不用 executescript:它會先偷偷 COMMIT 呼叫端的交易
            self.con.execute(stmt)
        self.con.execute("INSERT OR IGNORE INTO meta VALUES ('schema', ?)", (SCHEMA_VERSION,))
        return self

    def apply_in(self, event, trusted_source=None) -> ApplyResult:
        """在呼叫端已開的寫入交易裡套用事件(跟工作線 / 事件表 / 投影同一個交易;任何一步失敗整個回滾)。"""
        if not self.con.in_transaction:
            raise StoreError("apply_in 只能在呼叫端的寫入交易裡用")
        return self._process(event, trusted_source=trusted_source)

    # ---------- 連線與交易 ----------
    def _connect(self):
        con = sqlite3.connect(self.path, timeout=self.busy_s, isolation_level=None)
        con.execute(f"PRAGMA busy_timeout = {int(self.busy_s * 1000)}")
        deadline = time.monotonic() + max(self.busy_s, 1)
        while True:
            try:
                con.execute("PRAGMA journal_mode = WAL")
                con.execute("PRAGMA synchronous = NORMAL")
                con.executescript(DDL)
                con.execute("INSERT OR IGNORE INTO meta VALUES ('schema', ?)", (SCHEMA_VERSION,))
                return con
            except sqlite3.OperationalError as e:
                if ("locked" not in str(e) and "busy" not in str(e)) or time.monotonic() > deadline:
                    con.close()
                    raise
                time.sleep(0.05 + 0.1 * (os.getpid() % 5) / 5)

    def close(self):
        if not self.attached:
            self.con.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    @contextlib.contextmanager
    def txn(self, tries: int = 60):
        if self.attached and self.con.in_transaction:   # 掛在呼叫端交易上:跟著它一起提交 / 回滾
            yield self.con
            return
        for i in range(tries):
            try:
                self.con.execute("BEGIN IMMEDIATE")
                break
            except sqlite3.OperationalError as e:
                if "locked" not in str(e) and "busy" not in str(e):
                    raise
                time.sleep(0.05 + 0.02 * i)
        else:
            raise StoreError("庫被別的程式鎖住太久,稍後再試")
        try:
            yield self.con
            self._fault("before_commit")
            self.con.execute("COMMIT")
        except BaseException:
            try:          # COMMIT 自己失敗(磁碟滿、被中斷)時庫可能已自動回滾,這時 ROLLBACK 會報「沒有交易」→ 略過
                self.con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise

    def _fault(self, point):
        if self.fault:
            self.fault(point)

    # ---------- 讀 ----------
    def get_item(self, item_id):
        r = self.con.execute("SELECT doc FROM items WHERE item_id=?", (item_id,)).fetchone()
        return json.loads(r[0]) if r else None

    def bind_goal_contract(self, parent_id, goal, mapping):
        """隔離庫註冊總目標契約；不可覆寫，變更需求要走版本化遷移。"""
        from ops_core.adapters.goal_ac_view import goal_ac_view
        with self.txn():
            if self.goal_authority is None or self.goal_authority(goal.get("goalId"), goal.get("version"), parent_id) != (goal, mapping):
                raise StoreError("目標不符合可信來源")
            parent = self.get_item(parent_id)
            if not parent or parent.get("state") in ("done", "cancelled"):
                raise StoreError("總工作不存在或已終結")
            goal_ac_view(goal, parent_id, self.items(), mapping)
            vals = (_j(goal), _j(mapping))
            old = self.con.execute("SELECT goal,mapping FROM goal_contracts WHERE parent_id=?", (parent_id,)).fetchone()
            if old is not None:
                if tuple(old) != vals:
                    raise StoreError("總目標契約不可覆寫")
                return
            self.con.execute("INSERT INTO goal_contracts VALUES (?,?,?)", (parent_id, *vals))
            eid = "goal-contract:" + parent_id
            body = {"parent_id": parent_id, "goal": goal, "mapping": mapping}
            self.con.execute("INSERT INTO events(event_id,dedupe_key,item_id,type,outcome,reason,body) VALUES (?,?,?,?,?,?,?)",
                             (eid, eid, parent_id, "goal_contract_registered", "applied", "store:goal_contract", _j(body)))

    def items(self):
        return {r[0]: json.loads(r[1]) for r in self.con.execute("SELECT item_id, doc FROM items ORDER BY item_id")}

    def events(self, item_id=None, outcome=None):
        q, a = "SELECT seq, event_id, item_id, type, outcome, reason, body FROM events", []
        w = []
        if item_id:
            w.append("item_id=?")
            a.append(item_id)
        if outcome:
            w.append("outcome=?")
            a.append(outcome)
        if w:
            q += " WHERE " + " AND ".join(w)
        return [dict(seq=r[0], event_id=r[1], item_id=r[2], type=r[3], outcome=r[4], reason=r[5], body=json.loads(r[6]))
                for r in self.con.execute(q + " ORDER BY seq", a)]

    def commands(self, state=None, item_id=None):
        q, a, w = "SELECT body, state, attempts, receipt_id FROM commands", [], []
        if state:
            w.append("state=?")
            a.append(state)
        if item_id:
            w.append("item_id=?")
            a.append(item_id)
        if w:
            q += " WHERE " + " AND ".join(w)
        out = []
        for body, st, n, rid in self.con.execute(q + " ORDER BY seq", a):
            c = json.loads(body)
            c.update(state=st, attempts=n, receipt_id=rid)
            out.append(c)
        return out

    def command(self, command_id):
        r = self.con.execute("SELECT body, state, attempts, receipt_id FROM commands WHERE command_id=?", (command_id,)).fetchone()
        if not r:
            return None
        c = json.loads(r[0])
        c.update(state=r[1], attempts=r[2], receipt_id=r[3])
        return c

    def parked(self):
        return [json.loads(r[0]) for r in self.con.execute("SELECT body FROM parked ORDER BY rowid")]

    def conflicts(self):
        return [dict(event_id=r[0], item_id=r[1], reason=r[2]) for r in self.con.execute(
            "SELECT event_id, item_id, reason FROM conflicts ORDER BY id")]

    # ---------- 寫:事件 ----------
    def apply(self, event, trusted_source=None) -> ApplyResult:
        """提交一個事件。整個過程一個交易;回傳 ApplyResult。

        trusted_source:入口層(驗過身分的那一層)簽發的來源 {"kind","id"}。事件自己填的 source 不可信:
        給了 trusted_source 就必須跟事件上的一模一樣,否則拒絕(source_mismatch);
        建庫時 require_trusted_source=True 的話,沒給 trusted_source 一律拒絕(untrusted_source)。
        公開 API 預設強制驗證。只有離線演練可明確設 require_trusted_source=False。
        入口須在本程式外驗證身分與核准;不可把事件自填的 source 當成 trusted_source。"""
        with self.txn():
            return self._process(event, trusted_source=trusted_source)

    def _internal(self, event) -> ApplyResult:
        """儲存層 / 送出器**自己產生**的事件(回執、送達不明、查證結果、撤銷)。來源就是這個程式本身,不需要入口層簽發
        (嚴格來源模式只管外面送進來的事件);但結果必須是「套用成功 / 遲到歷史 / 重複」其中之一 ——
        被拒、衝突、停車都代表核心跟實體狀態對不上,這時直接丟例外讓整個交易回滾,不留半套(複審 ①)。"""
        r = self._process(event, rechecked=True)
        if r.outcome not in ("applied", "history_only", "duplicate"):
            raise StoreError(f"內部事件 {event.get('event_id')} 沒被核心接受({r.outcome}:{r.reason}),整個交易回滾")
        return r

    def _process(self, event, trusted_source=None, rechecked=False) -> ApplyResult:
        con = self.con
        if not isinstance(event, dict):
            return ApplyResult("rejected", "invalid_event: not an object")
        eid, dkey = event.get("event_id"), event.get("dedupe_key")
        if isinstance(eid, str) and isinstance(dkey, str):
            row = con.execute("SELECT outcome FROM events WHERE event_id=? OR dedupe_key=?", (eid, dkey)).fetchone()
            if row:
                return ApplyResult("duplicate", f"already_recorded:{row[0]}")
            if con.execute("SELECT 1 FROM parked WHERE event_id=? OR dedupe_key=?", (eid, dkey)).fetchone():
                return ApplyResult("duplicate", "already_parked")
        store_reject = None
        if not rechecked:
            if trusted_source is not None and event.get("source") != trusted_source:
                store_reject = "store:source_mismatch"
            elif trusted_source is None and self.require_trusted_source:
                store_reject = "store:untrusted_source"
        if store_reject:        # 來源不可信:不留事件、不消耗去重鍵(入口層補上正確的簽發後可以原樣重交),只記診斷
            con.execute("INSERT INTO conflicts(event_id,item_id,reason,body) VALUES (?,?,?,?)",
                        (str(eid), str(event.get("item_id")), store_reject, _j(event)))
            return ApplyResult("rejected", store_reject)
        # 先驗事件,再談因果停車:缺欄位、指向自己的垃圾事件不能永久停在停車場(審查 ⑦)
        invalid = (not store_reject) and bool(check_event(event))
        cause = event.get("causation_id") if (not invalid and not store_reject) else None
        if cause:
            r = con.execute("SELECT outcome FROM events WHERE event_id=?", (cause,)).fetchone()
            if r is None:
                if isinstance(eid, str) and isinstance(dkey, str):
                    con.execute("INSERT INTO parked VALUES (?,?,?,?)", (eid, dkey, cause, _j(event)))
                return ApplyResult("parked", f"waiting_for:{cause}")
            if r[0] != "applied":
                store_reject = f"store:cause_not_applied:{cause}"
        item = self.get_item(event["item_id"]) if isinstance(event, dict) and isinstance(event.get("item_id"), str) else None
        pending_goal = None
        if not store_reject and not invalid and event.get("type") == "request_received":
            from ops_core.core.goal_reference import resolve_goal_contract
            p = event.get("payload") or {}
            _, pending_goal, store_reject = resolve_goal_contract(p, event["item_id"], self.goal_authority)
        if not store_reject and not invalid and isinstance(item, dict) and (item.get("policy") or {}).get("card_gate") is True:
            bad = card_gate.check_event(event, self.world)       # 開卡 / 卡住門檻:理由 + 證據由程式驗;驗不過 → 事件記成 rejected,由入口層退回提案的人
            if bad:
                store_reject = "card_gate:" + bad
        if store_reject:
            d = None
            outcome, reason = "rejected", store_reject
        else:
            d = (decide(item, event) if self.verification_gate is None    # 沒接結案接頭:跟原本一模一樣的呼叫
                 else decide(item, event, verification_gate=self.verification_gate))
            outcome, reason = d.outcome, d.reason
            if outcome == "applied" and event.get("type") == "verification_concluded" and (event.get("payload") or {}).get("verdict") == "pass":
                contract = con.execute("SELECT goal,mapping FROM goal_contracts WHERE parent_id=?", (event.get("item_id"),)).fetchone()
                if not contract:
                    from ops_core.core.goal_reference import goal_refs
                    start = con.execute("SELECT body FROM events WHERE item_id=? AND type='request_received' AND outcome='applied' ORDER BY seq LIMIT 1", (event.get("item_id"),)).fetchone()
                    try:
                        required = bool(start and goal_refs(json.loads(start[0]).get("payload") or {}))
                    except (ValueError, TypeError):
                        required = True
                    if required:
                        outcome, reason, d = "rejected", "store:goal_contract_missing", None
                if contract:
                    from ops_core.adapters.goal_ac_view import goal_ac_view, GoalMappingError
                    try:
                        view = goal_ac_view(json.loads(contract[0]), event["item_id"], self.items(), json.loads(contract[1]))
                        if not view["ready_for_review"]:
                            outcome, reason, d = "rejected", "goal:missing_or_stale_evidence", None
                    except (GoalMappingError, ValueError, TypeError, KeyError):
                        outcome, reason, d = "rejected", "goal:invalid_contract", None
            if outcome == "conflict":
                con.execute("INSERT INTO conflicts(event_id,item_id,reason,body) VALUES (?,?,?,?)",
                            (event["event_id"], event["item_id"], reason, _j(event)))
                return ApplyResult("conflict", reason, item)
        if not (isinstance(eid, str) and isinstance(dkey, str) and isinstance(event.get("item_id"), str)
                and isinstance(event.get("type"), str)):
            return ApplyResult("rejected", reason)            # 連身分欄位都沒有的垃圾:無從記錄
        cur = con.execute("INSERT INTO events(event_id,dedupe_key,item_id,type,outcome,reason,body) VALUES (?,?,?,?,?,?,?)",
                          (eid, dkey, event["item_id"], event["type"], outcome, reason, _j(event)))
        seq = cur.lastrowid
        self._fault("after_event_insert")
        cmd_ids = []
        followups = []
        if outcome == "applied":
            new = d.item
            if pending_goal:
                from ops_core.adapters.goal_ac_view import goal_ac_view, GoalMappingError
                try:
                    goal_ac_view(pending_goal[0], new["item_id"], {new["item_id"]: new}, pending_goal[1])
                except (GoalMappingError, ValueError, TypeError, KeyError) as ex:
                    raise StoreError("目標對照表無效") from ex
            if item is None:
                con.execute("INSERT INTO items VALUES (?,?,?,?)", (new["item_id"], new["version"], new["state"], _j(new)))
            else:
                n = con.execute("UPDATE items SET version=?, state=?, doc=? WHERE item_id=? AND version=?",
                                (new["version"], new["state"], _j(new), new["item_id"], item["version"])).rowcount
                if n != 1:
                    raise StoreError("樂觀鎖失敗:工作檔在交易內被改過(不該發生)")
            if pending_goal:
                goal, mapping = pending_goal
                con.execute("INSERT INTO goal_contracts VALUES (?,?,?)", (new["item_id"], _j(goal), _j(mapping)))
                geid = "goal-contract:" + new["item_id"]
                body = {"parent_id": new["item_id"], "goal": goal, "mapping": mapping}
                con.execute("INSERT INTO events(event_id,dedupe_key,item_id,type,outcome,reason,body) VALUES (?,?,?,?,?,?,?)",
                            (geid, geid, new["item_id"], "goal_contract_registered", "applied", "store:goal_contract", _j(body)))
            self._fault("after_item_update")
            for c in d.commands:
                bad = check_command(c)
                if bad:
                    raise StoreError("核心產生了不合 Schema 的命令: " + "; ".join(bad))
                con.execute("INSERT INTO commands(command_id,item_id,event_id,kind,state,attempts,receipt_id,body) VALUES (?,?,?,?,?,0,NULL,?)",
                            (c["command_id"], c["item_id"], c["event_id"], c["kind"], "pending", _j(c)))
                cmd_ids.append(c["command_id"])
            self._fault("after_commands_insert")
            for cid in d.void_command_ids:
                # 取消:只有「還沒送出(pending)」或「確認沒送到(unknown→核對過)」的才能作廢;已送出的留著核對
                n = con.execute("UPDATE commands SET state='voided' WHERE command_id=? AND state IN ('pending','unknown')", (cid,)).rowcount
                if n and new["commands"].get(cid, {}).get("status") == "cancel_requested":
                    followups.append(cid)
            for cid in d.requeue_command_ids:
                con.execute("UPDATE commands SET state='pending', receipt_id=NULL WHERE command_id=? AND state='unknown'", (cid,))
        for cid in followups:      # 帳本也要記「作廢」(內部事件,可重播)
            self._internal({
                "schema": "ops-core.event/1", "event_id": f"void:{cid}", "dedupe_key": f"void:{cid}",
                "type": "command_voided", "item_id": event["item_id"], "source": {"kind": "runtime", "id": "store"},
                "causation_id": eid, "expected_version": None, "at": event["at"], "payload": {"command_id": cid}})
        # 這個事件到了 → 放行等它的亂序事件
        for (body,) in con.execute("SELECT body FROM parked WHERE causation_id=? ORDER BY rowid", (eid,)).fetchall():
            ev2 = json.loads(body)
            con.execute("DELETE FROM parked WHERE event_id=?", (ev2["event_id"],))
            self._process(ev2, rechecked=True)
        return ApplyResult(outcome, reason, self.get_item(event["item_id"]), cmd_ids, seq)

    # ---------- 配置快照與統一任務紀錄 ----------
    def save_config(self, snapshot: dict):
        """有效配置快照(以 hash 為鍵,內容相同就不重寫)。快照內的 hash 必須真的是內容的 hash。"""
        from ops_core.core.factory_loader import canon, snapshot_hash
        h = snapshot["hash"]
        if snapshot_hash(snapshot) != h:
            raise StoreError("配置快照的 hash 跟內容對不上,不存")
        with self.txn():
            self.con.execute("INSERT OR IGNORE INTO configs VALUES (?,?)", (h, canon(snapshot)))
        return h

    def configs(self):
        return {r[0]: json.loads(r[1]) for r in self.con.execute("SELECT config_hash, body FROM configs")}

    def receipts(self, item_id=None):
        q = "SELECT r.receipt_id, r.command_id, r.outcome, r.at, r.reason FROM receipts r"
        a = []
        if item_id:
            q += " JOIN commands c ON c.command_id=r.command_id WHERE c.item_id=?"
            a.append(item_id)
        return [dict(receipt_id=r[0], command_id=r[1], outcome=r[2], at=r[3], reason=r[4]) for r in self.con.execute(q + " ORDER BY r.rowid", a)]

    @contextlib.contextmanager
    def read_snapshot(self):
        """同一個讀取快照(WAL 的讀交易):裡面分次讀的工作檔、事件、命令、回執都是同一個時間點的,
        不會被並行的寫入拼出不同時間的紀錄。"""
        if self.con.in_transaction:             # 已經在交易裡(例如寫入交易內讀),本來就是一致的
            yield
            return
        self.con.execute("BEGIN")
        try:
            yield
        finally:
            self.con.execute("COMMIT")

    def task_record(self, item_id):
        from ops_core.core.record import build_record
        with self.read_snapshot():
            item = self.get_item(item_id)
            if item is None:
                return None
            return build_record(item, self.events(item_id=item_id), self.commands(item_id=item_id), self.receipts(item_id), self.configs())

    # ---------- 寫:命令送出狀態(由 dispatcher 呼叫)----------
    def claim_pending(self, limit=1, exclude_kinds=()):
        """把待送命令標成「送出中」並回傳(送出前先持久化,當機才查得到)。

        撈之前逐筆核對「現在的工作」(審查 ②:事件先到、sender 後跑):
          - 工作被暫停 → 跳過(凍結,恢復後再送);
          - 帳本已不是 issued(核心已要求撤銷)、需求版本已過期、承辦已換 → 作廢,並讓核心帳本也記作廢;
        exclude_kinds:這幾種先不撈(例:設定壞了停新派工)。"""
        out = []
        with self.txn():
            ex = ",".join("?" for _ in exclude_kinds)
            q = ("SELECT command_id, item_id, kind, body FROM commands WHERE state='pending'"
                 + (f" AND kind NOT IN ({ex})" if ex else "") + " ORDER BY seq")
            for cid, item_id, kind, body in self.con.execute(q, tuple(exclude_kinds)).fetchall():
                if len(out) >= limit:
                    break
                item = self.get_item(item_id)
                verdict = self._claim_verdict(item, json.loads(body))
                if verdict == "skip":
                    continue
                if verdict == "void":
                    self.con.execute("UPDATE commands SET state='voided' WHERE command_id=? AND state='pending'", (cid,))
                    if item and item["commands"].get(cid, {}).get("status") in ("pending", "cancel_requested"):
                        self._internal({
                            "schema": "ops-core.event/1", "event_id": f"void:{cid}", "dedupe_key": f"void:{cid}",
                            "type": "command_voided", "item_id": item_id, "source": {"kind": "runtime", "id": "store"},
                            "causation_id": None, "expected_version": None, "at": item["updated_at"],
                            "payload": {"command_id": cid}})
                    continue
                self.con.execute("UPDATE commands SET state='sending', attempts=attempts+1 WHERE command_id=?", (cid,))
                self.con.execute("INSERT OR IGNORE INTO command_sent VALUES (?,?)", (cid, time.time()))   # 第 15 段二:第一次送出時間
                cur = self.command(cid)
                self._internal(self._rt_event(f"snd:{cid}:{cur['attempts']}", cur, "command_sending", item["updated_at"], {"command_id": cid}))
                out.append(cur)             # 核心帳本同一交易記下「送出中」:交接 / 暫停 / 取消都看得到它已經交給 sender 了
            self._fault("after_claim")
        return out

    @staticmethod
    def _claim_verdict(item, cmd):
        """send / skip / void"""
        if item is None:
            return "skip"
        led = item["commands"].get(cmd["command_id"])
        if led is None or led["status"] != "pending":
            return "void"
        if item["state"] in ("done", "cancelled"):          # 終局:不再有任何命令該被送出(防禦縱深)
            return "void"
        if cmd["kind"] in ("dispatch", "deliver_answer", "resume_owner"):
            rv = cmd["payload"].get("req_version")
            o = item["owner"]
            if rv is not None and rv < item["requirement_version"]:
                return "void"
            if not o or o["session"] != cmd["target"] or o["closed"]:
                return "void"
        if item["state"] == "paused":
            return "skip"
        return "send"

    def finish_command(self, command_id, attempt, outcome, reason, at):
        """記下回執並把它當事件送進核心(同一交易)。attempt 對不上 = 過期的回報,忽略。"""
        with self.txn():
            c = self.command(command_id)
            if c is None or c["state"] != "sending" or c["attempts"] != attempt:
                return None
            rid = self._rid(command_id, "send", attempt)
            rec = {"schema": "ops-core.receipt/1", "receipt_id": rid, "command_id": command_id, "outcome": outcome,
                   "at": at, "reason": reason}
            bad = check_receipt(rec)
            if bad:
                raise StoreError("回執不合 Schema: " + "; ".join(bad))
            self.con.execute("INSERT INTO receipts VALUES (?,?,?,?,?)", (rid, command_id, outcome, at, reason))
            self.con.execute("UPDATE commands SET state=?, receipt_id=? WHERE command_id=?",
                             ("delivered" if outcome == "accepted" else ("rejected" if outcome == "rejected" else "failed"), rid, command_id))
            self._fault("after_receipt_row")
            return self._internal(self._rt_event(rid, c, "receipt", at, {
                "command_id": command_id, "outcome": outcome, **({"detail": reason} if reason else {})}))

    # ---------- queued = 收方已排進佇列、這一輪還沒開始(非終局) ----------
    def mark_queued(self, command_id, attempt, at):
        """sender 回「收方已排進佇列」(引擎 HTTP 200):命令 sending → queued。**不是送達**:不寫回執、核心帳本留在 sending(在途)。
        之後只有收方帳 started 才 delivered(resolve_queued);重開後 lost → 同 id 重送一次。attempt 對不上 = 過期回報,忽略。"""
        with self.txn():
            c = self.command(command_id)
            if c is None or c["state"] != "sending" or c["attempts"] != attempt:
                return None
            self.con.execute("UPDATE commands SET state='queued' WHERE command_id=?", (command_id,))
            return self.command(command_id)

    def resolve_queued(self, command_id, outcome, at, reason=None):
        """查證 queued 的命令:delivered(收方帳 started)→ 寫回執、核心收 receipt(accepted);
        not_delivered / failed → 先轉 unknown(核心帳本記送達不明),再走 resolve_unknown(not_delivered 由核心同 id 重排)。"""
        if outcome not in ("delivered", "not_delivered", "failed"):
            return None
        if outcome == "delivered":
            with self.txn():
                c = self.command(command_id)
                if c is None or c["state"] != "queued":
                    return None
                rid = self._rid(command_id, "started", c["attempts"])
                rec = {"schema": "ops-core.receipt/1", "receipt_id": rid, "command_id": command_id, "outcome": "accepted",
                       "at": at, "reason": "started"}
                bad = check_receipt(rec)
                if bad:
                    raise StoreError("回執不合 Schema: " + "; ".join(bad))
                self.con.execute("INSERT OR IGNORE INTO receipts VALUES (?,?,?,?,?)", (rid, command_id, "accepted", at, "started"))
                self.con.execute("UPDATE commands SET state='delivered', receipt_id=? WHERE command_id=?", (rid, command_id))
                return self._internal(self._rt_event(rid, c, "receipt", at, {"command_id": command_id, "outcome": "accepted",
                                                                              "detail": "started"}))
        with self.txn():
            c = self.command(command_id)
            if c is None or c["state"] != "queued":
                return None
            self.con.execute("UPDATE commands SET state='unknown' WHERE command_id=?", (command_id,))
            self._internal(self._rt_event(f"unk:{command_id}:{c['attempts']}", c, "delivery_unknown", at, {"command_id": command_id}))
        return self.resolve_unknown(command_id, outcome, at, reason=reason)

    def first_claimed_at(self, command_id):
        """這個命令第一次交給 sender 的時間(epoch 秒);舊資料(第 15 段前就送過)沒有 → None。"""
        r = self.con.execute("SELECT first_claimed_at FROM command_sent WHERE command_id=?", (command_id,)).fetchone()
        return r[0] if r else None

    @staticmethod
    def _rid(command_id, stage, n):
        """回執 id 統一用 ops_core.core.g3_ids.receipt_id(命令 + 收方階段 + 序號;同一份回執重來 = 同 id,receipts 主鍵擋重複)。
        命令 id 不合 g3 格式(舊離線測試自造的 id)才退回舊格式;舊資料裡的 rcpt:<cmd>:<n> / res:<cmd>:<n> 照讀不改。"""
        try:
            return receipt_id(command_id, stage, n)
        except IdError:
            return ("res" if stage == "lookup" else "rcpt") + f":{command_id}:{n}"

    def mark_unknown(self, command_id, attempt, at):
        """送出後無法確認:標送達不明,並告訴核心。不重送。"""
        with self.txn():
            c = self.command(command_id)
            if c is None or c["state"] != "sending" or c["attempts"] != attempt:
                return None
            self.con.execute("UPDATE commands SET state='unknown' WHERE command_id=?", (command_id,))
            return self._internal(self._rt_event(f"unk:{command_id}:{attempt}", c, "delivery_unknown", at, {"command_id": command_id}))

    def recover_sending(self, at):
        """重開後:所有停在「送出中」的命令不可能知道有沒有送出去 → 一律送達不明(不盲重送)。"""
        res = []
        for c in [x for x in self.commands(state="sending")]:
            r = self.mark_unknown(c["command_id"], c["attempts"], at)
            if r:
                res.append((c["command_id"], r))
        return res

    def resolve_unknown(self, command_id, outcome, at, reason=None):
        """查證後的結果:delivered / not_delivered(可用同一命令 id 重送) / failed。"""
        with self.txn():
            c = self.command(command_id)
            if c is None or c["state"] != "unknown":
                return None
            n = c["attempts"]
            rid = self._rid(command_id, "lookup", n)
            if outcome == "delivered":
                self.con.execute("INSERT OR IGNORE INTO receipts VALUES (?,?,?,?,?)", (rid, command_id, "accepted", at, None))
                self.con.execute("UPDATE commands SET state='delivered', receipt_id=? WHERE command_id=?", (rid, command_id))
            elif outcome == "failed":
                self.con.execute("INSERT OR IGNORE INTO receipts VALUES (?,?,?,?,?)", (rid, command_id, "failed", at, reason or "lookup_failed"))
                self.con.execute("UPDATE commands SET state='failed', receipt_id=? WHERE command_id=?", (rid, command_id))
            # not_delivered:由核心的 requeue 把命令放回 pending(狀態轉移與重排隊同一交易)
            return self._internal(self._rt_event(rid, c, "delivery_resolved", at, {"command_id": command_id, "outcome": outcome}))

    @staticmethod
    def _rt_event(eid, cmd, etype, at, payload):
        return {"schema": "ops-core.event/1", "event_id": eid, "dedupe_key": eid, "type": etype, "item_id": cmd["item_id"],
                "source": {"kind": "runtime", "id": "dispatcher"}, "causation_id": None, "expected_version": None,
                "at": at, "payload": payload}
