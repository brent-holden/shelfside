"""GTK4 drag-and-drop adapters.

Drag-out is COPY-only.  The content provider is built from a snapshot of the
selection in ``Gtk.DragSource::prepare`` and offers, simultaneously:

* ``Gdk.FileList`` for local file/folder references;
* an explicit ``text/uri-list`` provider with escaped CRLF-separated URIs;
* UTF-8 ``text/plain`` for text items (or URIs when there is no text).

Targets negotiate the representation they understand; a file manager can use
FileList/uri-list while a text editor receives text.  A drag never offers MOVE,
so a target cannot remove the source files.

Drop-in accepts Gdk.FileList, text/uri-list, and UTF-8 text.  Reads use
``Gdk.Drop.read_async``/``read_value_async`` so large or slow sources do not
block the UI.  Raw image-data drops are deliberately out of scope.
"""

from __future__ import annotations

import os
import urllib.parse
from dataclasses import dataclass, field
from typing import Callable, Iterable

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk

from .model import (
    MAX_TEXT_CHARS,
    Item,
    ValidationError,
    _validate_name,
    _validate_text,
    _validate_uri,
)

MAX_DROP_BYTES = 4 * 1024 * 1024
SUPPORTED_MIMES = (
    "text/uri-list",
    "text/plain;charset=utf-8",
    "text/plain",
)


@dataclass
class ConversionResult:
    items: list[Item] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class DragPayload:
    files: list[Gio.File] = field(default_factory=list)
    uris: list[str] = field(default_factory=list)
    text: str = ""
    skipped: list[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not self.files and not self.uris and not self.text


def normalize_local_path(path: str) -> str:
    """Canonicalize a dropped local path without executing or resolving it."""
    if not isinstance(path, str) or not path:
        raise ValidationError("path must be a non-empty string")
    if "\x00" in path:
        raise ValidationError("path contains NUL")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in path):
        raise ValidationError("path contains control characters")
    path = os.path.expanduser(path)
    if not os.path.isabs(path):
        path = os.path.abspath(path)
    return os.path.normpath(path)


def _display_name_from_text(text: str) -> str:
    first = ""
    for line in text.splitlines() or [""]:
        if line.strip():
            first = line.strip()
            break
    if not first:
        first = "Text"
    first = "".join(ch if ord(ch) >= 32 and ord(ch) != 127 else " " for ch in first)
    first = first.strip() or "Text"
    if len(first) > 80:
        first = first[:77] + "..."
    return _validate_name(first)


def make_file_item(path: str, name: str | None = None) -> Item:
    canonical = normalize_local_path(path)
    uri = Gio.File.new_for_path(canonical).get_uri()
    is_dir = os.path.isdir(canonical)
    display = name or os.path.basename(canonical.rstrip("/")) or canonical
    size = None
    content_type = None
    try:
        if not is_dir and os.path.exists(canonical):
            size = os.path.getsize(canonical)
        guessed, _uncertain = Gio.content_type_guess(canonical, None)
        content_type = guessed
    except (OSError, GLib.Error):
        pass
    return Item.create(
        "file",
        name=display,
        uri=uri,
        is_dir=is_dir,
        size=size,
        content_type=content_type,
    )


def make_uri_item(uri: str, name: str | None = None) -> Item:
    uri = _validate_uri(uri)
    try:
        parsed = GLib.Uri.parse(uri, GLib.UriFlags.NONE)
        scheme = (parsed.get_scheme() or "").lower()
        host = parsed.get_host()
    except GLib.Error as exc:
        raise ValidationError(f"malformed URI: {uri!r}") from exc
    if scheme == "file":
        path = Gio.File.new_for_uri(uri).get_path()
        if not path:
            raise ValidationError("file URI does not name a local path")
        return make_file_item(path, name=name)
    if scheme not in ("http", "https"):
        raise ValidationError(f"unsupported URI scheme: {scheme or '(none)'}")
    if not host:
        raise ValidationError("web URI has no host")
    return Item.create("uri", name=name or uri, uri=uri)


def make_text_item(text: str, name: str | None = None) -> Item:
    text = _validate_text(text, "dropped text", allow_empty=False)
    return Item.create(
        "text", name=name or _display_name_from_text(text), text=text
    )


def items_from_uri_list(text: str) -> ConversionResult:
    """Parse an RFC 2483 URI list with GLib and convert each entry safely."""
    result = ConversionResult()
    try:
        uris = GLib.uri_list_extract_uris(text)
    except GLib.Error as exc:
        raise ValidationError(f"invalid URI list: {exc}") from exc
    for uri in uris:
        uri = uri.strip()
        if not uri:
            continue
        try:
            result.items.append(make_uri_item(uri))
        except ValidationError as exc:
            # Non-web schemes (javascript:, data:, custom handlers) and
            # malformed entries become inert text, never auto-openable items.
            try:
                result.items.append(make_text_item(uri))
                result.warnings.append(f"{uri}: kept as text ({exc})")
            except ValidationError:
                result.warnings.append(f"{uri}: skipped ({exc})")
    return result


def parse_drop_payload(mime_type: str, data: bytes) -> ConversionResult:
    if len(data) > MAX_DROP_BYTES:
        raise ValidationError(
            f"drop is too large ({len(data)} bytes; limit {MAX_DROP_BYTES})"
        )
    if mime_type == "text/uri-list":
        text = data.decode("utf-8", errors="replace")
        return items_from_uri_list(text)
    if mime_type.startswith("text/plain"):
        text = data.decode("utf-8", errors="replace")
        if not text.strip():
            raise ValidationError("dropped text is empty")
        return ConversionResult(items=[make_text_item(text)])
    raise ValidationError(f"unsupported drop type: {mime_type}")


def escape_uri_for_uri_list(uri: str) -> str:
    """Escape non-ASCII bytes while preserving existing percent escapes."""
    return urllib.parse.quote(uri, safe=":/?#[]@!$&'()*+,;=%")


def build_drag_payload(items: Iterable[Item]) -> DragPayload:
    """Build the drag-out snapshot.

    Missing local files are omitted (a file manager must not receive a
    dangling file reference).  text/plain contains text items and web URIs;
    if the selection contains only files, file URIs are used as a fallback so
    dragging to a text editor still produces useful content.
    """
    payload = DragPayload()
    text_parts: list[str] = []
    seen_uris: set[str] = set()
    for item in items:
        if item.kind == "file":
            path = item.path
            if path is None or not os.path.exists(path):
                payload.skipped.append(item.name)
                continue
            gfile = Gio.File.new_for_path(path)
            payload.files.append(gfile)
            uri = gfile.get_uri()
            if uri not in seen_uris:
                payload.uris.append(uri)
                seen_uris.add(uri)
        elif item.kind == "uri":
            uri = escape_uri_for_uri_list(item.uri)
            if uri not in seen_uris:
                payload.uris.append(uri)
                seen_uris.add(uri)
            text_parts.append(item.uri)
        elif item.kind == "text":
            text_parts.append(item.text)
    if not text_parts:
        text_parts = list(payload.uris)
    payload.text = "\n".join(text_parts)
    return payload


def build_content_provider(payload: DragPayload) -> Gdk.ContentProvider | None:
    if payload.is_empty:
        return None
    providers: list[Gdk.ContentProvider] = []
    if payload.files:
        file_list = Gdk.FileList.new_from_array(payload.files)
        providers.append(Gdk.ContentProvider.new_for_value(file_list))
    if payload.uris:
        uri_data = ("\r\n".join(payload.uris) + "\r\n").encode("utf-8")
        providers.append(
            Gdk.ContentProvider.new_for_bytes(
                "text/uri-list", GLib.Bytes.new(uri_data)
            )
        )
    if payload.text:
        text_data = payload.text.encode("utf-8")
        providers.append(
            Gdk.ContentProvider.new_for_bytes(
                "text/plain;charset=utf-8", GLib.Bytes.new(text_data)
            )
        )
        providers.append(
            Gdk.ContentProvider.new_for_bytes(
                "text/plain", GLib.Bytes.new(text_data)
            )
        )
    if not providers:
        return None
    if len(providers) == 1:
        return providers[0]
    return Gdk.ContentProvider.new_union(providers)


def provider_for_items(items: Iterable[Item]) -> Gdk.ContentProvider | None:
    return build_content_provider(build_drag_payload(items))


def _read_stream_limited(
    stream: Gio.InputStream,
    limit: int,
    callback: Callable[[bytes | None, Exception | None], None],
) -> None:
    chunks: list[bytes] = []
    total = 0

    def read_next() -> None:
        stream.read_bytes_async(
            64 * 1024,
            GLib.PRIORITY_DEFAULT,
            None,
            on_read,
        )

    def on_read(source: Gio.InputStream, result: Gio.AsyncResult) -> None:
        nonlocal total
        try:
            gbytes = source.read_bytes_finish(result)
        except GLib.Error as exc:
            callback(None, exc)
            return
        data = gbytes.get_data() if gbytes is not None else b""
        if not data:
            callback(b"".join(chunks), None)
            return
        total += len(data)
        if total > limit:
            callback(None, ValidationError(f"drop exceeds {limit} bytes"))
            return
        chunks.append(data)
        read_next()

    read_next()


def read_drop_async(
    drop: Gdk.Drop,
    callback: Callable[[ConversionResult | None, Exception | None], None],
) -> None:
    """Read a drop asynchronously and convert it to shelf items."""
    formats = drop.get_formats()
    if formats.contain_gtype(Gdk.FileList):
        drop.read_value_async(
            Gdk.FileList,
            GLib.PRIORITY_DEFAULT,
            None,
            lambda source, result: _finish_file_list(source, result, callback),
        )
        return
    mimes = [m for m in SUPPORTED_MIMES if formats.contain_mime_type(m)]
    if not mimes:
        callback(None, ValidationError("the drop has no supported format"))
        return
    drop.read_async(
        mimes,
        GLib.PRIORITY_DEFAULT,
        None,
        lambda source, result: _finish_stream(source, result, callback),
    )


def _finish_file_list(
    drop: Gdk.Drop,
    result: Gio.AsyncResult,
    callback: Callable[[ConversionResult | None, Exception | None], None],
) -> None:
    try:
        value = drop.read_value_finish(result)
        file_list = value.get_value()
        files = list(file_list.get_files()) if file_list is not None else []
    except (GLib.Error, TypeError, ValueError) as exc:
        callback(None, exc)
        return
    converted = ConversionResult()
    for gfile in files:
        try:
            path = gfile.get_path()
            if path:
                converted.items.append(make_file_item(path))
            else:
                converted.items.append(make_uri_item(gfile.get_uri()))
        except ValidationError as exc:
            converted.warnings.append(str(exc))
    if not converted.items and converted.warnings:
        callback(None, ValidationError("; ".join(converted.warnings)))
        return
    callback(converted, None)


def _finish_stream(
    drop: Gdk.Drop,
    result: Gio.AsyncResult,
    callback: Callable[[ConversionResult | None, Exception | None], None],
) -> None:
    try:
        stream, mime_type = drop.read_finish(result)
    except (GLib.Error, TypeError, ValueError) as exc:
        callback(None, exc)
        return
    if stream is None:
        callback(None, ValidationError("drop returned no data"))
        return

    def on_bytes(data: bytes | None, error: Exception | None) -> None:
        if error is not None:
            callback(None, error)
            return
        try:
            callback(parse_drop_payload(mime_type, data or b""), None)
        except ValidationError as exc:
            callback(None, exc)

    _read_stream_limited(stream, MAX_DROP_BYTES, on_bytes)


def drop_formats() -> Gdk.ContentFormats:
    builder = Gdk.ContentFormatsBuilder()
    builder.add_gtype(Gdk.FileList)
    for mime in SUPPORTED_MIMES:
        builder.add_mime_type(mime)
    return builder.to_formats()


class ShelfDropTarget:
    """Attach a COPY-only async drop target to a widget.

    ``callback(result, error)`` runs on the main context after the drop data
    has been read.
    """

    def __init__(
        self,
        widget: Gtk.Widget,
        callback: Callable[[ConversionResult | None, Exception | None], None],
        *,
        formats: Gdk.ContentFormats | None = None,
        highlight_widget: Gtk.Widget | None = None,
    ):
        self.widget = widget
        self.callback = callback
        self.highlight_widget = highlight_widget or widget
        self.target = Gtk.DropTargetAsync.new(
            formats or drop_formats(), Gdk.DragAction.COPY
        )
        self.target.connect("accept", self._on_accept)
        self.target.connect("drag-enter", self._on_drag_enter)
        self.target.connect("drag-leave", self._on_drag_leave)
        self.target.connect("drop", self._on_drop)
        widget.add_controller(self.target)

    def _on_accept(self, _target: Gtk.DropTargetAsync, drop: Gdk.Drop) -> bool:
        formats = drop.get_formats()
        return formats.contain_gtype(Gdk.FileList) or any(
            formats.contain_mime_type(mime) for mime in SUPPORTED_MIMES
        )

    def _on_drag_enter(
        self, _target: Gtk.DropTargetAsync, _drop: Gdk.Drop, _x: float, _y: float
    ) -> Gdk.DragAction:
        self.highlight_widget.add_css_class("drop-highlight")
        return Gdk.DragAction.COPY

    def _on_drag_leave(
        self, _target: Gtk.DropTargetAsync, _drop: Gdk.Drop
    ) -> None:
        self.highlight_widget.remove_css_class("drop-highlight")

    def _on_drop(
        self, _target: Gtk.DropTargetAsync, drop: Gdk.Drop, _x: float, _y: float
    ) -> bool:
        self.highlight_widget.remove_css_class("drop-highlight")

        def done(result: ConversionResult | None, error: Exception | None) -> None:
            try:
                if error is None:
                    drop.finish(Gdk.DragAction.COPY)
                else:
                    drop.finish(Gdk.DragAction(0))
            except GLib.Error:
                pass
            self.callback(result, error)

        read_drop_async(drop, done)
        return True


def make_drag_source(
    widget: Gtk.Widget,
    prepare: Callable[[], Gdk.ContentProvider | None],
    *,
    icon_widget: Gtk.Widget | None = None,
) -> Gtk.DragSource:
    source = Gtk.DragSource.new()
    source.set_actions(Gdk.DragAction.COPY)

    def on_prepare(_source: Gtk.DragSource, _x: float, _y: float):
        return prepare()

    source.connect("prepare", on_prepare)
    if icon_widget is not None:
        def on_begin(drag_source: Gtk.DragSource, _drag: Gdk.Drag) -> None:
            try:
                paintable = Gtk.WidgetPaintable.new(icon_widget)
                drag_source.set_icon(paintable, 0, 0)
            except (GLib.Error, TypeError):
                pass

        source.connect("drag-begin", on_begin)
    widget.add_controller(source)
    return source