"""Shelfside's libadwaita window."""

from __future__ import annotations

import os
import threading
from collections import OrderedDict
from typing import Callable, Iterable
from urllib.parse import urlsplit

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, GObject, Gtk, Pango

from .actions import (
    ActionError,
    ZipCancelled,
    ZipReport,
    copy_payload,
    export_text_file,
    open_item,
    reveal_item,
    start_zip_async,
)
from .dnd import (
    ConversionResult,
    ShelfDropTarget,
    make_file_item,
    make_text_item,
    provider_for_items,
)
from .model import (
    COLORS,
    AppState,
    Item,
    Shelf,
    Store,
    StoreError,
    export_text,
    item_is_missing,
)

MAX_THUMBNAIL_BYTES = 16 * 1024 * 1024
THUMBNAIL_SIZE = 128
THUMBNAIL_CACHE_LIMIT = 256

COLOR_RGB = {
    "blue": (0.20, 0.48, 0.82),
    "green": (0.20, 0.66, 0.34),
    "yellow": (0.88, 0.68, 0.10),
    "orange": (0.90, 0.48, 0.10),
    "red": (0.82, 0.20, 0.22),
    "purple": (0.58, 0.30, 0.78),
    "brown": (0.55, 0.36, 0.22),
    "gray": (0.48, 0.50, 0.54),
}

APP_CSS = b"""
.shelf-card {
    border-radius: 12px;
    padding: 8px;
}
.shelf-card:focus {
    outline: 2px solid @accent_bg_color;
    outline-offset: -2px;
}
.drop-highlight {
    outline: 2px dashed @accent_bg_color;
    outline-offset: -3px;
    background-color: alpha(@accent_bg_color, 0.10);
}
.missing-badge {
    color: @warning_color;
    font-weight: bold;
    font-size: 0.85em;
}
.missing-card .shelf-card-name {
    opacity: 0.65;
}
.shelf-sidebar row { padding: 2px 4px; }
"""


class ItemObject(GObject.Object):
    """GObject wrapper so Gio.ListStore/Gtk.MultiSelection can hold Items."""

    item = GObject.Property(type=object)

    def __init__(self, item: Item):
        super().__init__()
        self.item = item


class ThumbnailLoader:
    """Decode thumbnails off the GTK thread and cache the resulting textures."""

    def __init__(self) -> None:
        self._cache: OrderedDict[tuple[str, int], Gdk.Texture] = OrderedDict()
        self._lock = threading.Lock()

    def load(
        self,
        path: str,
        size: int,
        callback: Callable[[Gdk.Texture | None], None],
    ) -> None:
        key = (path, size)
        with self._lock:
            texture = self._cache.get(key)
            if texture is not None:
                self._cache.move_to_end(key)
        if texture is not None:
            GLib.idle_add(callback, texture)
            return

        def worker() -> None:
            try:
                pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                    path, size, size, True
                )
            except (GLib.Error, OSError):
                GLib.idle_add(callback, None)
                return
            GLib.idle_add(finish, pixbuf)

        def finish(pixbuf: GdkPixbuf.Pixbuf) -> bool:
            texture = Gdk.Texture.new_for_pixbuf(pixbuf)
            with self._lock:
                self._cache[key] = texture
                self._cache.move_to_end(key)
                while len(self._cache) > THUMBNAIL_CACHE_LIMIT:
                    self._cache.popitem(last=False)
            callback(texture)
            return GLib.SOURCE_REMOVE

        threading.Thread(
            target=worker, name="shelfside-thumbnail", daemon=True
        ).start()


def item_subtitle(item: Item) -> str:
    if item.kind == "text":
        return "Text"
    if item.kind == "uri":
        try:
            host = urlsplit(item.uri).hostname
        except ValueError:
            host = None
        return host or "Link"
    if item.is_dir:
        return "Folder"
    if item.content_type:
        try:
            description = Gio.content_type_get_description(item.content_type)
        except GLib.Error:
            description = None
        if description:
            return description
    return "File"


def fallback_gicon(item: Item) -> Gio.Icon:
    if item.kind == "uri":
        return Gio.ThemedIcon.new("web-browser-symbolic")
    if item.kind == "text":
        return Gio.ThemedIcon.new("text-x-generic-symbolic")
    if item.is_dir:
        return Gio.ThemedIcon.new("folder-symbolic")
    if item.content_type:
        try:
            icon = Gio.content_type_get_icon(item.content_type)
            if icon is not None:
                return icon
        except GLib.Error:
            pass
    return Gio.ThemedIcon.new("text-x-generic-symbolic")


class ShelfsideWindow(Adw.ApplicationWindow):
    def __init__(
        self,
        application: Adw.Application,
        store: Store,
        state: AppState | None = None,
    ):
        super().__init__(application=application)
        self.store = store
        self.state = state or AppState.load()
        self.current_shelf_id: str | None = None
        self._context_item_id: str | None = None
        self._zip_cancel_event: threading.Event | None = None
        self.thumbnails = ThumbnailLoader()

        self.set_title("Shelfside")
        self.set_default_size(self.state.width, self.state.height)
        if self.state.maximized:
            self.maximize()

        self._install_css()
        self._build_actions()
        self._build_ui()
        self._build_menus()
        self._connect_shortcuts()

        self.connect("close-request", self._on_close_request)
        self.refresh_shelves()
        if self.store.recovery_message:
            self.toast(self.store.recovery_message)

    # -- construction ----------------------------------------------------
    def _install_css(self) -> None:
        display = Gdk.Display.get_default()
        if display is None:
            return
        provider = Gtk.CssProvider()
        if hasattr(provider, "load_from_string"):
            provider.load_from_string(APP_CSS.decode("utf-8"))
        else:
            provider.load_from_data(APP_CSS)
        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

    def _build_actions(self) -> None:
        def add(name: str, callback: Callable, parameter: GLib.VariantType | None = None):
            action = Gio.SimpleAction.new(name, parameter)
            action.connect("activate", lambda _a, param: callback(param))
            self.add_action(action)
            return action

        add("new-shelf", lambda _p: self.prompt_new_shelf())
        add("rename-shelf", lambda _p: self.prompt_rename_shelf())
        add("delete-shelf", lambda _p: self.confirm_delete_shelf())
        add("toggle-pin", lambda _p: self.toggle_current_pin())
        add("set-color", lambda p: self.set_current_color(p.get_string()), GLib.VariantType.new("s"))
        add("add-text", lambda _p: self.prompt_add_text())
        add("open-item", lambda _p: self.open_context_items())
        add("reveal-item", lambda _p: self.reveal_context_items())
        add("copy-item", lambda _p: self.copy_context_items())
        add("remove-items", lambda _p: self.remove_context_items())
        add("clear-missing", lambda _p: self.clear_missing())
        add("export-shelf", lambda _p: self.prompt_export_shelf())
        add("zip-items", lambda _p: self.prompt_zip())
        self.recursive_zip_action = Gio.SimpleAction.new_stateful(
            "zip-recursive", None, GLib.Variant.new_boolean(False)
        )
        self.recursive_zip_action.connect("activate", self._on_toggle_recursive_zip)
        self.add_action(self.recursive_zip_action)
        add("select-all-items", lambda _p: self.select_all_items())

    def _on_toggle_recursive_zip(self, action: Gio.SimpleAction, _param) -> None:
        state = action.get_state().get_boolean()
        action.set_state(GLib.Variant.new_boolean(not state))
        self.toast(
            "Folders will be included recursively in ZIP exports"
            if not state
            else "Folders will be skipped in ZIP exports"
        )

    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        self.split = Adw.NavigationSplitView()
        self.split.set_min_sidebar_width(200)
        self.split.set_max_sidebar_width(320)
        self.split.set_sidebar_width_fraction(0.28)
        self.toast_overlay.set_child(self.split)
        self.set_content(self.toast_overlay)

        # Sidebar
        sidebar_toolbar = Adw.ToolbarView()
        sidebar_header = Adw.HeaderBar()
        sidebar_header.set_title_widget(Adw.WindowTitle(title="Shelves", subtitle=""))
        new_button = Gtk.Button.new_from_icon_name("list-add-symbolic")
        new_button.set_tooltip_text("New Shelf")
        new_button.update_property([Gtk.AccessibleProperty.LABEL], ["New shelf"])
        new_button.connect("clicked", lambda _b: self.prompt_new_shelf())
        sidebar_header.pack_start(new_button)
        sidebar_toolbar.add_top_bar(sidebar_header)
        self.shelf_list = Gtk.ListBox()
        self.shelf_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.shelf_list.add_css_class("shelf-sidebar")
        self.shelf_list.set_activate_on_single_click(True)
        self.shelf_list.connect("row-selected", self._on_shelf_row_selected)
        sidebar_scroll = Gtk.ScrolledWindow()
        sidebar_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sidebar_scroll.set_child(self.shelf_list)
        sidebar_toolbar.set_content(sidebar_scroll)
        sidebar_page = Adw.NavigationPage(
            child=sidebar_toolbar, title="Shelves"
        )
        self.split.set_sidebar(sidebar_page)

        # Content
        content_toolbar = Adw.ToolbarView()
        self.content_header = Adw.HeaderBar()
        self.window_title = Adw.WindowTitle(title="Shelfside", subtitle="")
        self.content_header.set_title_widget(self.window_title)
        add_text_button = Gtk.Button.new_from_icon_name("document-new-symbolic")
        add_text_button.set_tooltip_text("Add Text")
        add_text_button.update_property([Gtk.AccessibleProperty.LABEL], ["Add text"])
        add_text_button.connect("clicked", lambda _b: self.prompt_add_text())
        self.content_header.pack_start(add_text_button)
        self.menu_button = Gtk.MenuButton()
        self.menu_button.set_icon_name("open-menu-symbolic")
        self.menu_button.set_tooltip_text("Shelf Menu")
        self.menu_button.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Shelf menu"]
        )
        self.content_header.pack_end(self.menu_button)
        content_toolbar.add_top_bar(self.content_header)

        self.stack = Gtk.Stack()
        self.stack.set_hexpand(True)
        self.stack.set_vexpand(True)
        self.empty_status = Adw.StatusPage(
            title="Drop files, links, or text here",
            description=(
                "Drag items back out to Files, an editor, or a browser. "
                "Drags are copy-only; source files are never moved."
            ),
            icon_name="document-open-symbolic",
        )
        empty_button = Gtk.Button(label="Add Text")
        empty_button.add_css_class("pill")
        empty_button.set_halign(Gtk.Align.CENTER)
        empty_button.connect("clicked", lambda _b: self.prompt_add_text())
        self.empty_status.set_child(empty_button)
        self.stack.add_named(self.empty_status, "empty")

        self.item_store = Gio.ListStore.new(ItemObject)
        self.selection = Gtk.MultiSelection.new(self.item_store)
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._on_factory_setup)
        factory.connect("bind", self._on_factory_bind)
        factory.connect("unbind", self._on_factory_unbind)
        self.grid = Gtk.GridView(model=self.selection, factory=factory)
        self.grid.set_min_columns(2)
        self.grid.set_max_columns(8)
        self.grid.set_single_click_activate(False)
        self.grid.add_css_class("shelf-grid")
        self.grid.connect("activate", self._on_grid_activate)
        key_controller = Gtk.EventControllerKey()
        key_controller.connect("key-pressed", self._on_grid_key_pressed)
        self.grid.add_controller(key_controller)
        grid_scroll = Gtk.ScrolledWindow()
        grid_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        grid_scroll.set_child(self.grid)
        self.stack.add_named(grid_scroll, "grid")
        content_toolbar.set_content(self.stack)
        content_page = Adw.NavigationPage(child=content_toolbar, title="Shelf")
        self.split.set_content(content_page)

        self.content_drop_target = ShelfDropTarget(
            self.stack, self._on_drop_current, highlight_widget=self.stack
        )

    def _build_menus(self) -> None:
        menu = Gio.Menu()
        section = Gio.Menu()
        section.append("Add Text…", "win.add-text")
        section.append("Export Shelf…", "win.export-shelf")
        section.append("Clear Missing", "win.clear-missing")
        menu.append_section(None, section)
        section = Gio.Menu()
        section.append("Include Folders in ZIP", "win.zip-recursive")
        section.append("Create ZIP…", "win.zip-items")
        menu.append_section(None, section)
        section = Gio.Menu()
        section.append("Rename Shelf…", "win.rename-shelf")
        section.append("Pin / Unpin Shelf", "win.toggle-pin")
        color_menu = Gio.Menu()
        for color in COLORS:
            color_menu.append(color.title(), f"win.set-color::{color}")
        section.append_submenu("Color", color_menu)
        section.append("Delete Shelf…", "win.delete-shelf")
        menu.append_section(None, section)
        self.menu_button.set_menu_model(menu)

        self.item_menu = Gio.Menu()
        section = Gio.Menu()
        section.append("Open", "win.open-item")
        section.append("Open Containing Folder", "win.reveal-item")
        section.append("Copy URI / Text", "win.copy-item")
        self.item_menu.append_section(None, section)
        section = Gio.Menu()
        section.append("Remove from Shelf", "win.remove-items")
        self.item_menu.append_section(None, section)

        self.shelf_menu = Gio.Menu()
        section = Gio.Menu()
        section.append("Rename Shelf…", "win.rename-shelf")
        section.append("Pin / Unpin Shelf", "win.toggle-pin")
        shelf_color_menu = Gio.Menu()
        for color in COLORS:
            shelf_color_menu.append(color.title(), f"win.set-color::{color}")
        section.append_submenu("Color", shelf_color_menu)
        section.append("Delete Shelf…", "win.delete-shelf")
        self.shelf_menu.append_section(None, section)

    def _connect_shortcuts(self) -> None:
        controller = Gtk.ShortcutController()
        controller.set_scope(Gtk.ShortcutScope.LOCAL)

        def add_shortcut(trigger: str, callback: Callable[[], None]) -> None:
            action = Gtk.CallbackAction.new(lambda *_args: callback() or True)
            controller.add_shortcut(
                Gtk.Shortcut.new(
                    Gtk.ShortcutTrigger.parse_string(trigger), action
                )
            )

        add_shortcut("<Control>a", self.select_all_items)
        add_shortcut("Delete", self.remove_context_items)
        add_shortcut("<Control>c", self.copy_context_items)
        self.add_controller(controller)

    # -- item factory ----------------------------------------------------
    def _on_factory_setup(
        self, _factory: Gtk.SignalListItemFactory, list_item: Gtk.ListItem
    ) -> None:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        card.set_size_request(148, 138)
        card.set_margin_top(6)
        card.set_margin_bottom(6)
        card.set_margin_start(6)
        card.set_margin_end(6)
        card.add_css_class("shelf-card")
        card.set_focusable(True)

        overlay = Gtk.Overlay()
        image = Gtk.Image()
        image.set_pixel_size(64)
        image.set_valign(Gtk.Align.CENTER)
        image.set_halign(Gtk.Align.CENTER)
        overlay.set_child(image)
        card.append(overlay)

        name_label = Gtk.Label()
        name_label.set_ellipsize(Pango.EllipsizeMode.END)
        name_label.set_max_width_chars(18)
        name_label.set_lines(2)
        name_label.set_wrap(Pango.WrapMode.WORD_CHAR)
        name_label.set_justify(Gtk.Justification.CENTER)
        name_label.add_css_class("shelf-card-name")
        card.append(name_label)

        subtitle = Gtk.Label()
        subtitle.set_ellipsize(Pango.EllipsizeMode.END)
        subtitle.set_max_width_chars(18)
        subtitle.add_css_class("dim-label")
        subtitle.add_css_class("caption")
        card.append(subtitle)

        missing = Gtk.Label(label="Missing file")
        missing.add_css_class("missing-badge")
        missing.set_visible(False)
        card.append(missing)

        card._shelf_image = image
        card._shelf_name = name_label
        card._shelf_subtitle = subtitle
        card._shelf_missing = missing
        card._shelf_cancellable = None
        card._shelf_item_id = None
        card._list_item = list_item

        click = Gtk.GestureClick(button=3)
        click.connect("pressed", self._on_card_right_click, list_item)
        card.add_controller(click)

        def prepare() -> Gdk.ContentProvider | None:
            obj = list_item.get_item()
            if obj is None:
                return None
            item = obj.item
            selected = self.selected_items()
            items = selected if item.id in {i.id for i in selected} else [item]
            return provider_for_items(items)

        from .dnd import make_drag_source

        make_drag_source(card, prepare, icon_widget=card)
        list_item.set_child(card)

    def _on_factory_bind(
        self, _factory: Gtk.SignalListItemFactory, list_item: Gtk.ListItem
    ) -> None:
        obj = list_item.get_item()
        card = list_item.get_child()
        if obj is None or card is None:
            return
        item: Item = obj.item
        card._shelf_item_id = item.id
        card._shelf_name.set_text(item.name)
        card._shelf_subtitle.set_text(item_subtitle(item))
        card._shelf_missing.set_visible(False)
        card.remove_css_class("missing-card")
        image = card._shelf_image
        image.set_from_gicon(fallback_gicon(item))
        image.set_pixel_size(64)
        card.update_property(
            [Gtk.AccessibleProperty.LABEL], [f"{item.name}, {item_subtitle(item)}"]
        )
        card.update_property([Gtk.AccessibleProperty.DESCRIPTION], [""])
        if item.kind != "file":
            return
        cancellable = Gio.Cancellable()
        card._shelf_cancellable = cancellable
        gfile = Gio.File.new_for_uri(item.uri)
        gfile.query_info_async(
            "standard::type,standard::size,standard::icon,time::modified",
            Gio.FileQueryInfoFlags.NONE,
            GLib.PRIORITY_DEFAULT,
            cancellable,
            self._on_item_info,
            (list_item, item.id),
        )

    def _on_factory_unbind(
        self, _factory: Gtk.SignalListItemFactory, list_item: Gtk.ListItem
    ) -> None:
        card = list_item.get_child()
        if card is None:
            return
        if card._shelf_cancellable is not None:
            card._shelf_cancellable.cancel()
            card._shelf_cancellable = None
        card._shelf_item_id = None

    def _on_item_info(
        self,
        gfile: Gio.File,
        result: Gio.AsyncResult,
        user_data: tuple[Gtk.ListItem, str],
    ) -> None:
        list_item, item_id = user_data
        try:
            info = gfile.query_info_finish(result)
        except GLib.Error as exc:
            if exc.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED):
                return
            self._mark_card_missing(list_item, item_id)
            return
        obj = list_item.get_item()
        card = list_item.get_child()
        if obj is None or card is None or obj.item.id != item_id:
            return
        item: Item = obj.item
        if info.get_file_type() == Gio.FileType.DIRECTORY:
            card._shelf_image.set_from_icon_name("folder-symbolic")
            return
        icon = info.get_icon()
        if icon is not None:
            card._shelf_image.set_from_gicon(icon)
        size = info.get_size()
        content_type = item.content_type or ""
        is_image = content_type.startswith("image/")
        path = item.path
        if (
            is_image
            and path is not None
            and size <= MAX_THUMBNAIL_BYTES
            and os.path.isfile(path)
        ):
            self.thumbnails.load(
                path,
                THUMBNAIL_SIZE,
                lambda texture, li=list_item, iid=item_id: self._set_thumbnail(
                    li, iid, texture
                ),
            )

    def _set_thumbnail(
        self,
        list_item: Gtk.ListItem,
        item_id: str,
        texture: Gdk.Texture | None,
    ) -> bool:
        obj = list_item.get_item()
        card = list_item.get_child()
        if (
            texture is not None
            and obj is not None
            and card is not None
            and obj.item.id == item_id
        ):
            card._shelf_image.set_from_paintable(texture)
        return GLib.SOURCE_REMOVE

    def _mark_card_missing(self, list_item: Gtk.ListItem, item_id: str) -> bool:
        obj = list_item.get_item()
        card = list_item.get_child()
        if obj is None or card is None or obj.item.id != item_id:
            return GLib.SOURCE_REMOVE
        card._shelf_image.set_from_icon_name("dialog-warning-symbolic")
        card._shelf_missing.set_text(
            "Missing folder" if obj.item.is_dir else "Missing file"
        )
        card._shelf_missing.set_visible(True)
        card.add_css_class("missing-card")
        card.update_property(
            [Gtk.AccessibleProperty.DESCRIPTION],
            ["Source is missing; the reference is preserved"],
        )
        return GLib.SOURCE_REMOVE

    # -- shelf list ------------------------------------------------------
    def _sorted_shelves(self) -> list[Shelf]:
        return sorted(
            self.store.shelves,
            key=lambda shelf: (not shelf.pinned, shelf.name.casefold()),
        )

    def refresh_shelves(self, select_id: str | None = None) -> None:
        if not self.store.shelves:
            self.store.create_shelf("Shelf 1")
            self.save_store()
        wanted = select_id or self.current_shelf_id or self.state.last_shelf_id
        self.shelf_list.remove_all()
        selected_row = None
        for shelf in self._sorted_shelves():
            row = self._make_shelf_row(shelf)
            self.shelf_list.append(row)
            if shelf.id == wanted:
                selected_row = row
        if selected_row is None:
            selected_row = self.shelf_list.get_row_at_index(0)
        if selected_row is not None:
            self.shelf_list.select_row(selected_row)
            self.current_shelf_id = selected_row.shelf_id
        self._load_current_shelf_items()

    def _make_shelf_row(self, shelf: Shelf) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.shelf_id = shelf.id
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        box.set_margin_start(8)
        box.set_margin_end(8)
        color = Gtk.DrawingArea()
        color.set_size_request(12, 12)
        color.set_valign(Gtk.Align.CENTER)
        color.set_draw_func(self._draw_color, shelf.color)
        box.append(color)
        label = Gtk.Label(label=shelf.name, xalign=0)
        label.set_hexpand(True)
        label.set_ellipsize(Pango.EllipsizeMode.END)
        box.append(label)
        if shelf.pinned:
            pin = Gtk.Image.new_from_icon_name("view-pin-symbolic")
            pin.set_tooltip_text("Pinned")
            box.append(pin)
        count = Gtk.Label(label=str(len(shelf.items)))
        count.add_css_class("dim-label")
        count.add_css_class("caption")
        box.append(count)
        row.set_child(box)
        row.update_property([Gtk.AccessibleProperty.LABEL], [shelf.name])

        click = Gtk.GestureClick(button=3)
        click.connect("pressed", self._on_shelf_row_right_click, row)
        row.add_controller(click)
        ShelfDropTarget(
            row,
            lambda result, error, sid=shelf.id: self._on_drop_to_shelf(
                sid, result, error
            ),
            highlight_widget=row,
        )
        return row

    def _draw_color(
        self,
        _area: Gtk.DrawingArea,
        cr,
        width: int,
        height: int,
        color_name: str,
    ) -> None:
        red, green, blue = COLOR_RGB.get(color_name, COLOR_RGB["blue"])
        cr.set_source_rgb(red, green, blue)
        cr.arc(width / 2, height / 2, min(width, height) / 2, 0, 6.28318530718)
        cr.fill()

    def _on_shelf_row_selected(
        self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow | None
    ) -> None:
        if row is None:
            return
        shelf_id = getattr(row, "shelf_id", None)
        if shelf_id is None:
            return
        if shelf_id != self.current_shelf_id:
            self.current_shelf_id = shelf_id
            self.state.last_shelf_id = shelf_id
            self.state.save()
            self._load_current_shelf_items()

    def _on_shelf_row_right_click(
        self,
        _gesture: Gtk.GestureClick,
        _n_press: int,
        _x: float,
        _y: float,
        row: Gtk.ListBoxRow,
    ) -> None:
        self.current_shelf_id = row.shelf_id
        self.shelf_list.select_row(row)
        self._load_current_shelf_items()
        popover = Gtk.PopoverMenu.new_from_model(self.shelf_menu)
        popover.set_has_arrow(False)
        popover.set_parent(row)
        popover.connect("closed", lambda p: p.unparent())
        popover.popup()

    def current_shelf(self) -> Shelf | None:
        if self.current_shelf_id is not None:
            try:
                return self.store.get_shelf(self.current_shelf_id)
            except Exception:
                pass
        return self.store.shelves[0] if self.store.shelves else None

    def _load_current_shelf_items(self) -> None:
        shelf = self.current_shelf()
        self.item_store.remove_all()
        if shelf is None:
            self.window_title.set_title("Shelfside")
            self.window_title.set_subtitle("")
            self.stack.set_visible_child_name("empty")
            return
        self.current_shelf_id = shelf.id
        self.state.last_shelf_id = shelf.id
        for item in shelf.items:
            self.item_store.append(ItemObject(item))
        count = len(shelf.items)
        self.window_title.set_title(shelf.name)
        self.window_title.set_subtitle(
            f"{count} item{'s' if count != 1 else ''}"
        )
        self.stack.set_visible_child_name("grid" if count else "empty")

    def refresh_items(self) -> None:
        self._load_current_shelf_items()
        self.refresh_shelves(self.current_shelf_id)

    # -- selection and context ------------------------------------------
    def selected_items(self) -> list[Item]:
        selected = []
        for index in range(self.item_store.get_n_items()):
            if self.selection.is_selected(index):
                obj = self.item_store.get_item(index)
                if obj is not None:
                    selected.append(obj.item)
        return selected

    def select_all_items(self) -> None:
        self.selection.select_all()

    def context_items(self) -> list[Item]:
        selected = self.selected_items()
        if self._context_item_id is not None:
            if any(item.id == self._context_item_id for item in selected):
                return selected
            for item in self.current_shelf().items if self.current_shelf() else []:
                if item.id == self._context_item_id:
                    return [item]
        return selected

    def _on_grid_activate(self, _grid: Gtk.GridView, position: int) -> None:
        obj = self.item_store.get_item(position)
        if obj is not None:
            self._context_item_id = obj.item.id
            self.open_context_items()

    def _on_card_right_click(
        self,
        _gesture: Gtk.GestureClick,
        _n_press: int,
        _x: float,
        _y: float,
        list_item: Gtk.ListItem,
    ) -> None:
        obj = list_item.get_item()
        card = list_item.get_child()
        if obj is None or card is None:
            return
        self._context_item_id = obj.item.id
        popover = Gtk.PopoverMenu.new_from_model(self.item_menu)
        popover.set_has_arrow(False)
        popover.set_parent(card)
        popover.connect("closed", lambda p: p.unparent())
        popover.popup()

    def _on_grid_key_pressed(
        self,
        _controller: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        state: Gdk.ModifierType,
    ) -> bool:
        is_menu = keyval == Gdk.KEY_Menu or (
            keyval == Gdk.KEY_F10 and state & Gdk.ModifierType.SHIFT_MASK
        )
        if not is_menu:
            return False
        selected = self.selected_items()
        if not selected:
            return False
        self._context_item_id = selected[0].id
        popover = Gtk.PopoverMenu.new_from_model(self.item_menu)
        popover.set_has_arrow(False)
        popover.set_parent(self.grid)
        popover.connect("closed", lambda p: p.unparent())
        popover.popup()
        return True

    # -- shelf actions ---------------------------------------------------
    def prompt_new_shelf(self) -> None:
        self._prompt_text(
            "New Shelf",
            "Name for the new shelf",
            "Shelf",
            lambda name: self.create_shelf(name),
        )

    def create_shelf(self, name: str, color: str = "blue") -> Shelf | None:
        try:
            shelf = self.store.create_shelf(name, color=color)
        except StoreError as exc:
            self.toast(str(exc))
            return None
        self.save_store()
        self.refresh_shelves(shelf.id)
        return shelf

    def prompt_rename_shelf(self) -> None:
        shelf = self.current_shelf()
        if shelf is None:
            return
        self._prompt_text(
            "Rename Shelf",
            "Shelf name",
            shelf.name,
            lambda name: self._rename_current(name),
        )

    def _rename_current(self, name: str) -> None:
        shelf = self.current_shelf()
        if shelf is None:
            return
        try:
            self.store.rename_shelf(shelf.id, name)
        except StoreError as exc:
            self.toast(str(exc))
            return
        self.save_store()
        self.refresh_shelves(shelf.id)

    def toggle_current_pin(self) -> None:
        shelf = self.current_shelf()
        if shelf is None:
            return
        self.store.set_shelf_pinned(shelf.id, not shelf.pinned)
        self.save_store()
        self.refresh_shelves(shelf.id)

    def set_current_color(self, color: str) -> None:
        shelf = self.current_shelf()
        if shelf is None:
            return
        try:
            self.store.set_shelf_color(shelf.id, color)
        except StoreError as exc:
            self.toast(str(exc))
            return
        self.save_store()
        self.refresh_shelves(shelf.id)

    def confirm_delete_shelf(self) -> None:
        shelf = self.current_shelf()
        if shelf is None:
            return
        self._confirm(
            "Delete Shelf?",
            f"“{shelf.name}” and its {len(shelf.items)} item(s) will be removed "
            "from Shelfside. Source files are not deleted.",
            "Delete",
            lambda: self._delete_current_shelf(),
            destructive=True,
        )

    def _delete_current_shelf(self) -> None:
        shelf = self.current_shelf()
        if shelf is None:
            return
        self.store.delete_shelf(shelf.id)
        if not self.store.shelves:
            self.store.create_shelf("Shelf 1")
        self.current_shelf_id = self.store.shelves[0].id
        self.state.last_shelf_id = self.current_shelf_id
        self.state.save()
        self.save_store()
        self.refresh_shelves(self.current_shelf_id)

    # -- item actions ----------------------------------------------------
    def prompt_add_text(self) -> None:
        dialog = Adw.MessageDialog(
            transient_for=self,
            heading="Add Text",
            body="Text is stored in the shelf and exported as UTF-8.",
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("add", "Add")
        dialog.set_response_appearance("add", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("add")
        dialog.set_close_response("cancel")
        view = Gtk.TextView()
        view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        view.set_size_request(360, 140)
        view.update_property([Gtk.AccessibleProperty.LABEL], ["Text to add"])
        scroll = Gtk.ScrolledWindow()
        scroll.set_child(view)
        dialog.set_extra_child(scroll)

        def on_response(_dialog, response: str) -> None:
            if response == "add":
                buffer = view.get_buffer()
                text = buffer.get_text(
                    buffer.get_start_iter(), buffer.get_end_iter(), False
                )
                self.add_text_to_current(text)
            dialog.destroy()

        dialog.connect("response", on_response)
        dialog.present()

    def add_text_to_current(self, text: str) -> Item | None:
        shelf = self.current_shelf()
        if shelf is None:
            return None
        if not text.strip():
            self.toast("Text is empty")
            return None
        try:
            item = make_text_item(text)
            item, _added = self.store.add_item(shelf.id, item)
        except StoreError as exc:
            self.toast(str(exc))
            return None
        self.save_store()
        self._load_current_shelf_items()
        self.refresh_shelves(shelf.id)
        return item

    def add_paths_to_current(self, paths: Iterable[str]) -> int:
        shelf = self.current_shelf()
        if shelf is None:
            return 0
        added_total = 0
        for path in paths:
            try:
                item = make_file_item(path)
                _item, added = self.store.add_item(shelf.id, item)
            except StoreError as exc:
                self.toast(str(exc))
                continue
            if added:
                added_total += 1
        self.save_store()
        self.refresh_items()
        return added_total

    def open_context_items(self) -> None:
        items = self.context_items()
        if not items:
            return
        for item in items:
            try:
                open_item(item)
            except ActionError as exc:
                self.toast(str(exc))
                return

    def reveal_context_items(self) -> None:
        items = self.context_items()
        if not items:
            return
        try:
            reveal_item(items[0])
        except ActionError as exc:
            self.toast(str(exc))

    def copy_context_items(self) -> None:
        items = self.context_items()
        if not items:
            return
        text = "\n".join(copy_payload(item) for item in items)
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(text)
            self.toast(f"Copied {len(items)} item{'s' if len(items) != 1 else ''}")

    def remove_context_items(self) -> None:
        shelf = self.current_shelf()
        items = self.context_items()
        if shelf is None or not items:
            return
        removed = self.store.remove_items(shelf.id, [item.id for item in items])
        self._context_item_id = None
        self.save_store()
        self.refresh_items()
        if removed:
            self.toast(
                f"Removed {removed} item{'s' if removed != 1 else ''} "
                "from the shelf (source files untouched)"
            )

    def clear_missing(self) -> None:
        shelf = self.current_shelf()
        if shelf is None:
            return
        removed = self.store.clear_missing(shelf.id)
        self.save_store()
        self.refresh_items()
        self.toast(
            f"Cleared {removed} missing item{'s' if removed != 1 else ''}"
            if removed
            else "No missing items"
        )

    # -- export / zip ----------------------------------------------------
    def prompt_export_shelf(self) -> None:
        shelf = self.current_shelf()
        if shelf is None:
            return
        dialog = Gtk.FileDialog(title="Export Shelf as Text")
        safe_name = "".join(
            ch if ch.isalnum() or ch in (" ", "-", "_") else "-"
            for ch in shelf.name
        ).strip() or "shelf"
        dialog.set_initial_name(f"{safe_name}.txt")
        dialog.save(self, None, self._on_export_destination)

    def _on_export_destination(
        self, dialog: Gtk.FileDialog, result: Gio.AsyncResult
    ) -> None:
        try:
            gfile = dialog.save_finish(result)
        except GLib.Error:
            return
        path = gfile.get_path() if gfile is not None else None
        if not path:
            return
        if os.path.exists(path):
            self._confirm(
                "Replace File?",
                f"{path} already exists.",
                "Replace",
                lambda: self.export_current_to_path(path),
                destructive=True,
            )
        else:
            self.export_current_to_path(path)

    def export_current_to_path(self, path: str) -> bool:
        shelf = self.current_shelf()
        if shelf is None:
            return False
        try:
            export_text_file(path, export_text(shelf.items))
        except ActionError as exc:
            self.toast(str(exc))
            return False
        self.toast(f"Exported {len(shelf.items)} item(s) to {path}")
        return True

    def prompt_zip(self) -> None:
        items = self.context_items()
        if not items:
            self.toast("Select items to include in the ZIP")
            return
        dialog = Gtk.FileDialog(title="Create ZIP")
        dialog.set_initial_name("shelf.zip")
        dialog.save(self, None, self._on_zip_destination, items)

    def _on_zip_destination(
        self,
        dialog: Gtk.FileDialog,
        result: Gio.AsyncResult,
        items: list[Item],
    ) -> None:
        try:
            gfile = dialog.save_finish(result)
        except GLib.Error:
            return
        path = gfile.get_path() if gfile is not None else None
        if not path:
            return
        recursive = self.recursive_zip_action.get_state().get_boolean()
        if os.path.exists(path):
            self._confirm(
                "Replace File?",
                f"{path} already exists. The existing file will be replaced.",
                "Replace",
                lambda: self.start_zip(path, items, recursive, True),
                destructive=True,
            )
        else:
            self.start_zip(path, items, recursive, False)

    def start_zip(
        self,
        path: str,
        items: list[Item],
        recursive: bool,
        overwrite: bool,
    ) -> None:
        dialog = Adw.MessageDialog(
            transient_for=self,
            heading="Creating ZIP",
            body=os.path.basename(path),
        )
        dialog.add_response("cancel", "Cancel")
        dialog.set_close_response("cancel")
        progress_bar = Gtk.ProgressBar()
        progress_bar.set_show_text(True)
        progress_bar.set_text("Starting…")
        dialog.set_extra_child(progress_bar)
        dialog.present()

        def on_response(_dialog, response: str) -> None:
            if response == "cancel" and self._zip_cancel_event is not None:
                self._zip_cancel_event.set()
                progress_bar.set_text("Cancelling…")

        dialog.connect("response", on_response)

        def on_progress(fraction: float, message: str) -> bool:
            progress_bar.set_fraction(fraction)
            progress_bar.set_text(message)
            return GLib.SOURCE_REMOVE

        def on_done(report: ZipReport | None, error: Exception | None) -> bool:
            self._zip_cancel_event = None
            dialog.destroy()
            if error is not None:
                if isinstance(error, ZipCancelled):
                    self.toast("ZIP export cancelled")
                else:
                    self.toast(str(error))
                return GLib.SOURCE_REMOVE
            if report is not None:
                skipped = len(report.skipped)
                self.toast(
                    f"Created {os.path.basename(report.output)} with "
                    f"{len(report.added)} file(s)"
                    + (f"; skipped {skipped}" if skipped else "")
                )
            return GLib.SOURCE_REMOVE

        self._zip_cancel_event = start_zip_async(
            items,
            path,
            recursive=recursive,
            overwrite=overwrite,
            progress=on_progress,
            done=on_done,
        )

    # -- drops -----------------------------------------------------------
    def _on_drop_current(
        self, result: ConversionResult | None, error: Exception | None
    ) -> None:
        shelf = self.current_shelf()
        if shelf is None:
            return
        self._handle_drop_result(shelf.id, result, error)

    def _on_drop_to_shelf(
        self,
        shelf_id: str,
        result: ConversionResult | None,
        error: Exception | None,
    ) -> None:
        self._handle_drop_result(shelf_id, result, error)

    def _handle_drop_result(
        self,
        shelf_id: str,
        result: ConversionResult | None,
        error: Exception | None,
    ) -> None:
        if error is not None:
            self.toast(f"Drop failed: {error}")
            return
        if result is None or not result.items:
            self.toast("Nothing supported in that drop")
            return
        try:
            added, duplicates = self.store.add_items(shelf_id, result.items)
        except StoreError as exc:
            self.toast(str(exc))
            return
        self.save_store()
        if self.current_shelf_id == shelf_id:
            self._load_current_shelf_items()
        self.refresh_shelves(self.current_shelf_id)
        message = f"Added {added} item{'s' if added != 1 else ''}"
        if duplicates:
            message += f"; {duplicates} duplicate(s)"
        if result.warnings:
            message += f"; {len(result.warnings)} warning(s)"
        self.toast(message)

    # -- helpers ---------------------------------------------------------
    def save_store(self) -> bool:
        try:
            self.store.save()
            return True
        except StoreError as exc:
            self.toast(str(exc))
            return False

    def toast(self, message: str) -> None:
        self.toast_overlay.add_toast(Adw.Toast.new(message))

    def _prompt_text(
        self,
        heading: str,
        body: str,
        initial: str,
        callback: Callable[[str], None],
    ) -> None:
        dialog = Adw.MessageDialog(
            transient_for=self, heading=heading, body=body
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("ok", "OK")
        dialog.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("ok")
        dialog.set_close_response("cancel")
        entry = Gtk.Entry()
        entry.set_text(initial)
        entry.set_activates_default(True)
        entry.update_property([Gtk.AccessibleProperty.LABEL], [body])
        dialog.set_extra_child(entry)

        def on_response(_dialog, response: str) -> None:
            if response == "ok":
                text = entry.get_text().strip()
                if text:
                    callback(text)
            dialog.destroy()

        dialog.connect("response", on_response)
        dialog.present()

    def _confirm(
        self,
        heading: str,
        body: str,
        label: str,
        callback: Callable[[], None],
        *,
        destructive: bool = False,
    ) -> None:
        dialog = Adw.MessageDialog(
            transient_for=self, heading=heading, body=body
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("ok", label)
        dialog.set_response_appearance(
            "ok",
            Adw.ResponseAppearance.DESTRUCTIVE
            if destructive
            else Adw.ResponseAppearance.SUGGESTED,
        )
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def on_response(_dialog, response: str) -> None:
            if response == "ok":
                callback()
            dialog.destroy()

        dialog.connect("response", on_response)
        dialog.present()

    def save_window_state(self) -> None:
        if not self.is_maximized():
            self.state.width = max(self.get_width(), 320)
            self.state.height = max(self.get_height(), 240)
        self.state.maximized = self.is_maximized()
        self.state.last_shelf_id = self.current_shelf_id
        self.state.save()

    def _on_close_request(self, _window: Gtk.Window) -> bool:
        self.save_window_state()
        return False