"""Advisory PreToolUse example. Install ops-core before configuring this hook.

Set OPS_CORE_LEDGER_DB to an absolute database path. OPS_CORE_CONTROL_OFF=1
disables this adapter; the ledger meta switch is also respected. Empty stdout
and exit 0 allow the request. Missing input/configuration or any read failure
allows it too. This example handles Edit, Write and MultiEdit file_path only;
it does not inspect shell commands or provide an isolation boundary.
"""
import json
import os
from pathlib import Path
import sys


def main():
    try:
        if os.environ.get("OPS_CORE_CONTROL_OFF") == "1":
            return 0
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict) or payload.get("tool_name") not in {"Edit", "Write", "MultiEdit"}:
            return 0
        inputs = payload.get("tool_input")
        path = inputs.get("file_path") if isinstance(inputs, dict) else None
        database = os.environ.get("OPS_CORE_LEDGER_DB")
        if not isinstance(path, str) or not path or not database or not Path(database).is_absolute():
            return 0
        if not Path(path).is_absolute():
            cwd = payload.get("cwd")
            if not isinstance(cwd, str) or not Path(cwd).is_absolute():
                return 0
            path = os.path.abspath(os.path.join(cwd, path))
        from ops_core.ledger import check_write
        verdict = check_write(path, session=payload.get("session_id"), db=database)
        if not verdict.get("allow", True):
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse", "permissionDecision": "deny",
                "permissionDecisionReason": verdict["reason"],
            }}, ensure_ascii=False))
    except Exception:
        # This is deliberately fail-open; keep this policy visible to deployers.
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
