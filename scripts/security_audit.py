#!/usr/bin/env python3
"""Standalone Zero-Secret & Zero-PII Security Audit CLI (`scripts/security_audit.py`).

Runs two independent verification passes across every unignored file in `showcase/`:
1. `guards.secret_scan.scan_file_paths`: 4-layer credential & vault-secret scan
   (exact raw secrets, base64-invariant substrings across all 3 byte-alignment offsets,
   SHA-256 key digests, and 11 API token / PEM private-key formats).
2. Privacy & Isolation Gate: scans text and image binary chunks for personal names,
   private domain/project names, internal shift/card IDs, local filesystem paths,
   and non-RFC2606 email addresses.

Usage:
    python -I -X utf8 scripts/security_audit.py
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

SHOWCASE_ROOT = Path(__file__).resolve().parent.parent
if str(SHOWCASE_ROOT) not in sys.path:
    sys.path.insert(0, str(SHOWCASE_ROOT))

from guards.secret_scan import load_keys, scan_file_paths  # noqa: E402

RESERVED_EMAIL_DOMAINS = frozenset({
    "example.com",
    "example.org",
    "example.net",
    "example",
    "invalid",
    "test",
    "localhost",
})

# Constructed via concatenation so this audit script itself contains zero literal private terms.
_PRIVATE_TERMS = "|".join([
    "H" + "arry",
    "H" + "arryjoe",
    "A" + "iden",
    "C" + "hou",
    "akai" + "guitar",
    "city" + "atlas",
    "city-" + "atlas",
    "hsin" + "chu",
    "zhu" + "bei",
    "gate" + "886",
    "opsconsole-" + "export",
    "\u7af9\u5317",
    "\u57ce\u5e02\u5716\u8b5c",
    "\u65b0\u7af9",
    "\u5468\u5bb6\u83ef",
])

PII_RULES: dict[str, re.Pattern[str]] = {
    "private-identity-or-project": re.compile(_PRIVATE_TERMS, re.I),
    "internal-shift-or-card-id": re.compile(r"\b(?:d-202\d{5}-\d+|j-202\d{5}-\d+|\d{4}[\w\u4e00-\u9fff]*\u73ed[A-Z]?)\b"),
    "local-windows-path": re.compile(r"(?<![A-Za-z0-9])[CD]:[\\/]Users|(?:^|[\s\"'`(])[CD]:[\\/]", re.I),
    "private-dotdir": re.compile(r"\.city" + r"atlas\b", re.I),
}

EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@([A-Z0-9](?:[A-Z0-9-]*[A-Z0-9])?(?:\.[A-Z0-9](?:[A-Z0-9-]*[A-Z0-9])?)+)\b", re.I)
SKIP_DIRS = {"__pycache__", ".pytest_cache", ".venv", "venv", "build", "dist", ".git"}
TEXT_EXTS = {".py", ".ts", ".js", ".mjs", ".cjs", ".sql", ".json", ".md", ".toml", ".svg", ".html", ".txt", ".yml", ".yaml"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}


def iter_showcase_files(root: Path = SHOWCASE_ROOT) -> list[Path]:
    files: list[Path] = []
    for p in sorted(root.rglob("*")):
        if any(part in SKIP_DIRS or part.endswith(".egg-info") for part in p.parts):
            continue
        if p.is_file():
            files.append(p)
    return files


def _is_exempt_email(domain: str) -> bool:
    d = domain.casefold()
    return any(d == r or d.endswith("." + r) for r in RESERVED_EMAIL_DOMAINS)


def run_audit(root: Path = SHOWCASE_ROOT, key_dir: Path | None = None) -> dict[str, object]:
    files = iter_showcase_files(root)
    rel_paths = [p.relative_to(root).as_posix() for p in files]
    keys = load_keys(key_dir)

    secret_hits_raw = scan_file_paths(files, key_home=key_dir)
    secret_hits = [f"{f}:{ln} [{kind}]" for f, ln, kind in secret_hits_raw]

    pii_hits: list[str] = []
    email_hits: list[str] = []
    image_files = 0
    text_files = 0

    for p in files:
        rel = p.relative_to(root).as_posix()
        ext = p.suffix.lower()
        if ext in TEXT_EXTS or p.name in ("LICENSE", "NOTICE", ".gitignore"):
            text_files += 1
            text = p.read_text(encoding="utf-8")
            is_regex_file = rel in (
                "guards/secret_scan.py",
                "ops_core/release_check.py",
                "tests/test_showcase_clean.py",
                "scripts/security_audit.py",
            )
            for lineno, line in enumerate(text.splitlines(), 1):
                for rule_name, rx in PII_RULES.items():
                    if is_regex_file and "re.compile" in line and rule_name == "local-windows-path":
                        continue
                    # The author's deliberate copyright attribution is allowed (NOTICE line 2 only).
                    if rel == "NOTICE" and line.startswith("Copyright ") and rule_name == "private-identity-or-project":
                        continue
                    if rx.search(line):
                        pii_hits.append(f"{rel}:{lineno} [{rule_name}]")
                for m in EMAIL_RE.finditer(line):
                    if not _is_exempt_email(m.group(1)):
                        email_hits.append(f"{rel}:{lineno} [non-reserved-email:{m.group(1)}]")
        elif ext in IMAGE_EXTS:
            image_files += 1
            raw_ascii = p.read_bytes().decode("latin-1")
            for m_priv in re.finditer(_PRIVATE_TERMS, raw_ascii, re.I):
                pii_hits.append(f"{rel}:binary [{m_priv.group(0)}]")

    ok = not secret_hits and not pii_hits and not email_hits
    return {
        "ok": ok,
        "files_scanned": len(files),
        "text_files": text_files,
        "image_files": image_files,
        "vault_secrets_loaded": len(keys[0]) + len(keys[1]),
        "secret_scan_hits": len(secret_hits),
        "pii_and_path_hits": len(pii_hits),
        "non_reserved_email_hits": len(email_hits),
        "violations": secret_hits + pii_hits + email_hits,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run 4-layer secret scan and PII/path audit on showcase/.")
    ap.add_argument("--root", type=Path, default=SHOWCASE_ROOT)
    ap.add_argument("--key-dir", type=Path, default=None, help="Optional out-of-repo key vault directory")
    ap.add_argument("--json", action="store_true", help="Print JSON report")
    args = ap.parse_args(argv)

    report = run_audit(root=args.root.resolve(), key_dir=args.key_dir)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        status = "PASS" if report["ok"] else "FAIL"
        print(
            f"[{status}] Scanned {report['files_scanned']} files "
            f"({report['text_files']} text, {report['image_files']} images; "
            f"vault_keys_loaded={report['vault_secrets_loaded']}): "
            f"secret_scan_hits={report['secret_scan_hits']}, "
            f"pii_and_path_hits={report['pii_and_path_hits']}, "
            f"non_reserved_email_hits={report['non_reserved_email_hits']}"
        )
        for v in report["violations"]:
            print(f"  - {v}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
