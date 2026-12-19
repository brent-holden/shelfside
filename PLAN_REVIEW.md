# Shelfside plan review

**Verdict: REVISE.** The standalone app and optional extension are feasible, and the scope is
reasonable for a Dropover-class utility. No fundamental blocker was found. The plan should be
corrected first in five places: the drag-and-drop data contract, single-instance/CLI lifecycle,
durable-store behavior, ZIP safety details, and the extension's window-management/cleanup
contract. The current verification section would not catch several of the likely failures.

Checked against the target host: Fedora 45, GNOME Shell 51.2, GTK 4.24.2, libadwaita 1.10,
Python 3.15.3. `Gdk.FileList`, `Gdk.ContentProvider.new_for_bytes`, `Gio.AppInfo`,
`Gio.ApplicationCommandLine`, and `Gtk.FileDialog` are available. `Gdk.FileList` requires
GTK 4.6 (the array constructor 4.8), which is fine for this target.

## P0 — correct these before implementation

- [ ] **Specify the exact DnD formats and negotiation rules (Architecture / `dnd.py`).**
      "Use `Gdk.FileList`, strings, and URI lists" is not yet an implementable contract.
      - For **drag-out**, restrict both `Gtk.DragSource` and `Gtk.DropTarget` to
        `Gdk.DragAction.COPY`. Do not offer `MOVE`; a file manager must never be able to
        move/remove the source after a shelf export.
      - Build the content provider in `Gtk.DragSource::prepare` from a **snapshot of the
        selection at drag start**, and define whether dragging an unselected row first selects
        it or drags only that row. Specify precedence/fallback for mixed file/URL/text
        selections.
      - Local-file export should use `Gdk.FileList`, but do not assume that alone is sufficient
        for every non-GTK target. On this host, a provider made with
        `Gdk.ContentProvider.new_for_value(Gdk.FileList)` reports only the `GdkFileList` GType
        in its content formats. Verify the actual Wayland offers in Nautilus, Firefox, and
        Chromium. Where `text/uri-list` is required, add an explicit provider with
        `Gdk.ContentProvider.new_for_bytes("text/uri-list", ...)`, using `GFile.get_uri()`
        (never raw paths) and CRLF-separated, correctly escaped URIs per RFC 2483.
      - For **drop-in**, do not assume every source supplies `Gdk.FileList`. Browsers commonly
        offer URI lists and/or HTML, and raw image drops may be bytes rather than files. Declare
        the accepted GTypes/MIME types and use `Gtk.DropTargetAsync` or `Gdk.Drop.read_async`
        for formats that may block; do not perform large synchronous reads in the `drop`
        handler. Parse URI lists with GLib's URI-list helper rather than ad hoc splitting, then
        apply the scheme/path validation below.
      - Clarify "images": image **files** fit the reference model, but dropped image **data**
        requires a blob store under `$XDG_DATA_HOME/shelfside`, size limits, orphan cleanup,
        and removal semantics. If that is not intended, narrow the requirement to image files
        and browser image URLs.

- [ ] **Define the process and CLI contract, not just the commands (User experience /
      `application.py`).**
      - All mutations must have one writer. Prefer routing `add`, `list`, `export`, and
        `--toggle` through the primary `Gio.Application` using `do_command_line`; if the CLI can
        edit the store directly, add an interprocess lock and re-read/merge semantics.
      - Resolve caller paths with `Gio.ApplicationCommandLine.get_cwd()` and
        `create_file_for_arg()` (or equivalent), not the primary process's cwd. Handle paths
        beginning with `-` and the `--` delimiter.
      - `list --json` and `export` must write to the **caller's** stdout via
        `Gio.ApplicationCommandLine.print_literal()`/`printerr_literal()` and set
        `set_exit_status()`; writing to the primary process's stdout loses CLI output.
      - Define `--toggle` for all states: not running, running with no window, visible, hidden,
        and multiple windows. Define hide-vs-close behavior and the application hold/release
        lifecycle (`Gio.Application.hold()`/release or an equivalent) so a hidden single-instance
        app can still service CLI/toggle requests without becoming an accidental background
        daemon.
      - Specify whether `add`/`list`/`export` may start the primary without presenting UI, and
        how a second invocation targets the correct shelf when names are duplicated or absent.

- [ ] **Make persistence failure semantics explicit (`model.py`).** Add a schema example and
      require: a unique temp file in the destination directory, flush/`fsync`, `os.replace()`,
      and directory `fsync`; data directory mode 0700 and store mode 0600; bounded text/item
      sizes; and flushing pending debounced writes on `shutdown` and before CLI success is
      reported. Quarantine only on JSON/schema corruption, not EACCES/EIO; preserve a
      too-new schema version without overwriting it. `.corrupt-<timestamp>` must not collide
      with an existing backup. Include migration tests from every released schema version.
      Document that path references do not track moves/renames and that text/raw-image blobs,
      if any, need cleanup on item removal.

- [ ] **Turn ZIP safety into testable rules (`actions.py`).** Use relative archive names based
      on explicit user-selected roots; reject absolute paths, `..`, and drive/UNC-like names;
      define collision handling for equal basenames; do not follow directory symlinks unless
      recursive inclusion was explicitly selected; skip FIFOs, sockets, devices, and unreadable
      files; skip missing files with a report; and never include the output archive itself.
      Write to a temporary file in the destination directory, then atomically rename after
      success; check existence before prompting, but also handle the overwrite race rather than
      relying only on the portal dialog. Add cancellation, progress, free-space/error handling,
      and cleanup of partial output. Worker threads must not touch GTK; marshal progress/results
      through `GLib.idle_add()` or a `Gio.Task`-style mechanism.

- [ ] **Correct the extension design and its limits (`gnome-extension/`).**
      - State plainly that a normal Wayland client cannot make itself always-on-top; only the
        compositor/extension can do that. The standalone app must still work without it.
      - Use the GNOME 45+ ESM extension format and a `metadata.json` `shell-version` list for
        46–51. On enable/disable, fully reverse side effects: destroy the panel button,
        disconnect `window-created`/window signals, forget tracked windows, and call
        `unmake_above()` where appropriate.
      - Match only Shelfside windows (prefer the GTK application ID/window app identity, with a
        verified fallback), then apply `Meta.Window.make_above()`. Handle windows created before
        and after enable, multiple windows, and window destruction. Do not use Shell `Eval` or a
        broad title match.
      - Launch/toggle through the application's D-Bus/GApplication interface where possible.
        If using `Gio.Subprocess`, do not assume GNOME Shell's PATH contains the development or
        user-installed binary; resolve an absolute path and handle the not-running case. If
        D-Bus activation is used, include the session-service file in the install plan.
      - Install per-user only, without root, with explicit install/enable/disable/uninstall
        commands and a re-login fallback if Shell does not discover a newly installed extension.
        Either test the claimed 46–51 range or narrow it; `node --check` alone is not extension
        validation.

## P1 — add the missing requirements

- [ ] **Launch safety:** allow only explicitly supported URI schemes for automatic URL opening
      (normally `http`/`https`; any others should be a deliberate decision). A dropped
      `javascript:`, `data:`, `file:`, or custom-handler URI must never be auto-opened merely
      because it was dropped. `Gio.AppInfo.launch_default_for_uri()` can invoke external
      handlers, so validate first and report errors. Opening local files remains an explicit
      user action.
- [ ] **Open containing folder:** prefer `org.freedesktop.FileManager1.ShowItems` to reveal the
      selected local file, with a fallback to opening the parent directory. Define behavior for
      missing files and non-local URIs.
- [ ] **UI responsiveness and accessibility:** load icons/thumbnails asynchronously with size
      limits and fallback icons; avoid blocking `query_exists`/thumbnail work on network mounts.
      Specify keyboard selection/activation, context-menu access, accessible names for icon-only
      controls, visible focus, and a non-color-only missing-file indication.
- [ ] **Restore behavior:** specify where window size/last shelf state lives, how a deleted last
      shelf is handled, and whether file existence checks/monitoring happen at startup or only
      on demand.

## P1 — strengthen verification before calling the app done

- [ ] Keep the Xvfb smoke test, but label it as an X11 UI test only. It does not validate
      Wayland DnD, portals, or always-on-top. Add a real Fedora 45/GNOME 51 Wayland manual or
      automated matrix: Files -> shelf (single, multiple, folders); shelf -> Files with source
      still present and unmodified; Firefox/Chromium URL and text drops; shelf -> browser URL;
      text editor text/file drops; shelf -> another shelf; mixed selections; cancelled drags;
      missing files; and copy-only behavior.
- [ ] Run CLI tests under an isolated D-Bus session as well as isolated `XDG_DATA_HOME`,
      `XDG_CONFIG_HOME`, and runtime directory. Cover remote invocation while the app is running,
      caller-relative paths, stdout/stderr and exit status, duplicate shelf names, and no
      concurrent store writers.
- [ ] Add store tests for EACCES versus corruption, too-new versions, backup-name collision,
      interrupted/short writes, full-disk/rename failure where practical, and concurrent CLI
      calls. Add ZIP tests for duplicate basenames, symlinks, special files, recursive opt-in,
      output-inside-source, overwrite refusal/confirmation, cancellation, and partial-file
      cleanup.
- [ ] Exercise the extension on GNOME 51 (and any other version advertised): install, enable,
      disable, re-enable, app launched before/after the extension, multiple windows, window
      matching, toggle, and Shell log cleanliness. Validate the desktop entry and AppStream
      metadata with the tools already listed, and make `verify-all.sh` fail clearly when Xvfb,
      `appstreamcli`, `desktop-file-validate`, or Node dependencies are missing.
