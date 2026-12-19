"""Test isolation: private HOME/XDG dirs, no real session, no IPv4/IPv6.

The autouse fixtures in this file apply to every test:

* ``isolated_environment`` gives each test its own HOME, XDG data/config/
  cache/runtime directories, GSettings memory backend, and a unique
  application id.  When the suite is run through ``tests/headless.sh`` the
  private D-Bus session from that script is preserved; otherwise the session
  bus address is blanked so a bare ``pytest`` cannot talk to the developer's
  desktop.
* ``block_network`` replaces ``socket.socket`` with a guard that refuses
  AF_INET and AF_INET6.  AF_UNIX sockets (D-Bus, X11) keep working, so the
  tests can exercise the real CLI and GTK without any network access.
"""

from __future__ import annotations

import os
import socket
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class NetworkAccessBlocked(RuntimeError):
    """Raised when a test tries to create an IPv4 or IPv6 socket."""


@pytest.fixture(autouse=True)
def block_network(monkeypatch):
    """Make AF_INET/AF_INET6 sockets impossible for the whole test suite."""
    real_socket = socket.socket
    real_socketpair = socket.socketpair

    class GuardedSocket(real_socket):
        def __init__(self, family=-1, type=-1, proto=-1, fileno=None):
            if family in (socket.AF_INET, socket.AF_INET6):
                raise NetworkAccessBlocked(
                    "network access is disabled in tests "
                    f"(socket family {family})"
                )
            super().__init__(family, type, proto, fileno)

    def guarded_socketpair(
        family=socket.AF_UNIX,
        type=socket.SOCK_STREAM,
        proto=0,
        fileno=None,
    ):
        if family in (socket.AF_INET, socket.AF_INET6):
            raise NetworkAccessBlocked(
                "network access is disabled in tests "
                f"(socketpair family {family})"
            )
        return real_socketpair(family, type, proto)

    monkeypatch.setattr(socket, "socket", GuardedSocket)
    monkeypatch.setattr(socket, "socketpair", guarded_socketpair)


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path, monkeypatch):
    home = tmp_path / "home"
    data = tmp_path / "data"
    config = tmp_path / "config"
    cache = tmp_path / "cache"
    runtime = tmp_path / "runtime"
    for directory in (home, data, config, cache, runtime):
        directory.mkdir(parents=True, exist_ok=True)
    os.chmod(runtime, 0o700)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.setenv("GSETTINGS_BACKEND", "memory")
    monkeypatch.setenv("GTK_A11Y", "none")
    monkeypatch.setenv("NO_AT_BRIDGE", "1")
    # Never let a test attach to the developer's Wayland or accessibility
    # bus.  The headless harness supplies a private X11 display and D-Bus.
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.delenv("AT_SPI_BUS_ADDRESS", raising=False)
    if os.environ.get("SHELFSIDE_HEADLESS") == "1":
        # tests/headless.sh wraps the suite in dbus-run-session; keep that
        # private bus so Gio.Application can own its well-known name.
        pass
    else:
        # A bare pytest must not talk to the developer's real session bus.
        monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "")
    monkeypatch.delenv("SHELFSIDE_DATA_DIR", raising=False)
    monkeypatch.delenv("SHELFSIDE_CONFIG_DIR", raising=False)
    monkeypatch.setenv(
        "SHELFSIDE_APP_ID",
        f"io.github.shelfside.Shelfside.Test{os.getpid()}{uuid.uuid4().hex[:8]}",
    )
    yield