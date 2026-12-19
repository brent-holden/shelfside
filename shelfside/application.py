"""Gio.Application shell and the remote command-line interface.

All commands are handled by the primary application in do_command_line(), so
there is exactly one store writer.  A second invocation forwards its argv,
cwd, stdout/stderr, and exit status through Gio.ApplicationCommandLine.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any

import gi

gi.require_version("Gio", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib

from . import __version__
from .dnd import make_file_item, make_text_item, make_uri_item
from .model import (
    APP_ID,
    AppState,
    Shelf,
    Store,
    StoreError,
    ValidationError,
    export_text,
    store_summary,
)
from .window import ShelfsideWindow

USAGE = """Usage:
  shelfside                       Open Shelfside
  shelfside --toggle              Show/hide the Shelfside window
  shelfside add [--shelf NAME] PATH|URI...
  shelfside list [--json] [--shelf NAME]
  shelfside export [--shelf NAME] [--json]

Options:
  --shelf NAME   Target a shelf by exact name (or id); defaults to the last
                 open shelf. Names are matched case-insensitively when unique.
  --json         Machine-readable JSON output for list/export.
  --toggle       Toggle window visibility (starts Shelfside if necessary).
  -h, --help     Show this help.
  --version      Print the version.

Paths for `add` are resolved relative to the caller's working directory.
Use `--` before paths that begin with '-'.
"""


class ShelfsideApplication(Adw.Application):
    def __init__(self) -> None:
        app_id = os.environ.get("SHELFSIDE_APP_ID", APP_ID)
        super().__init__(
            application_id=app_id,
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
        )
        self.store = Store()
        self.state = AppState.load()
        self.window: ShelfsideWindow | None = None
        self._toggle_held = False
        self._cli_warning_shown = False

        self.add_main_option(
            "toggle",
            0,
            GLib.OptionFlags.NONE,
            GLib.OptionArg.NONE,
            "Toggle the Shelfside window",
            None,
        )
        self.add_main_option(
            "json",
            0,
            GLib.OptionFlags.NONE,
            GLib.OptionArg.NONE,
            "Emit JSON for list/export",
            None,
        )
        self.add_main_option(
            "shelf",
            0,
            GLib.OptionFlags.NONE,
            GLib.OptionArg.STRING,
            "Shelf name or id",
            "NAME",
        )
        self.add_main_option(
            "version",
            0,
            GLib.OptionFlags.NONE,
            GLib.OptionArg.NONE,
            "Print version",
            None,
        )
        self.set_option_context_parameter_string("[COMMAND] [ARG…]")
        self.set_option_context_summary(
            "A persistent drag-and-drop shelf. Commands: add, list, export."
        )

    # -- lifecycle -------------------------------------------------------
    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        try:
            self.store.load()
        except StoreError:
            # The error is preserved on the store; CLI commands report it and
            # the UI shows a toast.  The file is never overwritten.
            pass

    def do_activate(self) -> None:
        self.present_window()

    def do_shutdown(self) -> None:
        try:
            self.store.flush()
        except StoreError:
            pass
        self.state.save()
        Adw.Application.do_shutdown(self)

    def _live_windows(self) -> list[ShelfsideWindow]:
        return [
            window
            for window in self.get_windows()
            if isinstance(window, ShelfsideWindow)
        ]

    def present_window(self) -> ShelfsideWindow:
        live = self._live_windows()
        if self.window not in live:
            self.window = live[-1] if live else None
        if self.window is None:
            self.window = ShelfsideWindow(self, self.store, self.state)
            # Gtk.Window has no usable "destroy" signal in GTK4.  "unrealize"
            # fires both for destruction and surface teardown, so reconcile
            # against the application's live window list.
            self.window.connect("unrealize", self._on_window_unrealized)
        self.window.present()
        self._release_toggle_hold()
        return self.window

    def _on_window_unrealized(self, window: ShelfsideWindow) -> None:
        if self.window is not window:
            return
        if window in self._live_windows():
            # Hiding a window can tear down its surface without closing it.
            return
        self.window = None
        self._release_toggle_hold()

    def _hold_for_hidden_window(self) -> None:
        if not self._toggle_held:
            self.hold()
            self._toggle_held = True

    def _release_toggle_hold(self) -> None:
        if self._toggle_held:
            self.release()
            self._toggle_held = False

    def toggle_windows(self) -> ShelfsideWindow | None:
        """Toggle every defined window state (see README for the matrix)."""
        windows = self._live_windows()
        if not windows:
            return self.present_window()
        active = [window for window in windows if window.is_active()]
        if active:
            for window in windows:
                window.set_visible(False)
            self._hold_for_hidden_window()
            return None
        visible = [window for window in windows if window.get_visible()]
        target = visible[-1] if visible else windows[-1]
        target.set_visible(True)
        target.present()
        self._release_toggle_hold()
        return target

    # -- command line ----------------------------------------------------
    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        args = command_line.get_arguments()
        options = command_line.get_options_dict()
        status = 0

        if options.contains("version"):
            command_line.print_literal(f"Shelfside {__version__}\n")
            command_line.set_exit_status(0)
            return 0

        toggle = options.contains("toggle")
        json_output = options.contains("json")
        shelf_variant = options.lookup_value("shelf", GLib.VariantType.new("s"))
        shelf_name = shelf_variant.get_string() if shelf_variant is not None else None
        command = args[1] if len(args) > 1 else None
        command_args = args[2:]
        # GLib leaves the conventional option delimiter in the argument
        # vector; it is not a path.  A later literal "--" is a valid path.
        if command_args[:1] == ["--"]:
            command_args = command_args[1:]

        if toggle:
            if command is not None:
                command_line.printerr_literal(
                    "shelfside: --toggle does not take a command\n"
                )
                command_line.set_exit_status(2)
                return 2
            self.toggle_windows()
            command_line.set_exit_status(0)
            return 0

        if command is None:
            self.present_window()
            command_line.set_exit_status(0)
            return 0

        if command in ("help", "--help", "-h"):
            command_line.print_literal(USAGE)
            command_line.set_exit_status(0)
            return 0

        if self.store.load_error is not None:
            command_line.printerr_literal(f"shelfside: {self.store.load_error}\n")
            command_line.set_exit_status(1)
            return 1
        if self.store.recovery_message and not self._cli_warning_shown:
            command_line.printerr_literal(
                f"shelfside: warning: {self.store.recovery_message}\n"
            )
            self._cli_warning_shown = True

        if command == "add":
            status = self._command_add(command_line, command_args, shelf_name)
        elif command == "list":
            status = self._command_list(
                command_line, shelf_name, json_output=json_output
            )
        elif command == "export":
            status = self._command_export(
                command_line, shelf_name, json_output=json_output
            )
        else:
            command_line.printerr_literal(
                f"shelfside: unknown command {command!r}\n\n{USAGE}"
            )
            status = 2
        command_line.set_exit_status(status)
        return status

    def _resolve_shelf(
        self, identifier: str | None, *, create_if_missing: bool = False
    ) -> Shelf | None:
        if identifier:
            return self.store.resolve_shelf(identifier)
        if self.state.last_shelf_id:
            try:
                return self.store.get_shelf(self.state.last_shelf_id)
            except Exception:
                pass
        if self.store.shelves:
            return self.store.shelves[0]
        if create_if_missing:
            return self.store.create_shelf("Shelf 1")
        return None

    def _command_add(
        self,
        command_line: Gio.ApplicationCommandLine,
        args: list[str],
        shelf_name: str | None,
    ) -> int:
        if not args:
            command_line.printerr_literal(
                "shelfside add: at least one PATH or URI is required\n"
            )
            return 2
        try:
            shelf = self._resolve_shelf(shelf_name, create_if_missing=True)
        except StoreError as exc:
            command_line.printerr_literal(f"shelfside add: {exc}\n")
            return 1
        assert shelf is not None
        added = 0
        duplicates = 0
        errors: list[str] = []
        for arg in args:
            try:
                gfile = command_line.create_file_for_arg(arg)
                scheme = (gfile.get_uri_scheme() or "").lower()
                if scheme == "file":
                    path = gfile.get_path()
                    if not path:
                        raise ValidationError("not a local path")
                    item = make_file_item(path)
                elif scheme in ("http", "https"):
                    item = make_uri_item(gfile.get_uri())
                else:
                    item = make_text_item(arg)
                _item, is_new = self.store.add_item(shelf.id, item)
                if is_new:
                    added += 1
                else:
                    duplicates += 1
            except (StoreError, ValidationError, GLib.Error, OSError) as exc:
                errors.append(f"{arg}: {exc}")
        if added or duplicates:
            try:
                self.store.save()
            except StoreError as exc:
                command_line.printerr_literal(f"shelfside add: {exc}\n")
                return 1
        message = (
            f"Added {added} item{'s' if added != 1 else ''} to "
            f"{shelf.name!r}"
        )
        if duplicates:
            message += f"; {duplicates} duplicate(s)"
        if errors:
            message += f"; {len(errors)} error(s)"
        command_line.print_literal(message + "\n")
        for error in errors:
            command_line.printerr_literal(f"shelfside add: {error}\n")
        return 1 if errors else 0

    def _command_list(
        self,
        command_line: Gio.ApplicationCommandLine,
        shelf_name: str | None,
        *,
        json_output: bool,
    ) -> int:
        try:
            shelf = self._resolve_shelf(shelf_name) if shelf_name else None
        except StoreError as exc:
            command_line.printerr_literal(f"shelfside list: {exc}\n")
            return 1
        if json_output:
            if shelf_name:
                if shelf is None:
                    command_line.printerr_literal("shelfside list: no shelf\n")
                    return 1
                summary = store_summary(self.store)
                summary["shelves"] = [
                    entry for entry in summary["shelves"] if entry["id"] == shelf.id
                ]
            else:
                summary = store_summary(self.store)
            command_line.print_literal(
                json.dumps(summary, ensure_ascii=False, indent=2) + "\n"
            )
            return 0
        if shelf_name:
            if shelf is None:
                command_line.printerr_literal("shelfside list: no shelf\n")
                return 1
            for item in shelf.items:
                payload = item.text if item.kind == "text" else item.uri
                command_line.print_literal(f"{item.kind}\t{item.name}\t{payload}\n")
            return 0
        if not self.store.shelves:
            command_line.print_literal("No shelves\n")
            return 0
        for shelf in self.store.shelves:
            command_line.print_literal(
                f"{shelf.name}\t{len(shelf.items)} item(s)\t{shelf.id}\n"
            )
        return 0

    def _command_export(
        self,
        command_line: Gio.ApplicationCommandLine,
        shelf_name: str | None,
        *,
        json_output: bool,
    ) -> int:
        try:
            shelf = self._resolve_shelf(shelf_name)
        except StoreError as exc:
            command_line.printerr_literal(f"shelfside export: {exc}\n")
            return 1
        if shelf is None:
            command_line.printerr_literal("shelfside export: no shelf exists\n")
            return 1
        if json_output:
            payload: dict[str, Any] = {
                "id": shelf.id,
                "name": shelf.name,
                "items": [item.to_dict() for item in shelf.items],
            }
            command_line.print_literal(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
            )
        else:
            command_line.print_literal(export_text(shelf.items))
        return 0


def main(argv: list[str] | None = None) -> int:
    GLib.set_prgname("shelfside")
    GLib.set_application_name("Shelfside")
    app = ShelfsideApplication()
    return app.run(argv if argv is not None else sys.argv)