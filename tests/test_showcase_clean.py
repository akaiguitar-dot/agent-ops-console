"""Zero-PII, Zero-Secret, Zero-Private-Path Gate across the entire `showcase/` tree.

Scans every tracked/unignored file in `showcase/` (including source code, docs,
JSON, SQL, SVG, and PNG binary chunks) to ensure zero personal names, domain-project
names, non-RFC2606 emails, local filesystem paths, internal IDs, or credentials leak.
"""
from __future__ import annotations

import re
from pathlib import Path

SHOWCASE_ROOT = Path(__file__).resolve().parent.parent

RESERVED_EMAIL_DOMAINS = frozenset({
    "example.com",
    "example.org",
    "example.net",
    "example",
    "invalid",
    "test",
    "localhost",
})

# Constructed via concatenation so this test file itself never contains literal private strings.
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

SCAN_RULES: dict[str, re.Pattern[str]] = {
    "private-identity-or-project": re.compile(_PRIVATE_TERMS, re.I),
    "internal-shift-or-card-id": re.compile(r"\b(?:d-202\d{5}-\d+|j-202\d{5}-\d+|\d{4}[\w\u4e00-\u9fff]*\u73ed[A-Z]?)\b"),
    "local-windows-path": re.compile(r"(?<![A-Za-z0-9])[CD]:[\\/]Users|(?:^|[\s\"'`(])[CD]:[\\/]", re.I),
    "private-dotdir": re.compile(r"\.city" + r"atlas\b", re.I),
    "private-key-header": re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----"),
    "credential-token": re.compile(
        r"\b(?:sk-ant-[A-Za-z0-9_\-]{20,}|sk-(?:proj-|svcacct-)?[A-Za-z0-9_\-]{32,}"
        r"|(?:AKIA|ASIA)[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,}"
        r"|AIza[0-9A-Za-z_\-]{35}|GOCSPX-[A-Za-z0-9_\-]{20,}|xox[abposr]-[A-Za-z0-9\-]{10,}"
        r"|EAA[A-Za-z0-9]{60,}|(?:sk|rk)_live_[A-Za-z0-9]{20,})\b"
    ),
}

EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@([A-Z0-9](?:[A-Z0-9-]*[A-Z0-9])?(?:\.[A-Z0-9](?:[A-Z0-9-]*[A-Z0-9])?)+)\b", re.I)
SKIP_DIRS = {"__pycache__", ".pytest_cache", ".venv", "venv", "build", "dist", ".git"}
TEXT_EXTS = {".py", ".ts", ".js", ".mjs", ".cjs", ".sql", ".json", ".md", ".toml", ".svg", ".html", ".txt", ".yml", ".yaml"}


def _is_exempt_email_domain(domain: str) -> bool:
    d = domain.casefold()
    return any(d == r or d.endswith("." + r) for r in RESERVED_EMAIL_DOMAINS)


def iter_showcase_files() -> list[Path]:
    out: list[Path] = []
    for p in sorted(SHOWCASE_ROOT.rglob("*")):
        if any(part in SKIP_DIRS or part.endswith(".egg-info") for part in p.parts):
            continue
        if p.is_file():
            out.append(p)
    return out


def test_all_showcase_files_are_free_of_pii_secrets_and_local_paths():
    violations: list[str] = []
    files = iter_showcase_files()
    assert files, "Expected non-empty showcase directory"

    for path in files:
        rel = path.relative_to(SHOWCASE_ROOT).as_posix()
        if path.suffix.lower() in TEXT_EXTS or path.name in ("LICENSE", "NOTICE", ".gitignore"):
            text = path.read_text(encoding="utf-8")
            for lineno, line in enumerate(text.splitlines(), 1):
                # Skip regex pattern definition lines inside scanners/guards themselves
                is_regex_def = rel in (
                    "guards/secret_scan.py",
                    "ops_core/release_check.py",
                    "tests/test_showcase_clean.py",
                    "scripts/security_audit.py",
                ) and "re.compile" in line
                # The author's deliberate copyright attribution is allowed (NOTICE line 2 only).
                is_attribution = rel == "NOTICE" and line.startswith("Copyright ")
                for rule_name, rx in SCAN_RULES.items():
                    if is_regex_def and rule_name in ("private-key-header", "credential-token", "local-windows-path"):
                        continue
                    if is_attribution and rule_name == "private-identity-or-project":
                        continue
                    if rx.search(line):
                        violations.append(f"{rel}:{lineno} [{rule_name}]")
                for m in EMAIL_RE.finditer(line):
                    if not _is_exempt_email_domain(m.group(1)):
                        violations.append(f"{rel}:{lineno} [non-reserved-email:{m.group(1)}]")
        elif path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
            # Inspect ASCII printable strings in image metadata chunks (tEXt/iTXt/EXIF)
            raw_ascii = path.read_bytes().decode("latin-1")
            for m_priv in re.finditer(_PRIVATE_TERMS, raw_ascii, re.I):
                violations.append(f"{rel}:binary [{m_priv.group(0)}]")

    assert violations == [], f"Found privacy/security violations:\n" + "\n".join(violations)

    from scripts.security_audit import run_audit  # noqa: PLC0415

    audit_report = run_audit(root=SHOWCASE_ROOT, key_dir=SHOWCASE_ROOT)
    assert audit_report["ok"] is True, f"security_audit failed: {audit_report['violations']}"
