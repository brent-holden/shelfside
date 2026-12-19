#!/usr/bin/env bash
# Build the Shelfside Flatpak bundle and an unsigned local OSTree repo:
#
#   dist/shelfside-<version>.flatpak   single-file bundle
#   dist/flatpak-repo/                 unsigned local repository
#
# Needs: flatpak-builder and, from Flathub (per-user is fine):
#   org.gnome.Platform//51 org.gnome.Sdk//51
#
#   packaging/build-flatpak.sh             build bundle + repo
#   packaging/build-flatpak.sh --install   also install the bundle for this user
set -euo pipefail

cd "$(dirname "$0")/.."

APP=io.github.shelfside.Shelfside
VERSION=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' shelfside/__init__.py)
if [[ -z "$VERSION" ]]; then
    echo "could not determine version from shelfside/__init__.py" >&2
    exit 1
fi
if ! command -v flatpak-builder >/dev/null 2>&1; then
    echo "flatpak-builder is required" >&2
    exit 1
fi

mkdir -p dist

echo "==> flatpak-builder"
flatpak-builder --user --force-clean --disable-rofiles-fuse \
    --install-deps-from=flathub \
    --state-dir=dist/.flatpak-builder \
    --repo=dist/flatpak-repo \
    dist/flatpak-build \
    flatpak/$APP.yml

echo "==> Bundle"
flatpak build-bundle \
    --runtime-repo=https://dl.flathub.org/repo/flathub.flatpakrepo \
    dist/flatpak-repo "dist/shelfside-$VERSION.flatpak" "$APP"
ls -la "dist/shelfside-$VERSION.flatpak"

if [[ "${1:-}" == "--install" ]]; then
    flatpak install --user -y --reinstall "dist/shelfside-$VERSION.flatpak"
fi