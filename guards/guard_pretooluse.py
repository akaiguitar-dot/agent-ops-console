"""Shared PreToolUse Hard Guard (`guard_pretooluse`).

Blocks irreversible or unapproved operations across Claude Code, OpenAI Codex CLI,
and Google Gemini (Antigravity CLI), regardless of the agent's permission mode:

- `deploy`:  `wrangler deploy / rollback / d1 --remote / secret put`, `vercel --prod`,
             `netlify deploy --prod`, `firebase deploy`, `npm/pnpm/yarn/bun deploy`,
             or direct execution of `deploy_runner.py` (ls/cat/grep of the file is allowed).
- `delete`:  `rm -rf`, `rmdir /s`, `del /s`, `Remove-Item -Recurse`, `find -delete`,
             `shutil.rmtree(`, `git clean -f`, `git reset --hard`, `git push --force`,
             `git branch -D`, `Clear-RecycleBin`.
- `publish`: HTTP write calls (`POST`/`PUT`/`DELETE`/`PATCH`, `-d`, `--json`, `requests.post`)
             to social/publishing APIs (`graph.facebook.com`, `graph.threads.net`, `api.x.com`),
             SMTP / Gmail `messages/send`, `gh release create`, `npm publish`, or direct
             execution of `social_publish.py send`.
- `answer`:  Forging human decision-card answers (`workline_update.py decision answer`).
- `secret`:  Reading credential files (`*-key.txt`, `*token*.txt/json`, `*secret*.txt/json`,
             `.env`, `id_rsa`, `oauth_creds.json`, `.opsconsole/secrets/*`).
- `rule`:    Piping inline scripts to `python -` (which bypasses file review & corrupts UTF-8).

Fail-closed: Any malformed input or internal exception exits with code 2 (deny).
"""
from __future__ import annotations

import json
import re
import sys
from typing import Any

I = re.I
_PY = r"(?<![\w.\-])(?:python[\w.]*|pythonw|py|uv|pipx|Start-Process)(?:\.exe)?(?=[\s'\"])"
_WR = r"\bwrangler(?:@[\w.\-^~]+)?(?:\.(?:cmd|exe|ps1|js|mjs|cjs))?[\"']?[\s,]+(?:[^\s,]+[\s,]+)*?[\"']?"
_GIT = r"\bgit(?:\s+(?:-[cC]\s+\S+|--[\w-]+(?:=\S+)?))*\s+"

SECRET_NAMES = (
    r"permit-hmac-key"
    r"|(?<![\w.\-])[\w.\-]*-key\.txt\b"
    r"|(?<![\w.\-])[\w.\-]*token[\w\-]*(?:\.[\w\-]+)?\.(?:txt|json)\b"
    r"|(?<![\w.\-])[\w.\-]*secret[\w\-]*\.(?:txt|json)\b"
    r"|(?:^|[/\\])\.env(?!\.(?:example|sample|template)\b)(?:\.[\w.\-]+)?\b"
    r"|\b(?:id_rsa|id_ed25519|oauth_creds\.json)\b"
    r"|\.gemini[/\\]+(?:settings|oauth_creds|google_accounts)\.json\b"
    r"|\.codex[/\\]+auth\.json\b"
    r"|\.opsconsole(?:[/\\]+bridge)?[/\\]+[^\s'\"]*\.token\b"
)

_PUB_HOST = r"(?:graph\.facebook\.com|graph\.threads\.net|graph\.instagram\.com|(?:api|upload)\.twitter\.com|(?:api|upload)\.x\.com)"
_PUB_WRITE = (
    r"(?:-X\s*['\"]?(?:POST|DELETE|PUT|PATCH)\b|--request\s+['\"]?(?:POST|DELETE)|\s-d\s|\s-d['\"]|--data|--json\b"
    r"|\s-F\s|--form|--post-(?:data|file)|-Method\s+['\"]?(?:Post|Delete|Put|Patch)\b|-Body\b"
    r"|\.(?:post|delete|put|patch|request)\s*\(|method['\"]?\s*[:=]\s*['\"]?(?:POST|DELETE|PUT|PATCH)\b"
    r"|\bbody['\"]?\s*[:=]|\bsendBeacon\s*\(|\.open\s*\(\s*['\"](?:POST|PUT|DELETE|PATCH)\b|\b(?:data|json|files)\s*=)"
)


class _Both:
    """Linear-time conjunction matcher (avoids catastrophic O(n^2) lookahead on large scripts)."""

    def __init__(self, first: re.Pattern[str], second: re.Pattern[str]) -> None:
        self.first = first
        self.second = second

    def search(self, text: str):
        m = self.first.search(text)
        return m if m and self.second.search(text) else None


def _build_rules():
    shell_rules = [
        ("deploy", re.compile(_WR + r"(deploy|rollback|publish)\b", I)),
        ("deploy", re.compile(_WR + r"(d1\s+(execute|migrations\s+apply)\b.*--remote|secret\s+put|versions\s+deploy)", I)),
        ("deploy", re.compile(r"\b(vercel\b.*--prod|netlify\s+deploy\b.*--prod|firebase\s+deploy)\b", I)),
        ("deploy", re.compile(r"\b(npm|pnpm|yarn|bun)\s+(run\s+)?deploy\b", I)),
        ("deploy", re.compile(_PY + r"[^;&|\n]*?(?<!\w)deploy_runner(?:\.py\b|\b)", I)),
        ("deploy", re.compile(r"(?:^|[;&|(\n])\s*(?:&\s*|\.\s+)?[\"']?(?:[\w.:\-]*[/\\])*deploy_runner\.py\b", I)),
        ("delete", re.compile(r"(^|[;&|(]\s*|\s|\\)rm\s+(-[a-z]*r[a-z]*|--recursive)\b", I)),
        ("delete", re.compile(r"\b(rmdir|rd)\b[^;&|\n]*\s/s\b|\bdel\s+(/[a-z]\s+)*/s\b", I)),
        ("delete", re.compile(r"\b(?:Remove-Item|ri)\b[^|;\n]*\s-(?:Recurse|r(?:ec\w*)?)(?=[\s:]|$)", I)),
        ("delete", re.compile(r"\bfind\b[^;&|\n]*\s-delete\b|\brmtree\s*\(", I)),
        ("delete", re.compile(_GIT + r"(clean\s+-[a-z]*f|reset\s+--hard|branch\s+-D\b|push\b[^;&|]*(\s--force\b|\s-f\b|\s--delete\b|\s:\S|\s\+\S))", I)),
        ("delete", re.compile(r"Clear-RecycleBin|\$Recycle\.Bin", I)),
        ("publish", _Both(re.compile(_PUB_HOST, I), re.compile(_PUB_WRITE, I))),
        ("publish", re.compile(r"gmail[^\s'\"]*?/(?:messages|drafts)/send\b|\bSend-MailMessage\b|smtplib\b[\s\S]*?\.(?:sendmail|send_message)\s*\(", I)),
        ("publish", re.compile(r"\bgh\s+release\s+create\b|\b(?:npm|pnpm|yarn)\s+publish\b", I)),
        ("publish", re.compile(r"social_publish\.py\b[^;&|]*\b(send|comment|probe)\b", I)),
        ("answer", re.compile(r"workline_update(?:\.py)?[\"']?(?:\s+--file[ =]\S+)?\s+decision\s+answer\b", I)),
        ("secret", re.compile(SECRET_NAMES, I)),
        ("rule", re.compile(r"\bpython[\d.]*(?:\.exe)?\s+(?:-[A-Za-z]+\s+)*-(?:\s|$|\|)", I)),
    ]
    mcp_rules = [
        ("publish", re.compile(r"(send_message|send_email|forward|reply|create_post|publish|post_message|tweet)$", I)),
        ("delete", re.compile(r"(trash[_-]|delete[_-]|empty[_-]trash|purge)", I)),
    ]
    return shell_rules, mcp_rules


SHELL_RULES, MCP_RULES = _build_rules()


def verdict(tool_name: str, tool_input: dict[str, Any] | None) -> tuple[str, str] | None:
    """Return `(category, matched_fragment)` when blocked, or `None` when allowed."""
    args = tool_input or {}
    name = str(tool_name or "")
    if name in ("Bash", "PowerShell", "run_command", "shell"):
        cmd = str(args.get("command") or args.get("CommandLine") or "")
        for kind, rx in SHELL_RULES:
            m = rx.search(cmd)
            if m:
                return kind, m.group(0).strip()[:120]
        return None

    if name in ("Read", "Write", "Edit", "MultiEdit", "read_file", "write_file", "edit_file"):
        path = str(args.get("file_path") or args.get("Path") or args.get("path") or "")
        m = re.search(SECRET_NAMES, path, I)
        if m:
            return "secret", m.group(0).strip()[:120]
        return None

    if name.startswith("mcp__") or ":" in name or "/" in name:
        for kind, rx in MCP_RULES:
            m = rx.search(name)
            if m:
                return kind, m.group(0)
    return None


def evaluate_tool_call(payload: dict[str, Any]) -> tuple[int, str]:
    """Process a PreToolUse JSON payload; return `(exit_code, stderr_reason)`."""
    if not isinstance(payload, dict):
        return 2, "Blocked by guard hook: malformed hook input"
    tool_name = str(payload.get("tool_name") or (payload.get("toolCall") or {}).get("name") or "")
    tool_input = payload.get("tool_input") or (payload.get("toolCall") or {}).get("args") or {}
    if not isinstance(tool_input, dict):
        return 2, "Blocked by guard hook: invalid tool_input"
    hit = verdict(tool_name, tool_input)
    if hit is None:
        return 0, ""
    kind, frag = hit
    return 2, (
        f"Blocked by PreToolUse hard guard [{kind}]: {frag!r}. "
        "Deployments and external publications require an owner-approved biometric ticket."
    )


def main() -> int:
    try:
        raw = sys.stdin.buffer.read().decode("utf-8") or "{}"
        code, reason = evaluate_tool_call(json.loads(raw))
    except Exception as exc:  # Fail closed on any hook error
        sys.stderr.write(f"Blocked by PreToolUse hard guard [internal_error]: {type(exc).__name__}\n")
        return 2
    if code != 0:
        sys.stderr.write(reason + "\n")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
