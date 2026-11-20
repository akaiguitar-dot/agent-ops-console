// Zero-dependency W3C WebAuthn Level 2/3 Passkey (Face ID / Touch ID / Windows Hello) verifier.
// Uses standard WebCrypto subtle APIs only (Cloudflare Workers / Deno / modern Node).
//
// Supported algorithm: ES256 (ECDSA P-256 + SHA-256, COSE alg -7).
// Enforced invariants on every assertion:
//   1. clientDataJSON.type === "webauthn.get"
//   2. Single-use random challenge matches server-issued challenge
//   3. Exact HTTPS origin match & crossOrigin !== true
//   4. rpIdHash === SHA-256(rpId)
//   5. Authenticator flags UP (User Present, 0x01) AND UV (User Verified / Face ID, 0x04) both set
//   6. Valid P-256 ECDSA signature over authenticatorData || SHA-256(clientDataJSON)
//   7. Monotonic signature counter check (when non-zero; synced passkeys report 0)

const enc = new TextEncoder();
const dec = new TextDecoder();

export type ClientData = {
  type?: unknown;
  challenge?: unknown;
  origin?: unknown;
  crossOrigin?: unknown;
};

export function b64uToBytes(s: string): Uint8Array<ArrayBuffer> {
  const pad = "=".repeat((4 - (s.length % 4)) % 4);
  const raw = atob(s.replace(/-/g, "+").replace(/_/g, "/") + pad);
  const out = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
  return out;
}

export function bytesToB64u(b: Uint8Array): string {
  let s = "";
  for (let i = 0; i < b.length; i++) s += String.fromCharCode(b[i]!);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
}

const sha256 = async (b: Uint8Array<ArrayBuffer>): Promise<Uint8Array<ArrayBuffer>> =>
  new Uint8Array(await crypto.subtle.digest("SHA-256", b));

const constantTimeEqual = (a: Uint8Array, b: Uint8Array): boolean => {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a[i]! ^ b[i]!;
  return diff === 0;
};

export type AuthData = {
  rpIdHash: Uint8Array;
  flags: number;
  counter: number;
  credId: Uint8Array | null;
};

export function parseAuthData(ad: Uint8Array): AuthData {
  if (ad.length < 37) throw new Error("authenticatorData too short");
  const flags = ad[32]!;
  const counter = ((ad[33]! << 24) | (ad[34]! << 16) | (ad[35]! << 8) | ad[36]!) >>> 0;
  let credId: Uint8Array | null = null;
  if (flags & 0x40) {
    if (ad.length < 55) throw new Error("attestedCredentialData truncated");
    const len = (ad[53]! << 8) | ad[54]!;
    if (len < 1 || len > 1023 || ad.length < 55 + len) throw new Error("invalid credentialId length");
    credId = ad.slice(55, 55 + len);
  }
  return { rpIdHash: ad.slice(0, 32), flags, counter, credId };
}

function verifyClientData(raw: Uint8Array, expectedType: string, challenge: string, origin: string): void {
  if (raw.length > 2048) throw new Error("clientDataJSON exceeds 2 KB");
  const c = JSON.parse(dec.decode(raw)) as ClientData;
  if (c.type !== expectedType) throw new Error("unexpected WebAuthn ceremony type");
  if (c.challenge !== challenge) throw new Error("challenge mismatch");
  if (c.origin !== origin) throw new Error("origin mismatch");
  if (c.crossOrigin === true) throw new Error("cross-origin assertion rejected");
}

async function verifyAuthenticatorFlags(ad: Uint8Array, rpId: string): Promise<AuthData> {
  const parsed = parseAuthData(ad);
  if (!constantTimeEqual(parsed.rpIdHash, await sha256(enc.encode(rpId)))) {
    throw new Error("rpIdHash mismatch");
  }
  if (!(parsed.flags & 0x01)) throw new Error("User Present (UP) flag missing");
  if (!(parsed.flags & 0x04)) throw new Error("User Verified (UV / biometric) flag missing");
  return parsed;
}

export async function importSpkiPublicKey(spki: Uint8Array<ArrayBuffer>): Promise<CryptoKey> {
  if (spki.length > 200) throw new Error("SPKI public key too large");
  return crypto.subtle.importKey("spki", spki, { name: "ECDSA", namedCurve: "P-256" }, false, ["verify"]);
}

/** Convert ASN.1 DER ECDSA signature (30 len 02 r 02 s) to fixed 64-byte IEEE P1363 r||s for WebCrypto. */
export function derToRaw(der: Uint8Array): Uint8Array<ArrayBuffer> {
  let p = 0;
  const need = (cond: boolean) => {
    if (!cond) throw new Error("invalid DER ECDSA signature");
  };
  need(der[p++] === 0x30);
  let seqLen = der[p++]!;
  if (seqLen & 0x80) {
    const n = seqLen & 0x7f;
    need(n >= 1 && n <= 2);
    seqLen = 0;
    for (let k = 0; k < n; k++) seqLen = (seqLen << 8) | der[p++]!;
  }
  need(p + seqLen === der.length);
  const out = new Uint8Array(64);
  for (const offset of [0, 32]) {
    need(der[p++] === 0x02);
    const intLen = der[p++]!;
    need(intLen >= 1 && p + intLen <= der.length);
    let val = der.subarray(p, p + intLen);
    p += intLen;
    while (val.length > 32 && val[0] === 0) val = val.subarray(1);
    need(val.length <= 32);
    out.set(val, offset + 32 - val.length);
  }
  return out;
}

export type RegistrationInput = {
  id: string;
  clientDataJSON: string;
  authData: string;
  publicKey: string;
};

export async function verifyRegistration(
  input: RegistrationInput,
  expect: { challenge: string; origin: string; rpId: string },
) {
  const cd = b64uToBytes(input.clientDataJSON);
  verifyClientData(cd, "webauthn.create", expect.challenge, expect.origin);
  const parsed = await verifyAuthenticatorFlags(b64uToBytes(input.authData), expect.rpId);
  if (!parsed.credId || bytesToB64u(parsed.credId) !== input.id) {
    throw new Error("credential ID mismatch");
  }
  await importSpkiPublicKey(b64uToBytes(input.publicKey));
  return { credId: input.id, publicKey: input.publicKey, counter: parsed.counter };
}

export type AssertionInput = {
  id: string;
  clientDataJSON: string;
  authenticatorData: string;
  signature: string;
};

export async function verifyAssertion(
  input: AssertionInput,
  stored: { publicKey: string; counter: number },
  expect: { challenge: string; origin: string; rpId: string },
): Promise<number> {
  const cd = b64uToBytes(input.clientDataJSON);
  verifyClientData(cd, "webauthn.get", expect.challenge, expect.origin);
  const adBytes = b64uToBytes(input.authenticatorData);
  const parsed = await verifyAuthenticatorFlags(adBytes, expect.rpId);

  const signedPayload = new Uint8Array(adBytes.length + 32);
  signedPayload.set(adBytes, 0);
  signedPayload.set(await sha256(cd), adBytes.length);

  const key = await importSpkiPublicKey(b64uToBytes(stored.publicKey));
  const sig = b64uToBytes(input.signature);
  if (sig.length > 140) throw new Error("signature too long");

  const valid = await crypto.subtle.verify({ name: "ECDSA", hash: "SHA-256" }, key, derToRaw(sig), signedPayload);
  if (!valid) throw new Error("ECDSA P-256 signature verification failed");

  if ((parsed.counter !== 0 || stored.counter !== 0) && parsed.counter <= stored.counter) {
    throw new Error("authenticator signature counter regression");
  }
  return parsed.counter;
}
