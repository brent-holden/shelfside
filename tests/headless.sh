#!/usr/bin/env bash
# Run the entire test suite with a private Xvfb display, a private D-Bus
# session, and temporary HOME/XDG directories.  The developer's graphical
# session is never inherited: DISPLAY, WAYLAND_DISPLAY,
# DBUS_SESSION_BUS_ADDRESS, XAUTHORITY, and AT_SPI_BUS_ADDRESS are removed
# before the private services start.
#
#   tests/headless.sh
#
# Extra arguments are passed to pytest (for example: tests/headless.sh -k zip).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

missing=0
need() {
    if ! command -v "$1" >/dev/null 2>&1; then
        echo "MISSING: $1 ($2)" >&2
        missing=1
    fi
}
need python3 "Python 3"
need Xvfb "xorg-x11-server-Xvfb"
need xvfb-run "xorg-x11-xauth"
need dbus-run-session "dbus-daemon"
if [[ "$missing" -ne 0 ]]; then
    echo "Required headless test tools are missing; see above." >&2
    exit 1
fi
if ! python3 -m pytest --version >/dev/null 2>&1; then
    echo "MISSING: pytest (python3-pytest)" >&2
    exit 1
fi

tmp="$(mktemp -d "${TMPDIR:-/tmp}/shelfside-headless.XXXXXX")"
cleanup() {
    rm -rf -- "$tmp"
}
trap cleanup EXIT INT TERM

mkdir -p \
    "$tmp/home" \
    "$tmp/data" \
    "$tmp/config" \
    "$tmp/cache" \
    "$tmp/runtime" \
    "$tmp/pytest"
chmod 700 "$tmp/runtime"

# Do not inherit any endpoint that could lead back to the real desktop.
unset DISPLAY WAYLAND_DISPLAY DBUS_SESSION_BUS_ADDRESS XAUTHORITY
unset AT_SPI_BUS_ADDRESS

export HOME="$tmp/home"
export XDG_DATA_HOME="$tmp/data"
export XDG_CONFIG_HOME="$tmp/config"
export XDG_CACHE_HOME="$tmp/cache"
export XDG_RUNTIME_DIR="$tmp/runtime"
export GSETTINGS_BACKEND=memory
export GTK_A11Y=none
export NO_AT_BRIDGE=1
export GDK_BACKEND=x11
export SHELFSIDE_HEADLESS=1
export SHELFSIDE_HEADLESS_ROOT="$tmp"
export PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}"

xvfb-run -a -s "-screen 0 1280x1024x24 -nolisten tcp" \
    dbus-run-session -- \
    python3 -m pytest tests -q \
        --basetemp="$tmp/pytest" \
        -o "cache_dir=$tmp/pytest-cache" \
        "$@"