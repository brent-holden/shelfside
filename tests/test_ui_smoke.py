"""X11/Xvfb UI smoke test.

This exercises GTK widget construction, shelf/item operations, selection, the
COPY-only drag provider, export, missing-state cleanup, toggle window states,
and state persistence.  It is *not* a Wayland drag-and-drop test; see README
for the manual GNOME/Wayland matrix.
"""

from __future__ import annotations

import os

import pytest

pytestmark = pytest.mark.ui

if not os.environ.get("DISPLAY"):
    pytest.skip("UI smoke tests require a display (run under Xvfb)", allow_module_level=True)

from gi.repository import GLib  # noqa: E402

from shelfside.application import ShelfsideApplication  # noqa: E402
from shelfside.dnd import provider_for_items  # noqa: E402


def pump() -> None:
    context = GLib.MainContext.default()
    while context.pending():
        context.iteration(False)


def make_app() -> ShelfsideApplication:
    app = ShelfsideApplication()
    app.store.load()
    app.register(None)
    return app


def test_ui_create_shelf_add_select_export_and_missing(tmp_path):
    app = make_app()
    window = app.present_window()
    pump()
    assert window.get_visible()
    assert window.current_shelf() is not None

    shelf = window.create_shelf("Work", "green")
    text_item = window.add_text_to_current("hello\nworld")
    assert text_item is not None
    source = tmp_path / "sample.txt"
    source.write_text("sample")
    assert window.add_paths_to_current([str(source)]) == 1
    pump()

    window.select_all_items()
    selected = window.selected_items()
    assert {item.kind for item in selected} == {"text", "file"}

    provider = provider_for_items(selected)
    assert provider is not None
    formats = provider.ref_formats().to_string()
    assert "GdkFileList" in formats
    assert "text/uri-list" in formats

    output = tmp_path / "export.txt"
    assert window.export_current_to_path(str(output)) is True
    assert output.read_text() == f"hello\nworld\n{source.as_uri()}\n"

    source.unlink()
    assert [item.id for item in app.store.missing_items(shelf.id)] == [
        item.id for item in app.store.get_shelf(shelf.id).items if item.kind == "file"
    ]
    window.clear_missing()
    assert [item.kind for item in app.store.get_shelf(shelf.id).items] == ["text"]

    window.save_window_state()
    assert app.state.last_shelf_id == shelf.id
    window.destroy()
    pump()


def test_ui_toggle_window_states(tmp_path):
    app = make_app()
    window = app.present_window()
    pump()
    assert window.get_visible()

    # Hidden -> shown.
    window.set_visible(False)
    app.toggle_windows()
    pump()
    assert window.get_visible()

    # Destroyed -> recreated.
    window.destroy()
    pump()
    assert app.window is None
    new_window = app.toggle_windows()
    pump()
    assert new_window is not None
    assert app.window is not None
    assert app.window.get_visible()
    app.window.destroy()
    pump()


def test_ui_window_state_is_restored(tmp_path):
    app = make_app()
    app.state.width = 500
    app.state.height = 400
    window = app.present_window()
    pump()
    assert window.get_default_size() == (500, 400)
    window.destroy()
    pump()