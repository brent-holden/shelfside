# Shelfside

Persistent, named drag-and-drop shelves for GNOME. Shelfside keeps references
to files, folders, web links, and text; it never moves or deletes the source.
It is inspired by the macOS utility **Dropover**, but it does not claim
Dropover's image/OCR/PDF/watch-folder feature set.

Version 0.1.0 · MIT license · Python 3 / GTK4 / libadwaita

## What it does

- Create, rename, color, pin, and delete named shelves. The last open shelf and
  window geometry are restored at launch.
- Drop files, folders, URI lists, and plain text onto a shelf. Image **files**
  and browser image **URLs** work; raw image-data drops are out of scope.
- Drag one item or a multi-selection back out to Files, an editor, a browser,
  or another shelf. Drags are **COPY-only**: a target can never move or remove
  the source.
- See name, type, source URI, and an explicit "Missing file" state when a
  referenced path no longer exists. Missing references are preserved until you
  remove them or use **Clear Missing**.
- Open an item, reveal a local file through
  `org.freedesktop.FileManager1.ShowItems` (with a parent-folder fallback),
  copy its URI/text, remove it from the shelf, export the shelf as UTF-8 text,
  or create a safe ZIP from selected local files.
- Automate the same store through a single-writer CLI: `add`, `list`, `export`,
  and `--toggle`.

The interface is a compact libadwaita window: a shelf sidebar on the left and
an item grid on the right. It has keyboard selection (Ctrl+A, Delete, Ctrl+C,
Shift+F10/Menu for the context menu), accessible labels on icon-only controls,
visible focus, and non-color-only missing indicators.

## Dependencies

Fedora 45+ (developed against Fedora 45, GNOME 51, GTK 4.24, libadwaita 1.10,
Python 3.15):

- `python3`, `python3-gobject`, `gtk4`, `libadwaita`, `gdk-pixbuf2`
- Optional, for verification only: `xorg-x11-server-Xvfb`, `xorg-x11-xauth`,
  `desktop-file-utils`, `appstream`, `dbus-daemon`, `glib2`, `nodejs`

Ubuntu 26.04+ runtime packages:

- `python3`, `python3-gi`, `gir1.2-glib-2.0`, `gir1.2-gtk-4.0`,
  `gir1.2-adw-1`, `gir1.2-gdkpixbuf-2.0`

PyGObject/GTK/libadwaita are system packages; `pyproject.toml` intentionally
has no pip dependency that would try to rebuild them.

## Install and run

### Flatpak

From the published Flatpak reference:

```sh
flatpak install --user https://brent-holden.github.io/shelfside/shelfside.flatpakref
flatpak run io.github.shelfside.Shelfside
```

Or install a locally built single-file bundle:

```sh
packaging/build-flatpak.sh
flatpak install --user --bundle dist/shelfside-0.1.0.flatpak
flatpak run io.github.shelfside.Shelfside
```

The Flatpak has `--filesystem=host` because shelves hold references to
arbitrary files the user drops on them. It has no network permission.

### Fedora RPM

```sh
sudo dnf install ./shelfside-0.1.0-1.fc45.noarch.rpm
shelfside
```

The RPM installs the Python package under `/usr/share/shelfside`, the
`/usr/bin/shelfside` launcher, desktop entry, AppStream metainfo, icon,
license, and the optional GNOME extension files under
`/usr/share/shelfside/gnome-extension`. It never enables the extension.

### Ubuntu / Debian DEB

```sh
sudo apt install ./shelfside_0.1.0_all.deb
shelfside
```

The DEB installs the same payload as the RPM, with the license and changelog
under `/usr/share/doc/shelfside`.

### User-local source install

```sh
./install.sh                 # user-local; no root, no system directories
~/.local/bin/shelfside       # or just: shelfside (ensure ~/.local/bin is on PATH)
```

The installer copies the package to `~/.local/lib/shelfside`, writes
`~/.local/bin/shelfside`, and installs the desktop entry, AppStream metainfo,
and icon under `~/.local/share` (or the corresponding XDG directories). It
never installs the GNOME extension automatically. To remove the application
files (shelf data is kept):

```sh
./install.sh --uninstall
```

Run from the source tree without installing:

```sh
PYTHONPATH=. python3 -m shelfside
```

## Command line

```sh
shelfside                            # open the window
shelfside --toggle                   # show/hide; starts the app if needed
shelfside add [--shelf NAME] PATH|URI...
shelfside list [--json] [--shelf NAME]
shelfside export [--shelf NAME] [--json]
shelfside --version
```

Examples:

```sh
shelfside add ~/Documents/report.pdf https://example.com/reference
shelfside add --shelf Research -- ./-notes.txt
shelfside list --json
shelfside export --shelf Research > research.txt
```

- `add` resolves relative paths against the **caller's** cwd, including paths
  beginning with `-` after the conventional `--` delimiter.
- `--shelf` matches a shelf id or a unique name (case-insensitive fallback).
  If it is omitted, the last open shelf is used, then the first shelf; `add`
  creates `Shelf 1` when no shelf exists.
- `export` writes one item per line: the URI for file/URI items and the stored
  text for text items, with a trailing newline. Text containing newlines is
  written verbatim, so it can span multiple lines.
- Exit status: `0` success, `1` runtime/store/shelf error, `2` usage error.
  Errors go to the caller's stderr; `list`/`export` data goes to the caller's
  stdout.

### One writer and remote commands

Shelfside is a single-instance `Gio.Application`. `add`, `list`, `export`, and
`--toggle` are handled by the primary process in `do_command_line`; a second
invocation forwards argv, cwd, stdout/stderr, and exit status through
`Gio.ApplicationCommandLine`. Secondary processes never open the store for
writing, so concurrent CLI calls cannot lose updates.

`add`/`list`/`export` may start the primary without presenting UI. A primary
started only for a CLI command exits when the command finishes. A primary
started with `--gapplication-service` stays available for remote commands.

### `--toggle` state matrix

| State | Behavior |
| --- | --- |
| Not running | Start Shelfside and show a window |
| Running, no window | Create and show a window |
| Visible and focused | Hide all Shelfside windows; hold the app so it can be toggled back |
| Visible but unfocused | Raise/focus the top Shelfside window |
| Hidden | Show and focus the window; release the toggle hold |
| Multiple windows | Hide all if any is focused; otherwise raise the top visible one |

Closing a window is different from toggling: close destroys it. The app exits
when its last window is closed unless it was started as a service.

## Storage and failure behavior

- Store: `$XDG_DATA_HOME/shelfside/shelfside.json` (default
  `~/.local/share/shelfside/shelfside.json`), schema version 1.
- UI state: `$XDG_CONFIG_HOME/shelfside/state.json` (last shelf and window
  geometry).
- The data directory is mode `0700`; store and state files are mode `0600`.
- Writes use a unique temporary file in the destination directory, `fsync`,
  atomic `os.replace`, and a directory `fsync`. Failed writes remove their
  temporary file and leave the previous store intact.
- Bounds: 200 shelves, 2,000 items per shelf, 262,144 characters per text
  item, 8,192 characters per URI, 64 MiB store file.
- Malformed JSON or schema is quarantined as
  `shelfside.json.corrupt-<timestamp>` (collision-free) and a fresh store is
  started. Unreadable stores (EACCES/EIO), oversized stores, and stores with a
  newer schema are preserved and made read-only; Shelfside never overwrites
  them.
- Local files are references, not copies. Moving or renaming a source outside
  Shelfside does not update the reference; it becomes a missing item.

## Drag-and-drop contract

Drag-out is built in `Gtk.DragSource::prepare` from a snapshot of the selection
at drag start. Dragging a selected row drags the whole selection; dragging an
unselected row drags only that row without changing the selection.

Offered formats:

- `Gdk.FileList` for existing local files/folders;
- an explicit `text/uri-list` with escaped, CRLF-separated URIs;
- UTF-8 `text/plain;charset=utf-8` and `text/plain`.

For mixed selections, text/plain contains text items and web URIs; if the
selection contains only files, file URIs are the text fallback. Missing local
files are omitted from FileList and URI offers. Both drag source and drop
target are restricted to `Gdk.DragAction.COPY`.

Drop-in accepts `Gdk.FileList`, `text/uri-list`, and UTF-8 text through
`Gtk.DropTargetAsync`/`Gdk.Drop.read_async`, so large or slow drops do not block
the UI. Non-web schemes (`javascript:`, `data:`, custom handlers) and malformed
URIs become inert text and are never auto-opened. Only `http`/`https` URLs can
be opened, and only after an explicit user action.

## ZIP safety

- Selected local files are added with explicit relative archive names.
  Absolute paths, `..`, `.` segments, drive letters, UNC-like names, and
  backslashes are rejected.
- Duplicate basenames become `name.ext`, `name (2).ext`, `name (3).ext`, ...
  (case-insensitive collision handling).
- Directories are skipped unless **Include Folders in ZIP** is enabled. Even
  then, symbolic links are not followed and FIFOs/sockets/devices/unreadable
  files are skipped.
- Missing files are skipped and reported. The output archive and its temporary
  file are never included, even when the destination is inside a selected
  source folder.
- Output is written to a temporary file in the destination directory and
  atomically published. Existing files are not replaced without confirmation;
  the no-replace publish is atomic, so a race cannot silently clobber a file.
- Cancellation and failures remove partial output. Progress/cancellation are
  marshalled to GTK with `GLib.idle_add`; worker threads never touch widgets.

## Optional GNOME Shell companion

The `gnome-extension/` directory contains a GNOME 45+ ESM extension for Shell
46–51. A normal Wayland client cannot make itself always-on-top; only the
compositor can. The extension adds a panel button that launches/toggles
Shelfside and applies `make_above()` to Shelfside windows only. It matches the
GTK application id (`io.github.shelfside.Shelfside`) with an exact WM_CLASS
fallback, never a broad title match. Disabling it destroys the button,
disconnects all signals, forgets windows, and calls `unmake_above()`.

The extension is **not installed by `install.sh`** and is not required. RPM
and DEB packages install its files under
`/usr/share/shelfside/gnome-extension` (plus
`/usr/share/shelfside/scripts/shelfside-extension.sh`) but never enable it. A
Flatpak cannot install a Shell extension on the host.

It was syntax-checked with `node --check`; it has **not** been exercised
inside a GNOME Shell session. Install/enable/disable/uninstall explicitly:

```sh
./scripts/shelfside-extension.sh install
./scripts/shelfside-extension.sh enable     # log out/in first if newly installed
./scripts/shelfside-extension.sh disable
./scripts/shelfside-extension.sh uninstall
```

From an RPM/DEB install, use
`/usr/share/shelfside/scripts/shelfside-extension.sh`. The launcher resolves
`~/.local/bin/shelfside` first and does not assume GNOME Shell's PATH contains
it.

## Tests

The full suite runs in a private headless session:

```sh
tests/headless.sh
```

`tests/headless.sh`:

- starts a private Xvfb display and a private `dbus-run-session`;
- removes the host's `DISPLAY`, `WAYLAND_DISPLAY`,
  `DBUS_SESSION_BUS_ADDRESS`, `XAUTHORITY`, and `AT_SPI_BUS_ADDRESS`;
- uses temporary `HOME`, `XDG_RUNTIME_DIR`, `XDG_DATA_HOME`,
  `XDG_CONFIG_HOME`, and `XDG_CACHE_HOME` directories;
- sets `GSETTINGS_BACKEND=memory`, `GTK_A11Y=none`, `NO_AT_BRIDGE=1`, and
  `GDK_BACKEND=x11`;
- runs every test, including the GTK UI smoke tests, with pytest's temporary
  directory inside the private root.

An autouse fixture replaces `socket.socket` with a guard that refuses
AF_INET/AF_INET6, so tests cannot use the network. AF_UNIX sockets remain
available for D-Bus and X11. `tests/test_isolation.py` proves the socket guard
works, Unix sockets still work, and the headless environment has no host
Wayland/D-Bus endpoints and keeps HOME/XDG inside the private root.

Latest local result (Fedora 45, 2026-12-18):

```text
$ tests/headless.sh
51 passed, 54 warnings in 3.65s
```

That is 45 store/DnD/ZIP/CLI tests, 3 isolation tests, and 3 Xvfb UI tests.
The warnings are PyGObject asyncio deprecation warnings, not test failures.

`./scripts/verify-all.sh` runs the same headless suite and then checks the
desktop entry, AppStream metainfo, and extension JavaScript syntax. It fails
clearly if a required tool is missing.

### Manual GNOME/Wayland matrix (not run)

Xvfb is an X11 UI smoke test only. It does not validate Wayland drag-and-drop,
portals, or always-on-top behavior. The following still needs a real
GNOME 51 Wayland session:

- [ ] Files -> shelf: single file, multiple files, folder
- [ ] Shelf -> Files: source remains present and unmodified
- [ ] Firefox/Chromium -> shelf: URL and text drops
- [ ] Shelf -> browser: URL drop
- [ ] Text editor -> shelf and shelf -> text editor
- [ ] Shelf -> another shelf (sidebar row)
- [ ] Mixed file/URL/text selections and cancelled drags
- [ ] Missing files, copy-only behavior (no MOVE)
- [ ] Extension install, enable, disable, re-enable, app before/after
      extension, multiple windows, window matching, toggle, Shell log

## Building packages

All build outputs go to `dist/`, which is ignored by git.

```sh
packaging/build-rpm.sh        # Fedora: rpm-build, desktop-file-utils
packaging/build-deb.sh        # Debian/Ubuntu: dpkg-deb
packaging/build-flatpak.sh    # flatpak-builder + org.gnome.Sdk//51
```

`build-deb.sh` needs `dpkg-deb`; on a Fedora host it can be run in the target
container:

```sh
podman run --rm -v "$PWD:/work" -w /work docker.io/library/ubuntu:26.04 \
    packaging/build-deb.sh
```

`build-flatpak.sh` writes `dist/shelfside-<version>.flatpak` and an unsigned
local OSTree repository in `dist/flatpak-repo`. It does not sign the
repository or create a `.flatpakref`; publishing is a separate maintainer
step.

Local verification performed for 0.1.0 (Fedora 45 host, rootless Podman):

| Check | Result |
| --- | --- |
| `tests/headless.sh` | 51 passed |
| RPM build | `dist/shelfside-0.1.0-1.fc45.noarch.rpm` |
| RPM install, Fedora 45 container | `dnf install` OK; `shelfside --version` → `Shelfside 0.1.0`; Python import, desktop, metainfo, icon, extension files OK |
| DEB build | `dist/shelfside_0.1.0_all.deb` |
| DEB install, Ubuntu 26.04 container | `apt install` OK; `shelfside --version` → `Shelfside 0.1.0`; Python import, desktop, metainfo, icon, extension files OK |
| Flatpak build | `dist/shelfside-0.1.0.flatpak` and `dist/flatpak-repo` |
| Flatpak bundle install | `flatpak install --user --bundle` OK; `flatpak run io.github.shelfside.Shelfside --version` → `Shelfside 0.1.0`; uninstall OK |

The container `shelfside --version` runs print GTK display warnings because
the containers have no display; the command exits 0 and prints the version.
The Flatpak run also prints GTK theme warnings in this environment and exits
0.

## Continuous integration and releases

`.github/workflows/ci.yml` runs `tests/headless.sh` on Ubuntu 26.04 and builds
the RPM on Fedora 45 and the DEB on Ubuntu 26.04 for every push and pull
request. `.github/workflows/release.yml` builds all three package formats
when a release is published (or via manual dispatch) and attaches them to the
release. The signed Flatpak repository and `.flatpakref` are published
separately; the workflows do not create releases or `gh-pages`.

## Limitations and non-goals

- No raw image-data drops, clipboard history, OCR, PDF tooling, watch folders,
  or cloud sync.
- No move/rename tracking for referenced files.
- No always-on-top without the optional compositor extension.
- No automated Wayland DnD or GNOME Shell extension test is claimed.
- `list`/`add`/`export` are intentionally small; there is no batch action API
  beyond the CLI and no scriptable plugin interface.
- The Flatpak uses `--filesystem=host` for arbitrary shelf references; it
  does not use portals to create persistent, path-independent bookmarks.

## Project layout

```text
shelfside/            Python package
  model.py            versioned store, atomic persistence, validation
  dnd.py              COPY-only drag providers and async drop reading
  actions.py          open/reveal/copy and safe ZIP worker
  window.py           libadwaita UI
  application.py      Gio.Application, remote CLI, toggle lifecycle
data/                 desktop entry, AppStream metainfo, SVG icon
gnome-extension/      optional Shell 46–51 companion (not auto-installed)
tests/                unit, CLI, isolation, and Xvfb UI smoke tests
  headless.sh         full suite with private Xvfb/D-Bus/HOME/XDG
packaging/            RPM/DEB staging and build scripts
flatpak/              Flatpak manifest and launcher
site/                 GitHub Pages landing page
scripts/verify-all.sh full verification entry point
install.sh            user-local installer
```

## License

MIT. See [LICENSE](LICENSE).