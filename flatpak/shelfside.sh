#!/bin/sh
# Launcher installed as /app/bin/shelfside in the Flatpak sandbox.
PYTHONPATH=/app/share/shelfside
export PYTHONPATH
exec /usr/bin/python3 -m shelfside "$@"