# Mobile Biometric Approval Worker (`mobile_worker/`)

When the owner is away from the workstation, decision cards and deployment tickets sync every 20 seconds (`<= 28 KB` scrubbed summary) to an edge Cloudflare Worker backed by D1 SQLite:

- **`webauthn.ts`** — Zero-dependency W3C WebAuthn Level 2/3 verifier built purely on WebCrypto (`ECDSA P-256 + SHA-256`). Enforces single-use challenges, strict origin & `rpIdHash` binding, and hardware **User Present (`UP`) + User Verified (`UV` / iPhone Face ID)** flags.
- **`tickets.ts`** — Locks biometric approvals to `computeApprovalSnapshotHash(target, commitSha, artifactHash, htmlBrief)` and enforces atomic one-time runner claiming (`approved -> deploying`).
- **`schema.sql`** — Compact `WITHOUT ROWID` D1 schema (~2,200 writes/day, well inside Cloudflare's free tier) with append-only `ticket_audit` trail and 5-strike PBKDF2 PIN lockout.
