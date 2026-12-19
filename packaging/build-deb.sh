#!/usr/bin/env bash
# Build the Shelfside .deb (all architectures) into dist/.
#   packaging/build-deb.sh          needs: dpkg-deb (Debian/Ubuntu)
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
version=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$here/shelfside/__init__.py")
if [[ -z "$version" ]]; then
    echo "could not determine version from shelfside/__init__.py" >&2
    exit 1
fi
if ! command -v dpkg-deb >/dev/null 2>&1; then
    echo "dpkg-deb is required (install dpkg on Debian/Ubuntu)" >&2
    exit 1
fi

root=$(mktemp -d)
trap 'rm -rf "$root"' EXIT
"$here/packaging/stage.sh" "$root"

# Debian keeps licence and changelog in /usr/share/doc/<package>/.
rm -rf "$root/usr/share/licenses"
install -d "$root/usr/share/doc/shelfside"
cat > "$root/usr/share/doc/shelfside/copyright" <<'COPYRIGHT'
Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
Upstream-Name: Shelfside
Source: https://github.com/brent-holden/shelfside

Files: *
Copyright: 2026 new-apps contributors
License: MIT
COPYRIGHT
sed 's/^/    /; s/^[[:space:]]*$//' "$here/LICENSE" \
    >> "$root/usr/share/doc/shelfside/copyright"
printf 'shelfside (%s) unstable; urgency=medium\n\n  * Shelfside %s; see https://github.com/brent-holden/shelfside/releases\n\n -- Brent Holden <brent.holden@gmail.com>  %s\n' \
    "$version" "$version" "$(LC_ALL=C date -R)" \
    | gzip -9n > "$root/usr/share/doc/shelfside/changelog.gz"
chmod 0644 "$root/usr/share/doc/shelfside/"*

install -d "$root/DEBIAN"
size=$(du -sk --exclude=DEBIAN "$root" | cut -f1)
cat > "$root/DEBIAN/control" <<CONTROL
Package: shelfside
Version: $version
Section: gnome
Priority: optional
Architecture: all
Maintainer: Brent Holden <brent.holden@gmail.com>
Installed-Size: $size
Depends: python3, python3-gi, gir1.2-glib-2.0, gir1.2-gtk-4.0, gir1.2-adw-1, gir1.2-gdkpixbuf-2.0
Homepage: https://github.com/brent-holden/shelfside
Description: Persistent drag-and-drop shelves for GNOME
 Shelfside is a compact GNOME utility for collecting files, folders, web
 links, and text on named shelves. Shelves survive restarts and can be
 created, renamed, colored, pinned, and deleted.
 .
 Drag items back out to Files, an editor, a browser, or another shelf.
 Drags are copy-only and never move or delete the source. Shelfside can
 export a shelf as UTF-8 text, create a safe ZIP from selected local files,
 reveal files through the file manager, and report missing references.
 .
 A single-writer command-line interface supports add, list, export, and
 window toggle operations through the running application. The optional
 GNOME Shell companion files are installed but never enabled automatically.
CONTROL

mkdir -p "$here/dist"
out="$here/dist/shelfside_${version}_all.deb"
dpkg-deb --build --root-owner-group -Zxz "$root" "$out" >/dev/null
echo "$out"