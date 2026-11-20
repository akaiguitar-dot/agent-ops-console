"""Pre-Commit Secret & Credential Scanner (`secret_scan`).

Inspects staged Git diffs (`git diff --cached`) or explicit file lists before any
AI shift or human commit lands, checking four independent layers without ever
echoing secret values to stdout/stderr:

1. Exact secret match against out-of-repo key files (`~/.opsconsole/secrets/*.txt` and JSON secret fields).
2. Base64-aligned substring match across all 3 byte-alignment offsets (catches raw keys hidden inside data URIs or base64 blobs).
3. SHA-256 token match against `.sha256` key digests.
4. Structural credential formats (Anthropic, OpenAI, AWS, GitHub PAT, Google API/OAuth, Slack, Meta, Stripe, JWT, PEM private keys) and sensitive filenames (`.env`, `*.pem`, `id_rsa`).
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import sys
from pathlib import Path

MIN_SECRET_LEN = 12
ALLOW_MARKER = "secret-scan: allow"
SECRET_FIELD_RE = re.compile(r"(token|secret|key|pass(word)?|private|auth|credential)", re.I)
TOKEN_SPLIT_RE = re.compile(r"[A-Za-z0-9_\-.~+/=:]{12,}")
PUBLIC_NAME_RE = re.compile(r"public", re.I)
URL_FIELD_RE = re.compile(r"(^|[_\-.])(uri|url)$", re.I)
PLAIN_URL_RE = re.compile(r"https?://[A-Za-z0-9.\-]+(:\d+)?(/[A-Za-z0-9._\-]{1,19})*/?")
DATA_URI_RE = re.compile(r"data:[\w.+\-]+/[\w.+\-]+(;[\w.+\-]+=[\w.+\-]+)*;base64,[A-Za-z0-9+/=_\-]+", re.I)

PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("anthropic", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}")),
    ("openai", re.compile(r"\bsk-(proj-|svcacct-)?[A-Za-z0-9_\-]{32,}")),
    ("aws", re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github", re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})")),
    ("google", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("google-oauth", re.compile(r"\bGOCSPX-[A-Za-z0-9_\-]{20,}")),
    ("slack", re.compile(r"\bxox[abposr]-[A-Za-z0-9\-]{10,}")),
    ("facebook", re.compile(r"\bEAA[A-Za-z0-9]{60,}")),
    ("stripe", re.compile(r"\b(sk|rk)_live_[A-Za-z0-9]{20,}")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}")),
    ("private-key", re.compile(r"-----BEGIN ([A-Z]+ )*PRIVATE KEY-----")),
]

BAD_FILENAMES_RE = re.compile(r"(^|/)(\.env(\.[\w.-]+)?|id_rsa|id_ed25519|[^/]+\.pem|[^/]+\.p12|[^/]+\.pfx)$", re.I)
EXEMPT_FILENAMES_RE = re.compile(r"\.env\.(example|sample|template)$", re.I)


def _is_public_field(name: str, value: str) -> bool:
    if PUBLIC_NAME_RE.search(name or ""):
        return True
    return bool(URL_FIELD_RE.search(name or "")) and bool(PLAIN_URL_RE.fullmatch(value.strip()))


def _extract_json_secrets(value: object, field_name: str = "") -> list[str]:
    out: list[str] = []
    if isinstance(value, dict):
        for k, v in value.items():
            out.extend(_extract_json_secrets(v, str(k)))
    elif isinstance(value, list):
        for item in value:
            out.extend(_extract_json_secrets(item, field_name))
    elif (
        isinstance(value, str)
        and SECRET_FIELD_RE.search(field_name)
        and len(value.strip()) >= MIN_SECRET_LEN
        and not _is_public_field(field_name, value)
    ):
        out.append(value.strip())
    return out


def load_keys(key_home: Path | None = None) -> tuple[set[str], set[str]]:
    """Load `(plaintext_secrets, sha256_digests)` from `OPS_KEY_HOME` without printing values."""
    home = Path(key_home or os.environ.get("OPS_KEY_HOME") or (Path.home() / ".opsconsole" / "secrets")).expanduser()
    plain: set[str] = set()
    hashes: set[str] = set()
    if not home.is_dir():
        return plain, hashes

    for f in [*home.glob("*.txt"), *(home / "bridge").glob("*token*.txt")]:
        if PUBLIC_NAME_RE.search(f.stem):
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for candidate in [text.strip(), *text.splitlines()]:
            s = candidate.strip()
            if len(s) >= MIN_SECRET_LEN:
                plain.add(s)

    for f in home.glob("*.json"):
        try:
            plain.update(_extract_json_secrets(json.loads(f.read_text(encoding="utf-8"))))
        except (OSError, ValueError):
            continue

    for f in home.glob("*.sha256"):
        try:
            for digest in re.findall(r"\b[0-9a-fA-F]{64}\b", f.read_text(encoding="utf-8", errors="replace")):
                hashes.add(digest.lower())
        except OSError:
            continue

    return plain, hashes


def plain_b64_fragments(plain: set[str]) -> set[str]:
    """Compute invariant base64 substrings across all 3 byte-alignment offsets (standard + URL-safe)."""
    out: set[str] = set()
    for secret in plain:
        raw = secret.encode("utf-8")
        for offset in range(3):
            encoded = base64.b64encode(b"\0" * offset + raw).decode("ascii")
            start = -(-(offset * 8) // 6)
            end = ((offset + len(raw)) * 8) // 6
            frag = encoded[start:end]
            if len(frag) >= MIN_SECRET_LEN:
                out.add(frag)
                out.add(frag.replace("+", "-").replace("/", "_"))
    return out


def scan_line(line: str, plain: set[str], hashes: set[str], b64_frags: set[str] | None = None) -> list[str]:
    """Return list of matched secret categories on `line` (never returns the secret text itself)."""
    kinds: list[str] = []
    if any(s in line for s in plain) or (b64_frags and any(f in line for f in b64_frags)):
        kinds.append("vault-key")
    if hashes:
        for tok in TOKEN_SPLIT_RE.findall(line):
            for cand in {tok, tok.strip("\"'=:,;"), *re.split(r"[=:]", tok)}:
                if hashlib.sha256(cand.encode("utf-8")).hexdigest() in hashes:
                    kinds.append("vault-key-hash")
                    break
            if "vault-key-hash" in kinds:
                break
    if ALLOW_MARKER not in line:
        stripped = DATA_URI_RE.sub("data:...", line)
        kinds.extend(name for name, rx in PATTERNS if rx.search(stripped))
    return kinds


def scan_file_paths(paths: list[Path], key_home: Path | None = None) -> list[tuple[str, int, list[str]]]:
    """Scan explicit files and return `[(path_str, line_no, [categories])]`."""
    plain, hashes = load_keys(key_home)
    b64 = plain_b64_fragments(plain)
    findings: list[tuple[str, int, list[str]]] = []
    for p in paths:
        norm_name = p.as_posix()
        if BAD_FILENAMES_RE.search(norm_name) and not EXEMPT_FILENAMES_RE.search(norm_name):
            findings.append((norm_name, 0, ["forbidden-filename"]))
        if not p.is_file():
            continue
        try:
            content = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for idx, line in enumerate(content.splitlines(), 1):
            hits = scan_line(line[:20000], plain, hashes, b64)
            if hits:
                findings.append((norm_name, idx, hits))
    return findings


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Scan files for secrets and credential patterns.")
    ap.add_argument("--files", nargs="+", required=True, help="Files to scan")
    ap.add_argument("--key-home", default="", help="Optional path to out-of-repo key directory")
    args = ap.parse_args(argv)
    key_home = Path(args.key_home) if args.key_home else None
    findings = scan_file_paths([Path(x) for x in args.files], key_home=key_home)
    for rel, ln, kinds in findings:
        print(f"{rel}:{ln}  {','.join(kinds)}", file=sys.stderr)
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
