-- Cloudflare D1 (SQLite) schema for Mobile Approval & State Companion.
-- Designed to stay well inside free-tier budgets (~2,200 row writes/day vs 100,000/day limit)
-- by using WITHOUT ROWID primary-key tables and compact JSON state snapshots.

CREATE TABLE IF NOT EXISTS kv (
  k TEXT PRIMARY KEY,          -- 'fast' (20s summary) | 'slow' (10m summary) | 'chal:<id>' (2m WebAuthn challenge)
  v TEXT NOT NULL,
  recv_at INTEGER NOT NULL     -- Server receive epoch seconds (offline detection trusts server clock only)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS passkeys (
  cred_id TEXT PRIMARY KEY,
  email TEXT NOT NULL,
  pubkey TEXT NOT NULL,        -- P-256 SPKI public key (base64url; no private material stored)
  counter INTEGER NOT NULL DEFAULT 0,
  created_at INTEGER NOT NULL
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS answers (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  decision_id TEXT NOT NULL,
  choice TEXT NOT NULL,
  text TEXT NOT NULL,
  email TEXT NOT NULL,
  at INTEGER NOT NULL,
  applied INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS answer_approval_content (
  answer_seq INTEGER PRIMARY KEY,
  content_hash TEXT NOT NULL,  -- SHA-256 of the exact card & attachment bytes viewed by the owner
  answer_hash TEXT NOT NULL,
  approved_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS tickets (
  id TEXT PRIMARY KEY,         -- 22-char base64url (128-bit random, unguessable)
  kind TEXT NOT NULL,          -- 'deploy' | 'rollback' | 'run'
  target TEXT NOT NULL,        -- Must match registered deploy-targets allowlist
  commit_sha TEXT NOT NULL,
  hash TEXT NOT NULL,          -- SHA-256 of build artifacts; re-verified on disk before execution
  title TEXT NOT NULL,
  status TEXT NOT NULL,        -- pending | approved | deploying | deployed | failed | rolled_back | cancelled | expired
  created_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL, -- created_at + 86400 (24h)
  approved_at INTEGER,
  approved_by TEXT,            -- 'passkey:<cred_prefix>' or 'passphrase'
  prev_version TEXT NOT NULL DEFAULT '',
  result TEXT,
  links TEXT NOT NULL DEFAULT '[]',
  parent TEXT NOT NULL DEFAULT '',
  commands TEXT NOT NULL DEFAULT '[]'
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS ticket_approval_content (
  ticket_id TEXT PRIMARY KEY,
  content_hash TEXT NOT NULL,  -- Immutable SHA-256 snapshot locked at biometric approval time
  approved_at INTEGER NOT NULL
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS ticket_audit (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  ticket_id TEXT NOT NULL,
  at INTEGER NOT NULL,
  event TEXT NOT NULL,         -- created | approved | claimed | deployed | failed | cancelled | expired
  actor TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS passphrase (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  salt TEXT NOT NULL DEFAULT '',
  key TEXT NOT NULL DEFAULT '',        -- Client-derived PBKDF2 hex digest; raw PIN is never transmitted
  kdf TEXT NOT NULL DEFAULT '',
  set_at INTEGER,
  fails INTEGER NOT NULL DEFAULT 0,
  locked_until INTEGER NOT NULL DEFAULT 0  -- 5 failed attempts -> 15-minute lockout
);
