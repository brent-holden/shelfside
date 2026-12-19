#!/usr/bin/env bash
# Run every check Shelfside claims.  Fails clearly when a required tool is
# missing instead of silently skipping it.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
export PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}"
export GTK_A11Y=none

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
need desktop-file-validate "desktop-file-utils"
need appstreamcli "appstream"
need dbus-run-session "dbus-daemon"
need gdbus "glib2"
if [[ -f gnome-extension/extension.js ]]; then
    need node "nodejs (for extension syntax check)"
fi
if [[ "$missing" -ne 0 ]]; then
    echo "Required verification tools are missing; see above." >&2
    exit 1
fi
if ! python3 -m pytest --version >/dev/null 2>&1; then
    echo "MISSING: pytest (python3-pytest)" >&2
    exit 1
fi
python3 - <<'PY' || exit 1
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw  # noqa: F401
PY

echo "== pytest (full private-Xvfb/private-D-Bus suite) =="
"$ROOT/tests/headless.sh"

echo "== desktop-file-validate =="
desktop-file-validate data/*.desktop

echo "== appstreamcli validate --no-net =="
appstreamcli validate --no-net data/*.metainfo.xml

if [[ -f gnome-extension/extension.js ]]; then
    echo "== node --check extension.js =="
    node --check gnome-extension/extension.js
fi

echo "ALL CHECKS PASSED"