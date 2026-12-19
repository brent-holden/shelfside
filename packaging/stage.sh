#!/usr/bin/env bash
# Install Shelfside's files into a root tree, as a system package lays them
# out.  Shared by the .rpm and .deb builds.
#
#   packaging/stage.sh DESTDIR
#
#   /usr/bin/shelfside                         launcher
#   /usr/share/shelfside/shelfside/            the Python package
#   /usr/share/shelfside/gnome-extension/      optional Shell companion
#   /usr/share/shelfside/scripts/              extension install helper
#   /usr/share/applications, metainfo, icons, license
set -euo pipefail

dest="${1:?usage: stage.sh DESTDIR}"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
id=io.github.shelfside.Shelfside

install -d "$dest/usr/share/shelfside/shelfside"
install -m 0644 "$here"/shelfside/*.py "$dest/usr/share/shelfside/shelfside/"
find "$dest/usr/share/shelfside" -name __pycache__ -type d -prune -exec rm -rf {} +

install -Dm 0755 "$here/packaging/shelfside-launcher" "$dest/usr/bin/shelfside"

install -Dm 0644 "$here/data/$id.desktop" \
    "$dest/usr/share/applications/$id.desktop"
install -Dm 0644 "$here/data/$id.metainfo.xml" \
    "$dest/usr/share/metainfo/$id.metainfo.xml"
install -Dm 0644 "$here/data/icons/hicolor/scalable/apps/$id.svg" \
    "$dest/usr/share/icons/hicolor/scalable/apps/$id.svg"
install -Dm 0644 "$here/LICENSE" \
    "$dest/usr/share/licenses/shelfside/LICENSE"

# Optional GNOME Shell companion.  It is only installed as files; the
# package never enables it or touches a user's Shell configuration.
install -Dm 0644 "$here/gnome-extension/metadata.json" \
    "$dest/usr/share/shelfside/gnome-extension/metadata.json"
install -Dm 0644 "$here/gnome-extension/extension.js" \
    "$dest/usr/share/shelfside/gnome-extension/extension.js"
install -Dm 0644 "$here/gnome-extension/package.json" \
    "$dest/usr/share/shelfside/gnome-extension/package.json"
install -Dm 0755 "$here/scripts/shelfside-extension.sh" \
    "$dest/usr/share/shelfside/scripts/shelfside-extension.sh"