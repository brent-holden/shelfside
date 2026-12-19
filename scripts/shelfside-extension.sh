#!/usr/bin/env bash
# Per-user install/enable/disable/uninstall for the optional Shelfside
# GNOME Shell companion.  Never uses root and never touches other extensions.
set -euo pipefail

UUID="shelfside@shelfside.app"
SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/gnome-extension"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
DEST="$DATA_HOME/gnome-shell/extensions/$UUID"

usage() {
    cat <<EOF
Usage: $(basename "$0") install|enable|disable|uninstall

  install     Copy the extension to $DEST
  enable      Enable it with gnome-extensions (log out/in first if new)
  disable     Disable it and restore Shelfside windows
  uninstall   Disable and remove only $DEST
EOF
}

require_shell_tool() {
    if ! command -v gnome-extensions >/dev/null 2>&1; then
        echo "gnome-extensions not found; install GNOME's extension tools." >&2
        exit 1
    fi
}

case "${1:-}" in
    install)
        mkdir -p "$DATA_HOME/gnome-shell/extensions"
        mkdir -p "$DEST"
        cp "$SOURCE_DIR/metadata.json" "$SOURCE_DIR/extension.js" "$DEST/"
        echo "Installed $UUID to $DEST"
        echo "If GNOME Shell has not seen it yet, log out and back in, then run:"
        echo "  $(basename "$0") enable"
        ;;
    enable)
        require_shell_tool
        if ! gnome-extensions enable "$UUID"; then
            echo "Enable failed. If this is a new install, log out/in and retry." >&2
            exit 1
        fi
        ;;
    disable)
        require_shell_tool
        gnome-extensions disable "$UUID" || true
        ;;
    uninstall)
        require_shell_tool
        gnome-extensions disable "$UUID" 2>/dev/null || true
        if [[ -d "$DEST" ]]; then
            if [[ "$DEST" != */gnome-shell/extensions/"$UUID" ]]; then
                echo "Refusing to remove unexpected path: $DEST" >&2
                exit 1
            fi
            if [[ ! -f "$DEST/metadata.json" ]]; then
                echo "Refusing to remove $DEST (no metadata.json; not our extension?)" >&2
                exit 1
            fi
            rm -rf -- "$DEST"
            echo "Removed $DEST"
        else
            echo "Not installed: $DEST"
        fi
        ;;
    -h|--help|help|"")
        usage
        ;;
    *)
        usage >&2
        exit 2
        ;;
esac