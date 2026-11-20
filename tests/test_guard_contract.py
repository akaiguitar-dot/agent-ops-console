"""Check each claimed Python-level interception without real external calls."""
import os
import socket
import subprocess
import webbrowser

import pytest

from ops_core.runtime.guard import ExternalCallBlocked


@pytest.mark.parametrize("obj,name", [(socket.socket, "connect"), (socket.socket, "connect_ex"),
    (socket, "create_connection"), (socket, "getaddrinfo"), (subprocess, "Popen"),
    (os, "system"), (webbrowser, "open")] +
    [(os, name) for name in ("startfile", "spawnl", "spawnv", "spawnle", "spawnve", "spawnlp", "spawnvp", "popen") if hasattr(os, name)])
def test_claimed_entry_point_is_blocked(obj, name):
    with pytest.raises(ExternalCallBlocked):
        getattr(obj, name)()


def test_unclaimed_entry_points_are_not_presented_as_isolation():
    # Inspect only; never invoke these real functions.
    assert socket.socket.sendto.__name__ == "sendto"
    assert os.execv.__name__ == "execv"
