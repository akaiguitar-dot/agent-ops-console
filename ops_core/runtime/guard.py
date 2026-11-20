"""離線護欄:測試(或任何離線演練)期間,誤碰真出口就立刻失敗。

以 Python monkeypatch 偵測列出的誤用:socket connect/connect_ex/create_connection/getaddrinfo、
subprocess.Popen、os.system、部分 os.spawn*、os.startfile/os.popen、webbrowser.open。用法:

    with forbid_externals():
        ...            # 呼叫上述已替換函式會丟 ExternalCallBlocked

出口被呼叫 = 程式寫錯了,不是環境問題。例外刻意繼承 BaseException,程式裡一般的 `except Exception` 吞不掉。
這不是不可信程式碼的安全沙箱:sendto、os.exec*、原生函式及先前保存的函式別名不保證被攔截。
需要隔離惡意程式時,必須另外使用作業系統的網路、程序與檔案權限。
"""
from __future__ import annotations

import contextlib
import os
import socket
import subprocess


class ExternalCallBlocked(BaseException):
    """BaseException:不會被程式裡的 `except Exception` 吞掉。"""


def _blocker(name):
    def _raise(*a, **k):
        raise ExternalCallBlocked(f"離線核心不允許對外呼叫:{name}")
    return _raise


@contextlib.contextmanager
def forbid_externals():
    patches = [
        (socket.socket, "connect", _blocker("socket.connect")),
        (socket.socket, "connect_ex", _blocker("socket.connect_ex")),
        (socket, "create_connection", _blocker("socket.create_connection")),
        (socket, "getaddrinfo", _blocker("socket.getaddrinfo")),
        (subprocess, "Popen", _blocker("subprocess.Popen")),
        (os, "system", _blocker("os.system")),
    ]
    for n in ("startfile", "spawnl", "spawnv", "spawnle", "spawnve", "spawnlp", "spawnvp", "popen"):
        if hasattr(os, n):
            patches.append((os, n, _blocker(f"os.{n}")))
    try:
        import webbrowser
        patches.append((webbrowser, "open", _blocker("webbrowser.open")))
    except ImportError:  # pragma: no cover
        pass
    saved = []
    try:
        for obj, name, repl in patches:
            saved.append((obj, name, getattr(obj, name)))
            setattr(obj, name, repl)
        yield
    finally:
        for obj, name, orig in reversed(saved):
            setattr(obj, name, orig)
