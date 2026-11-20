// Edge Ticket State Machine (Cloudflare Worker + D1 SQLite).
// Binds WebAuthn Face ID approval to an immutable SHA-256 content snapshot
// and guarantees atomic single-claim execution by the local deploy runner.

export const ALLOWED_TICKET_TARGETS = [
  "web-app",
  "api-worker",
  "ops-console",
  "mcp-server",
  "selftest",
] as const;

export const TICKET_TTL_SEC = 24 * 3600;
const TICKET_ID_RE = /^[A-Za-z0-9_-]{22}$/;
const SHA256_HEX_RE = /^[0-9a-f]{64}$/;
const GIT_SHA_RE = /^[0-9a-f]{7,40}$/;

export type TicketStatus =
  | "pending"
  | "approved"
  | "deploying"
  | "deployed"
  | "failed"
  | "rolled_back"
  | "cancelled"
  | "expired";

export interface DeployTicketRecord {
  id: string;
  kind: "deploy" | "rollback" | "run";
  target: string;
  commitSha: string;
  artifactHash: string;
  title: string;
  status: TicketStatus;
  createdAt: number;
  expiresAt: number;
  approvedAt: number | null;
  approvedBy: string;
  approvalContentHash: string;
}

export async function computeApprovalSnapshotHash(fields: {
  target: string;
  commitSha: string;
  artifactHash: string;
  htmlBrief: string;
}): Promise<string> {
  const joined = [fields.target, fields.commitSha, fields.artifactHash, fields.htmlBrief].join("\0");
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(joined));
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

export function validateNewTicketInput(body: Record<string, unknown>): string | null {
  const id = typeof body.id === "string" ? body.id : "";
  const target = typeof body.target === "string" ? body.target : "";
  const commit = typeof body.commit === "string" ? body.commit : "";
  const hash = typeof body.hash === "string" ? body.hash : "";
  const title = typeof body.title === "string" ? body.title.trim() : "";

  if (!TICKET_ID_RE.test(id)) return "invalid_ticket_id";
  if (!(ALLOWED_TICKET_TARGETS as readonly string[]).includes(target)) return "unregistered_target";
  if (!GIT_SHA_RE.test(commit)) return "invalid_commit_sha";
  if (!SHA256_HEX_RE.test(hash)) return "invalid_artifact_sha256";
  if (!title || title.length > 60) return "invalid_title";
  return null;
}

/**
 * Atomic single-claim SQL transition executed when the desktop runner polls `/tickets/claim`:
 *
 *   UPDATE tickets
 *      SET status = 'deploying'
 *    WHERE id = ?1 AND status = 'approved' AND expires_at > ?2;
 *
 * If `changes === 0`, the ticket was already claimed, cancelled, or expired — preventing replay.
 */
export const CLAIM_APPROVED_TICKET_SQL = `
UPDATE tickets
   SET status = 'deploying'
 WHERE id = ?1
   AND status = 'approved'
   AND expires_at > ?2
`;
