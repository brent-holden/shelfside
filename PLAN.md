# Shelfside implementation plan

## Problem and evidence

Dropover is a popular free macOS utility for temporary drag-and-drop shelves. The closest
Fedora/Wayland option is Collector (`it.mijorus.collector`), which accepts files, folders,
text, images, and URLs and can drag the whole collection back out. Source-level research found
that Collector deliberately clears its cache at startup/close, has no named or persistent
shelves, exports only the whole collection rather than selected items, and has no batch-action
API. Its always-on-top companion extension targets GNOME 45, not Fedora 45's GNOME 51.

Shelfside will keep Collector's useful interaction model but make shelves durable, selectable,
and automatable. It will not claim Dropover's image/OCR/PDF/watch-folder feature set.

## User experience

- A compact libadwaita window with a shelf sidebar and an item grid/list.
- Create, rename, color, pin, and delete named shelves. Restore the last open shelf at launch.
- Drop files, folders, images, URLs, and plain text onto a shelf. Show icon/thumbnail, name,
  type, source URI, and a missing-file state.
- Drag one item or a multi-selection back out to Files, an editor, a browser, or another shelf.
  File/URL exports use `text/uri-list`; text exports use UTF-8 text.
- Actions: open, open containing folder, copy URI/text, remove from shelf (never delete the
  source), create ZIP from selected local files, and clear missing items.
- Optional top-bar companion extension for GNOME Shell 46–51: launch/toggle Shelfside and set
  its window above other windows. The app remains usable without the extension.
- CLI: `shelfside`, `shelfside add PATH...`, `shelfside list --json`,
  `shelfside export [--shelf NAME]`, and `shelfside --toggle`.

## Architecture

- Python 3, GTK4, libadwaita, PyGObject.
- `model.py`: versioned JSON shelf store under `$XDG_DATA_HOME/shelfside`; atomic writes;
  durable references rather than copies for local files; explicit text/URL item types.
- `dnd.py`: GTK4 drag/drop adapters for `Gdk.FileList`, strings, and URI lists. Normalize
  `file://`, `http(s)://`, and plain text without executing dropped content.
- `actions.py`: safe action registry with typed inputs and background execution for ZIP.
- `window.py` / `application.py`: libadwaita UI, single-instance command handling, CLI.
- `data/`: desktop entry, AppStream metainfo, SVG icon.
- `gnome-extension/`: optional GNOME Shell 46–51 companion, disabled by default and installed
  only by an explicit user command.

## Safety and failure behavior

- Shelf operations never delete or modify source files. ZIP is written to a new user-selected
  destination and existing files are not overwritten without confirmation.
- Canonicalize dropped local paths. Reject NUL/control-character paths and malformed URIs.
- Ignore directories when creating a ZIP unless recursive inclusion was explicitly selected.
- Handle missing files, permission errors, duplicate drops, and corrupt stores without a crash.
  A corrupt store is preserved as `.corrupt-<timestamp>` and a fresh store is created.
- No shell interpolation for item actions. URLs are handed to `Gio.AppInfo.launch_default_for_uri`.

## Verification

- Unit tests: store round-trip/migration/corruption, path/URI normalization, dedupe, missing
  files, selected export, text export, and ZIP collision/traversal safety.
- CLI integration test using an isolated `XDG_DATA_HOME`.
- Headless GTK smoke test under Xvfb: create a shelf, add text/file items, select, and close.
- `desktop-file-validate`, `appstreamcli validate`, and `node --check` for the extension.
- `./scripts/verify-all.sh` from the repository root.

## Binding review addendum

The independent review in `PLAN_REVIEW.md` returned **REVISE**. The following decisions are
now part of this plan and override any conflicting earlier wording:

1. **DnD contract:** drag-out is COPY-only. Build providers from a selection snapshot in
   `Gtk.DragSource::prepare`; use both `Gdk.FileList` and an explicit `text/uri-list` provider
   with escaped CRLF URIs. Use `Gtk.DropTargetAsync`/`Gdk.Drop.read_async` for potentially large
   drops. Accept local files/folders, URI lists, and text. Raw image-data drops are out of scope
   for v1; image **files** and browser image URLs are supported.
2. **One writer and remote CLI:** route `add`, `list`, `export`, and `--toggle` through the
   primary `Gio.Application` with `do_command_line`. Resolve caller paths with the remote
   command-line's cwd/`create_file_for_arg`, return caller stdout/stderr and exit status through
   `Gio.ApplicationCommandLine`, and define toggle behavior for every window state. CLI commands
   must not create a second store writer.
3. **Persistence:** use unique same-directory temporary files, file and directory `fsync`, atomic
   `os.replace`, data directory mode 0700, store mode 0600, bounded text/items, and shutdown
   flushes. Quarantine only malformed JSON/schema; preserve EACCES/EIO and too-new stores without
   overwriting them. Use collision-free `.corrupt-<timestamp>` names.
4. **ZIP:** use explicit relative archive names, reject absolute/`..`/UNC-like names, define
   duplicate-basename handling, do not follow symlinks by default, skip special/unreadable files,
   never include the output itself, write a temporary file and atomically rename, and clean up
   partial output on failure/cancellation. Worker threads never touch GTK directly.
5. **Extension:** GNOME 45+ ESM format with shell versions 46–51, precise Shelfside window
   matching, `make_above()`/`unmake_above()`, complete enable/disable cleanup, and per-user
   install/enable/disable/uninstall commands. The standalone app must work without it.
6. **Safety and UX:** only `http`/`https` URLs may be opened automatically after an explicit user
   action; use `org.freedesktop.FileManager1.ShowItems` for reveal with a parent-folder fallback.
   Load thumbnails asynchronously, provide accessible names and keyboard/context-menu operation,
   and persist window/last-shelf state.
7. **Verification:** Xvfb is an X11 UI smoke test only. Include a documented GNOME 51 Wayland
   manual matrix for Files/Firefox/Chromium/text-editor drags, copy-only behavior, and extension
   lifecycle. Add isolated-D-Bus CLI tests, persistence failure tests, and the ZIP edge cases
   listed in the review. Do not claim Wayland DnD or extension behavior was tested unless it
   actually was.
