"""Deliverable check: validate the files a shift hands to the owner, and report *every* problem at once.

A shift that is told "one thing wrong" per attempt wastes the owner's attention on retries, so
`check()` never stops at the first problem. It returns a list of `{code, path, message, level}`;
an empty list (or only `warn` entries) means the hand-off may go out.

Checks (all offline, read-only, no process is started):

* `missing`         - the path does not exist or is an empty file.
* `html_too_big`    - an HTML deliverable over 1 MB (it must open instantly on a phone).
* `html_bad_tag`    - `<script>`, `<iframe>`, `<form>`, `<object>`, ... : a deliverable is a static page.
* `html_external`   - a remote `src` / `href` / `url()`: the page must be self-contained (inline images).
* `version_sprawl`  - a sibling file with the same stem once version words are stripped
                      (`plan.html` next to `plan-final.html`, `plan-v2.html`, `plan (1).html`, ...).
                      Two versions of one thing means the owner has to guess which is current.
                      Known pre-existing sprawl can be passed in `baseline` and is downgraded to `warn`.
"""
from __future__ import annotations

import re
from pathlib import Path

HTML_MAX_BYTES = 1024 * 1024
BAD_TAG_RE = re.compile(r"<\s*(script|iframe|frame|object|embed|form|base|link|audio|track)\b", re.I)
EXTERNAL_RE = re.compile(r"""(?:src|href)\s*=\s*["']\s*(?:https?:)?//|url\(\s*["']?\s*(?:https?:)?//""", re.I)
# Version words removed from a stem before comparing: final / copy / new / old / v2 / r3 / (1) / dates.
_VERSION_PARTS = re.compile(
    r"(?i)(?:^|[-_ .])(?:final|latest|new|old|copy|draft|rev\d*|v\d+|r\d+|\(\d+\)|\d{4}-\d{2}-\d{2}|\d{4})(?=$|[-_ .])"
)
WARN_CODES = frozenset({"version_sprawl_known"})


def stem_key(name: str) -> str:
    """File name -> comparison key: lower-cased stem with version words and separators removed."""
    stem = Path(name).stem.lower()
    prev = None
    while prev != stem:
        prev = stem
        stem = _VERSION_PARTS.sub("", stem)
    return re.sub(r"[-_ .()]+", "", stem)


def _item(code: str, path: Path, message: str) -> dict:
    return {"code": code, "path": str(path), "message": message, "level": "warn" if code in WARN_CODES else "block"}


def _check_html(p: Path) -> list[dict]:
    out: list[dict] = []
    if p.stat().st_size > HTML_MAX_BYTES:
        out.append(_item("html_too_big", p, f"{p.stat().st_size} bytes > {HTML_MAX_BYTES}; inline smaller images"))
    text = p.read_text(encoding="utf-8", errors="ignore")
    m = BAD_TAG_RE.search(text)
    if m:
        out.append(_item("html_bad_tag", p, f"<{m.group(1).lower()}> is not allowed in a static deliverable"))
    if EXTERNAL_RE.search(text):
        out.append(_item("html_external", p, "remote src/href/url(): make the page self-contained"))
    return out


def _check_sprawl(p: Path, baseline: frozenset[str]) -> list[dict]:
    key = stem_key(p.name)
    if not key:
        return []
    twins = sorted(
        q.name for q in p.parent.iterdir()
        if q.is_file() and q != p and q.suffix.lower() == p.suffix.lower() and stem_key(q.name) == key
    )
    if not twins:
        return []
    known = p.name in baseline or all(t in baseline for t in twins)
    return [_item("version_sprawl_known" if known else "version_sprawl", p, "same document in several versions: " + ", ".join(twins))]


def check(paths, *, baseline: frozenset[str] | set[str] = frozenset()) -> list[dict]:
    """Return every problem across all `paths`. Never raises for a bad deliverable."""
    base = frozenset(baseline)
    problems: list[dict] = []
    for raw in paths:
        p = Path(raw)
        if not p.is_file() or p.stat().st_size == 0:
            problems.append(_item("missing", p, "file does not exist or is empty"))
            continue
        if p.suffix.lower() in (".html", ".htm"):
            problems += _check_html(p)
        problems += _check_sprawl(p, base)
    return problems


def blocking(problems: list[dict]) -> list[dict]:
    return [x for x in problems if x["level"] == "block"]


def format_report(problems: list[dict]) -> str:
    if not problems:
        return "deliverable check: OK"
    lines = [f"deliverable check: {len(blocking(problems))} blocking, {len(problems) - len(blocking(problems))} warning"]
    lines += [f"  [{x['level']}] {x['code']}: {Path(x['path']).name}: {x['message']}" for x in problems]
    return "\n".join(lines)
