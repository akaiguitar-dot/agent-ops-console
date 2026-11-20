"""Pure, lexical checks against a caller-provided control snapshot.

No files, database, environment variables or current directory are read here.
Paths must be absolute. Resolve relative paths in the calling adapter first.
These checks coordinate cooperative tools; they are not filesystem isolation.
"""
import ntpath
import posixpath


def _path(value):
    if not isinstance(value, str) or not value or "\0" in value:
        raise ValueError("Expected an absolute path")
    value = value.replace("\\", "/")
    drive, tail = ntpath.splitdrive(value)
    if drive:
        if not ntpath.isabs(value) or not (tail.startswith("/") or (drive.startswith("//") and not tail)):
            raise ValueError("Expected an absolute path")
        return ntpath.normpath(value).replace("\\", "/").casefold().rstrip("/")
    if not posixpath.isabs(value):
        raise ValueError("Expected an absolute path")
    return posixpath.normpath(value).rstrip("/") or "/"


def check_write(path, controls, *, enabled=True):
    """Return allow/reason, plus item/holder/since on a human-owned match.

    controls is an iterable of mappings with holder, scope (absolute path list),
    item_id, holder_who and since, e.g. decoded ledger control records.
    No session bypass exists: the check applies to every automated writer.
    Disabled checks and unreadable/malformed snapshots allow the request, as
    required by this advisory policy. Symlinks are not resolved here.
    """
    if not enabled:
        return {"allow": True, "reason": "總開關關著(switch off),放行"}
    try:
        target = _path(path)
        for control in controls:
            if control.get("holder") != "human":
                continue
            scope = control["scope"]
            if not isinstance(scope, (list, tuple)):
                raise ValueError("Expected decoded scope paths")
            for prefix in scope:
                prefix = _path(prefix)
                if target == prefix or target.startswith(prefix.rstrip("/") + "/"):
                    item = control["item_id"]
                    who = control["holder_who"]
                    since = control["since"]
                    return {"allow": False, "item_id": item, "holder_who": who,
                            "since": since,
                            "reason": f"任務 {item} 由 {who} 接手中({since} 起),這段期間 AI 不能改它範圍內的檔。等對方按「交回 AI」後再繼續;交回時會附上人改過哪些檔,先讀再改。"}
        return {"allow": True, "reason": "不在任何人持有的範圍"}
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        return {"allow": True, "reason": f"操作權快照讀取失敗({type(error).__name__}),放行"}
