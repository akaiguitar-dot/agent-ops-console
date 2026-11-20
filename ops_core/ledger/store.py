"""Transactional SQLite implementation of the ledger storage protocol.

The hash chain detects editing, reordering and broken links in the available
event history. Without an externally retained head it cannot detect truncation
of the entire suffix, and it does not replace filesystem access controls.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Callable, Protocol, TypeVar, runtime_checkable

from .schema import ensure_schema

T = TypeVar("T")


@runtime_checkable
class LedgerStore(Protocol):
    """A SQL callback and its event must commit or roll back together.

    write creates/migrates tables inside that transaction before invoking fn.
    The returned read connection belongs to the caller; it must be read-only.
    """

    def write(self, op: str, actor: str, target: str, payload: dict,
              fn: Callable[[sqlite3.Connection], T]) -> T: ...

    def read(self) -> sqlite3.Connection | None: ...

    def meta_get(self, key: str) -> str | None: ...


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _hash(seq, at, actor, op, target, payload, prev_hash):
    return hashlib.sha256(_json([seq, at, actor, op, target, payload, prev_hash]).encode("utf-8")).hexdigest()


def verify_chain(connection: sqlite3.Connection) -> tuple[bool, str]:
    previous, expected = "", 1
    try:
        rows = connection.execute("SELECT seq, at, actor, op, target, payload, prev_hash, hash FROM ledger_events ORDER BY seq")
        for seq, at, actor, op, target, payload, prev_hash, digest in rows:
            if seq != expected or prev_hash != previous:
                return False, f"broken event link at {seq}"
            if _hash(seq, at, actor, op, target, json.loads(payload), prev_hash) != digest:
                return False, f"event hash mismatch at {seq}"
            previous, expected = digest, expected + 1
    except (sqlite3.Error, ValueError, TypeError) as error:
        return False, type(error).__name__
    return True, "ok"


class SQLiteLedgerStore:
    """No implicit path, application database or environment variables."""

    def __init__(self, path, *, timeout: float = 30):
        if str(path) == ":memory:":
            raise ValueError("SQLiteLedgerStore requires a file for separate read-only connections")
        self.path = Path(path)
        self.timeout = timeout

    def read(self):
        if not self.path.exists():
            return None
        connection = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=min(self.timeout, 5))
        connection.execute("PRAGMA query_only=ON")
        return connection

    def meta_get(self, key):
        connection = self.read()
        if connection is None:
            return None
        try:
            if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone():
                return None
            row = connection.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return row[0] if row else None
        finally:
            connection.close()

    def _append_event(self, connection, op, actor, target, payload):
        previous = connection.execute("SELECT seq, hash FROM ledger_events ORDER BY seq DESC LIMIT 1").fetchone()
        seq, prev_hash = (previous[0] + 1, previous[1]) if previous else (1, "")
        at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds")
        digest = _hash(seq, at, actor, op, target, payload, prev_hash)
        connection.execute("INSERT INTO ledger_events VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                           (seq, at, actor, op, target, _json(payload), prev_hash, digest))

    def write(self, op, actor, target, payload, fn):
        if not isinstance(payload, dict):
            raise TypeError("event payload must be a dict")
        _json(payload)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=self.timeout, isolation_level=None)
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("BEGIN IMMEDIATE")
            ensure_schema(connection)
            connection.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
            connection.execute("CREATE TABLE IF NOT EXISTS ledger_events (seq INTEGER PRIMARY KEY, at TEXT NOT NULL, "
                               "actor TEXT NOT NULL, op TEXT NOT NULL, target TEXT NOT NULL, payload TEXT NOT NULL, "
                               "prev_hash TEXT NOT NULL, hash TEXT NOT NULL)")
            for action in ("UPDATE", "DELETE"):
                connection.execute(f"CREATE TRIGGER IF NOT EXISTS ledger_events_no_{action.lower()} BEFORE {action} "
                                   "ON ledger_events BEGIN SELECT RAISE(ABORT, 'ledger events are append-only'); END")
            def authorize(action, arg1, arg2, database, source):
                if action in (sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_SAVEPOINT):
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            connection.set_authorizer(authorize)
            try:
                result = fn(connection)
            finally:
                connection.set_authorizer(None)
            self._append_event(connection, op, actor, target, payload)
            connection.commit()
            return result
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def verify_chain(self):
        connection = self.read()
        if connection is None:
            return False, "unavailable"
        try:
            return verify_chain(connection)
        finally:
            connection.close()
