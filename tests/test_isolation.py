"""Proof that the headless harness is isolated from desktop and network."""

from __future__ import annotations

import os
import socket
from pathlib import Path

import pytest

from conftest import NetworkAccessBlocked


def test_ipv4_and_ipv6_sockets_are_blocked():
    with pytest.raises(NetworkAccessBlocked):
        socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    with pytest.raises(NetworkAccessBlocked):
        socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    with pytest.raises(NetworkAccessBlocked):
        socket.create_connection(("127.0.0.1", 9), timeout=0.2)


def test_unix_sockets_still_work_for_dbus_and_x11():
    left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        left.sendall(b"ok")
        assert right.recv(2) == b"ok"
    finally:
        left.close()
        right.close()


def test_headless_environment_has_no_developer_session():
    if os.environ.get("SHELFSIDE_HEADLESS") != "1":
        pytest.skip("run via tests/headless.sh to verify the private session")

    # The harness removes the host's Wayland and D-Bus endpoints and gives
    # the suite a private Xvfb display and dbus-run-session bus.
    assert "WAYLAND_DISPLAY" not in os.environ
    assert os.environ.get("DISPLAY", "").startswith(":")
    bus = os.environ.get("DBUS_SESSION_BUS_ADDRESS", "")
    assert bus.startswith("unix:")
    assert f"/run/user/{os.getuid()}/bus" not in bus

    assert os.environ.get("GSETTINGS_BACKEND") == "memory"
    assert os.environ.get("GTK_A11Y") == "none"

    root = Path(os.environ["SHELFSIDE_HEADLESS_ROOT"])
    for name in (
        "HOME",
        "XDG_DATA_HOME",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_RUNTIME_DIR",
    ):
        path = Path(os.environ[name])
        assert path.is_relative_to(root), (name, path)
    runtime = Path(os.environ["XDG_RUNTIME_DIR"])
    assert (runtime.stat().st_mode & 0o777) == 0o700